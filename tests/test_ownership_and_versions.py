"""Concurrent parent-mutation ownership and stale-read regression tests."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from ccb.agent.ownership import (
    OwnedPath,
    OwnershipError,
    PathOwnershipRegistry,
    TaskOwnership,
)
from ccb.agent.read_versions import ReadVersionConflict, ReadVersionLedger
from ccb.agent.sandbox import Workspace
from ccb.agent.tools import ToolContext, execute


class OwnershipLeaseTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ccb-ownership-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_same_path_conflict_exposes_owner_and_task(self):
        registry = PathOwnershipRegistry(self.root / "leases")
        first = registry.acquire(
            owner_id="owner-a", task_id="task-a",
            paths=[self.root / "shared.txt"])
        with self.assertRaises(OwnershipError) as caught:
            registry.acquire(
                owner_id="owner-b", task_id="task-b",
                paths=[self.root / "shared.txt"])
        self.assertEqual(caught.exception.conflicts[0].owner_id, "owner-a")
        self.assertEqual(caught.exception.conflicts[0].task_id, "task-a")
        self.assertIn("task=task-a", str(caught.exception))
        self.assertTrue(registry.release(first, owner_id="owner-a"))

    def test_prefix_conflict_and_disjoint_claim(self):
        registry = PathOwnershipRegistry(self.root / "leases")
        registry.acquire(
            owner_id="owner-a", task_id="task-a",
            paths=[OwnedPath(str(self.root / "src"), prefix=True)])
        with self.assertRaises(OwnershipError):
            registry.acquire(
                owner_id="owner-b", task_id="task-b",
                paths=[self.root / "src" / "nested.py"])
        lease = registry.acquire(
            owner_id="owner-b", task_id="task-b",
            paths=[self.root / "docs" / "readme.md"])
        self.assertTrue(registry.release(lease, owner_id="owner-b"))

    def test_expired_owner_is_recovered_and_release_is_idempotent(self):
        now = [100.0]
        registry = PathOwnershipRegistry(
            self.root / "leases", ttl_seconds=5, clock=lambda: now[0])
        old = registry.acquire(
            owner_id="dead-owner", task_id="old-task",
            paths=[self.root / "a.txt"])
        now[0] += 6
        current = registry.acquire(
            owner_id="new-owner", task_id="new-task",
            paths=[self.root / "a.txt"])
        self.assertTrue(registry.release(current, owner_id="new-owner"))
        self.assertTrue(registry.release(current, owner_id="new-owner"))
        self.assertTrue(registry.release(old, owner_id="dead-owner"))

    def test_long_task_reacquires_or_loses_expired_lease_visibly(self):
        now = [200.0]
        registry = PathOwnershipRegistry(
            self.root / "leases", ttl_seconds=5, clock=lambda: now[0])
        target = self.root / "a.txt"
        active = TaskOwnership(
            registry, task_id="long-task", owner_id="long-owner")
        active.claim([target])
        now[0] += 6
        competitor = registry.acquire(
            owner_id="winner", task_id="winner-task", paths=[target])
        with self.assertRaises(OwnershipError) as caught:
            active.claim([target])
        self.assertEqual(caught.exception.conflicts[0].task_id, "winner-task")
        self.assertTrue(registry.release(competitor, owner_id="winner"))
        active.release_all()


class ReadVersionLedgerTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ccb-read-version-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_content_type_and_existence_changes_are_detected(self):
        ledger = ReadVersionLedger()
        target = self.root / "target.txt"
        target.write_text("one\n", encoding="utf-8")
        ledger.observe(target)
        target.write_text("two\n", encoding="utf-8")
        with self.assertRaises(ReadVersionConflict):
            ledger.assert_current([target])

        missing = self.root / "missing.txt"
        ledger.observe(missing)
        missing.write_text("created elsewhere\n", encoding="utf-8")
        with self.assertRaises(ReadVersionConflict):
            ledger.assert_current([missing])

        typed = self.root / "typed"
        ledger.observe(typed)
        typed.mkdir()
        with self.assertRaises(ReadVersionConflict):
            ledger.assert_current([typed])

    def test_disjoint_change_does_not_veto_observed_target(self):
        ledger = ReadVersionLedger()
        selected = self.root / "selected.txt"
        other = self.root / "other.txt"
        selected.write_text("selected\n", encoding="utf-8")
        other.write_text("before\n", encoding="utf-8")
        ledger.observe(selected)
        other.write_text("after\n", encoding="utf-8")
        ledger.assert_current([selected])


class ProtectedToolMutationTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ccb-tool-version-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.workspace = Workspace(self.root, permission="workspace-write")
        registry = PathOwnershipRegistry(self.root / ".leases")
        self.ownership = TaskOwnership(
            registry, task_id="protected-turn", owner_id="parent-owner")
        self.addCleanup(self.ownership.release_all)
        self.ctx = ToolContext(
            workspace=self.workspace,
            conflict_protection=True,
            read_version_ledger=ReadVersionLedger(),
            task_ownership=self.ownership,
        )

    def test_read_then_external_change_vetoes_write_file(self):
        target = self.root / "a.txt"
        target.write_text("old\n", encoding="utf-8")
        self.assertFalse(execute(self.ctx, "read_file", {"path": "a.txt"})[1])
        target.write_text("external\n", encoding="utf-8")
        output, failed = execute(
            self.ctx, "write_file", {"path": "a.txt", "content": "agent\n"})
        self.assertTrue(failed)
        self.assertIn("stale read", output)
        self.assertEqual(target.read_text(encoding="utf-8"), "external\n")

    def test_failed_missing_read_then_external_create_is_vetoed(self):
        output, failed = execute(
            self.ctx, "read_file", {"path": "future.txt"})
        self.assertTrue(failed)
        self.assertIn("找不到", output)
        target = self.root / "future.txt"
        target.write_text("external\n", encoding="utf-8")
        output, failed = execute(
            self.ctx, "write_file", {"path": "future.txt", "content": "agent\n"})
        self.assertTrue(failed)
        self.assertIn("stale read", output)
        self.assertEqual(target.read_text(encoding="utf-8"), "external\n")

    def test_new_file_and_disjoint_edit_succeed(self):
        created, failed = execute(
            self.ctx, "write_file", {"path": "new.txt", "content": "new\n"})
        self.assertFalse(failed, created)

        selected = self.root / "selected.txt"
        other = self.root / "other.txt"
        selected.write_text("before\n", encoding="utf-8")
        other.write_text("before\n", encoding="utf-8")
        self.assertFalse(execute(
            self.ctx, "read_file", {"path": "selected.txt"})[1])
        other.write_text("external\n", encoding="utf-8")
        output, failed = execute(self.ctx, "edit_file", {
            "path": "selected.txt", "old_text": "before", "new_text": "after",
        })
        self.assertFalse(failed, output)
        self.assertEqual(selected.read_text(encoding="utf-8"), "after\n")

    def test_apply_patch_and_document_output_use_version_guard(self):
        target = self.root / "patch.txt"
        target.write_text("old\n", encoding="utf-8")
        self.assertFalse(execute(
            self.ctx, "read_file", {"path": "patch.txt"})[1])
        target.write_text("external\n", encoding="utf-8")
        patch = (
            "--- a/patch.txt\n+++ b/patch.txt\n"
            "@@ -1 +1 @@\n-old\n+agent\n"
        )
        output, failed = execute(self.ctx, "apply_patch", {"patch": patch})
        self.assertTrue(failed)
        self.assertIn("stale read", output)

        source = self.root / "source.docx"
        destination = self.root / "output.docx"
        source.write_bytes(b"placeholder")
        resolved_source = self.workspace.resolve("source.docx")
        resolved_destination = self.workspace.resolve("output.docx")
        self.ctx.read_files[str(resolved_source)] = resolved_source.stat().st_mtime
        self.ctx.read_version_ledger.observe(resolved_source)
        self.ctx.read_version_ledger.observe(resolved_destination)
        destination.write_bytes(b"external")
        output, failed = execute(self.ctx, "edit_document", {
            "path": "source.docx", "output_path": "output.docx",
            "operations": "[]",
        })
        self.assertTrue(failed)
        self.assertIn("stale read", output)
        self.assertEqual(destination.read_bytes(), b"external")

    def test_worker_publication_is_guarded_before_callback(self):
        target = self.root / "worker.txt"
        target.write_text("base\n", encoding="utf-8")
        self.ctx.read_version_ledger.observe(
            self.workspace.resolve("worker.txt"))
        target.write_text("parent changed\n", encoding="utf-8")
        callback_calls = []
        self.ctx.worker_merger = lambda bundle: callback_calls.append(bundle)
        bundle = SimpleNamespace(results=(
            SimpleNamespace(changed_paths=("worker.txt",)),
        ))
        self.ctx.worker_bundles["bundle"] = bundle
        output, failed = execute(
            self.ctx, "merge_worker_patches", {"bundle_id": "bundle"})
        self.assertTrue(failed)
        self.assertIn("stale read", output)
        self.assertEqual(callback_calls, [])
        self.assertNotIn("bundle", self.ctx.worker_bundles)

    def test_conflict_protection_rejects_legacy_bundle_without_changed_paths(self):
        callback_calls = []
        self.ctx.worker_merger = lambda bundle: callback_calls.append(bundle)
        self.ctx.worker_bundles["legacy"] = {"opaque": True}
        output, failed = execute(
            self.ctx, "merge_worker_patches", {"bundle_id": "legacy"})
        self.assertTrue(failed)
        self.assertIn("changed_paths", output)
        self.assertEqual(callback_calls, [])
        self.assertNotIn("legacy", self.ctx.worker_bundles)


if __name__ == "__main__":
    unittest.main()
