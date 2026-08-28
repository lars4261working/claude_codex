"""Trust-boundary tests for detached writable-worker patch publication."""

from __future__ import annotations

import dataclasses
import hashlib
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ccb.agent.workers import (
    BundleRegistry,
    GitAdapter,
    ScopeRule,
    WorkerAssignment,
    WorkerCoordinator,
    WorkerCoreError,
    WorkerEvidence,
    WorkerLimits,
    WorkerRunOutcome,
    parse_canonical_patch,
    parse_scopes,
)


def _git(root: Path, *argv: str, input_text: str | None = None,
         check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *argv], cwd=root, text=True, input=input_text,
        stdin=None if input_text is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=check,
    )


class _RepoTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="ccb-worker-core-test-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "repo"
        self.temp_parent = Path(self._tmp.name) / "leases"
        self.root.mkdir()
        self.temp_parent.mkdir()
        _git(self.root, "init", "-q")
        _git(self.root, "config", "user.email", "ccb-tests@example.invalid")
        _git(self.root, "config", "user.name", "ccb tests")
        self.write("a.txt", "alpha\n")
        self.write("b.txt", "beta\n")
        self.write("src/inside.txt", "inside\n")
        _git(self.root, "add", "--", ".")
        _git(self.root, "commit", "-qm", "base")

    def write(self, relative: str, content: str) -> Path:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def coordinator(self, *, limits: WorkerLimits | None = None,
                    registry: BundleRegistry | None = None,
                    post_publish_validator=None) -> WorkerCoordinator:
        return WorkerCoordinator(
            self.root, limits=limits, registry=registry,
            temp_parent=self.temp_parent,
            post_publish_validator=post_publish_validator,
        )

    def worktree_count(self) -> int:
        text = _git(self.root, "worktree", "list", "--porcelain").stdout
        return sum(1 for line in text.splitlines() if line.startswith("worktree "))


class ScopeAdmissionTest(_RepoTest):
    def test_scope_normalization_exact_and_prefix(self):
        exact = parse_scopes("future.txt", self.root)[0]
        explicit_prefix = parse_scopes("future/", self.root)[0]
        inferred_prefix = parse_scopes("src", self.root)[0]
        self.assertFalse(exact.prefix)
        self.assertTrue(explicit_prefix.prefix)
        self.assertTrue(inferred_prefix.prefix)
        self.assertTrue(exact.contains("future.txt"))
        self.assertFalse(exact.contains("future.txt/child"))
        self.assertTrue(explicit_prefix.contains("future/child.txt"))

    def test_unsafe_protected_glob_and_contained_scopes_rejected(self):
        bad = ("", "../x", "/tmp/x", ".git/config", "src/.git/config",
               ".gitattributes", "src/.gitattributes",
               ".gitignore", "src/.gitignore",
               ".ai-shared/HANDOFF.md", "src/.ai-shared/state.json",
               "src/*.py", "src|src/inside.txt")
        for raw in bad:
            with self.subTest(raw=raw), self.assertRaises(WorkerCoreError):
                parse_scopes(raw, self.root)

    def test_non_nfc_and_unbounded_scope_lists_are_rejected(self):
        with self.assertRaises(WorkerCoreError):
            parse_scopes("cafe\u0301.txt", self.root)
        with self.assertRaises(WorkerCoreError):
            parse_scopes("|".join(f"scope-{index}.txt" for index in range(65)),
                         self.root)

    def test_overlap_and_missing_independence_rejected_before_runner(self):
        coordinator = self.coordinator()
        called = False

        def runner(*_args):
            nonlocal called
            called = True
            return WorkerRunOutcome()

        with self.assertRaises(WorkerCoreError):
            coordinator.launch(task_1="a", scope_1="src/", task_2="b",
                               scope_2="src/inside.txt", independent=True,
                               runner=runner)
        with self.assertRaises(WorkerCoreError):
            coordinator.launch(task_1="a", scope_1="a.txt",
                               independent=False, runner=runner)
        self.assertFalse(called)
        self.assertEqual(self.worktree_count(), 1)

    def test_non_git_and_dirty_admission_rejected(self):
        outside = Path(self._tmp.name) / "not-git"
        outside.mkdir()
        with self.assertRaises(WorkerCoreError):
            WorkerCoordinator(outside).launch(
                task_1="x", scope_1="x.txt", independent=True,
                runner=lambda *_: WorkerRunOutcome())

        # A newline in an untracked filename proves admission uses -z status rather
        # than line-oriented parsing.
        self.write("odd\nname.txt", "dirty")
        with self.assertRaises(WorkerCoreError):
            self.coordinator().launch(
                task_1="x", scope_1="a.txt", independent=True,
                runner=lambda *_: WorkerRunOutcome())

    def test_git_subdirectory_workspace_is_rejected_before_runner(self):
        called = False

        def runner(*_args):
            nonlocal called
            called = True
            return WorkerRunOutcome()

        coordinator = WorkerCoordinator(
            self.root / "src", temp_parent=self.temp_parent)
        with self.assertRaisesRegex(WorkerCoreError, "repository 根目錄"):
            coordinator.launch(
                task_1="x", scope_1="inside.txt", independent=True,
                runner=runner)
        self.assertFalse(called)
        self.assertEqual(self.worktree_count(), 1)

    def test_unborn_head_is_rejected_before_runner_or_worktree(self):
        unborn = Path(self._tmp.name) / "unborn"
        unborn.mkdir()
        _git(unborn, "init", "-q")
        called = False

        def runner(*_args):
            nonlocal called
            called = True
            return WorkerRunOutcome()

        with self.assertRaises(WorkerCoreError):
            WorkerCoordinator(unborn, temp_parent=self.temp_parent).launch(
                task_1="new", scope_1="new.txt", independent=True,
                runner=runner)
        self.assertFalse(called)
        worktrees = _git(unborn, "worktree", "list", "--porcelain").stdout
        self.assertEqual(sum(line.startswith("worktree ")
                             for line in worktrees.splitlines()), 1)

    def test_hidden_index_flags_cannot_bypass_clean_admission(self):
        for path, flag in (("a.txt", "--assume-unchanged"),
                           ("b.txt", "--skip-worktree")):
            with self.subTest(flag=flag):
                _git(self.root, "update-index", flag, path)
                (self.root / path).write_text("hidden dirty\n", encoding="utf-8")
                with self.assertRaisesRegex(WorkerCoreError,
                                             "index|assume|skip"):
                    self.coordinator().launch(
                        task_1="hidden", scope_1=path, independent=True,
                        runner=lambda *_: WorkerRunOutcome())
                undo = ("--no-assume-unchanged" if flag == "--assume-unchanged"
                        else "--no-skip-worktree")
                _git(self.root, "update-index", undo, path)
                _git(self.root, "checkout", "--", path)

    def test_manifest_records_absent_path_sentinel(self):
        coordinator = self.coordinator()
        assignment = coordinator.assignment("one", "new file", "future.txt")
        base = coordinator.git.capture_base((assignment,))
        manifest = base.manifest_for("one")
        self.assertEqual(manifest.absent_scopes, ("future.txt",))
        self.assertEqual(len(manifest.sha256), 64)

    def test_checkout_filter_is_rejected_before_it_can_execute(self):
        marker = Path(self._tmp.name) / "filter-was-executed"
        self.write(".gitattributes", "*.txt filter=evil\n")
        _git(self.root, "config", "filter.evil.smudge",
             f"sh -c 'touch {marker}; cat'")
        _git(self.root, "config", "filter.evil.clean", "cat")
        _git(self.root, "add", "--", ".gitattributes")
        _git(self.root, "commit", "-qm", "add dangerous checkout filter")
        self.assertFalse(marker.exists())
        called = False

        def runner(*_args):
            nonlocal called
            called = True
            return WorkerRunOutcome()

        with self.assertRaises(WorkerCoreError) as caught:
            self.coordinator().launch(
                task_1="change", scope_1="a.txt", independent=True,
                runner=runner)
        self.assertIn("filter", str(caught.exception))
        self.assertFalse(called)
        self.assertFalse(marker.exists(), "smudge command must never run")
        self.assertEqual(self.worktree_count(), 1)

    def test_gitattributes_self_filter_is_checked_before_worktree_checkout(self):
        marker = Path(self._tmp.name) / "self-filter-was-executed"
        self.write(".gitattributes", ".gitattributes filter=evil\n")
        _git(self.root, "config", "filter.evil.clean", "cat")
        _git(self.root, "config", "filter.evil.smudge", "cat")
        _git(self.root, "add", "--", ".gitattributes")
        _git(self.root, "commit", "-qm", "self filtering attributes")
        _git(self.root, "config", "filter.evil.smudge",
             f"sh -c 'touch {marker}; cat'")
        with self.assertRaisesRegex(WorkerCoreError, "filter"):
            self.coordinator().launch(
                task_1="change", scope_1="a.txt", independent=True,
                runner=lambda *_: WorkerRunOutcome())
        self.assertFalse(marker.exists(), "self smudge filter must never execute")
        self.assertEqual(self.worktree_count(), 1)


class PatchParserTest(_RepoTest):
    VALID = (
        "diff --git a/a.txt b/a.txt\n"
        "index 4a58007052a65fbc2fc3f910f2855f45a4058e74..65b2df87f7df3aeedef04be96703e55ac19c2cfb 100644\n"
        "--- a/a.txt\n"
        "+++ b/a.txt\n"
        "@@ -1 +1 @@\n"
        "-alpha\n"
        "+changed\n"
    )

    def test_valid_patch_and_scope(self):
        parsed = parse_canonical_patch(
            self.VALID, scopes=(ScopeRule("a.txt"),))
        self.assertEqual(parsed.paths, ("a.txt",))
        self.assertEqual(parsed.new_paths, ())
        self.assertEqual(parsed.identities[0].old_object_id,
                         "4a58007052a65fbc2fc3f910f2855f45a4058e74")
        self.assertEqual(parsed.identities[0].mode, "100644")

    def test_unicode_line_separator_is_content_not_a_patch_line(self):
        patch = self.VALID.replace("+changed\n", "+\u2028\n")
        parsed = parse_canonical_patch(patch)
        self.assertEqual(parsed.paths, ("a.txt",))

    def test_rejects_unsafe_or_destructive_patch_forms(self):
        cases = {
            "traversal": self.VALID.replace("a/a.txt", "a/../escape.txt", 2)
                                      .replace("b/a.txt", "b/../escape.txt", 2),
            "delete": self.VALID.replace(
                "index ", "deleted file mode 100644\nindex ", 1),
            "rename": self.VALID.replace(
                "index ", "rename from a.txt\nrename to b.txt\nindex ", 1),
            "binary": self.VALID.replace("--- a/a.txt", "GIT binary patch\n--- a/a.txt"),
            "symlink": self.VALID.replace("100644", "120000"),
            "wrong-scope": self.VALID,
            "bad-hunk-count": self.VALID.replace("@@ -1 +1 @@", "@@ -1,2 +1 @@"),
            "abbreviated-index": self.VALID.replace(
                "4a58007052a65fbc2fc3f910f2855f45a4058e74",
                "4a58007"),
        }
        for name, patch in cases.items():
            scopes = (ScopeRule("other.txt"),) if name == "wrong-scope" else None
            with self.subTest(name=name), self.assertRaises(WorkerCoreError):
                parse_canonical_patch(patch, scopes=scopes)

    def test_generated_patch_uses_stdin_and_round_trips(self):
        adapter = GitAdapter(self.root)
        self.write("a.txt", "changed\n")
        patch, paths = adapter.generate_patch(WorkerLimits())
        self.assertEqual(paths, ("a.txt",))
        self.assertEqual(parse_canonical_patch(patch).paths, ("a.txt",))
        _git(self.root, "checkout", "--", "a.txt")
        adapter.apply_patch(patch, check=True)
        adapter.apply_patch(patch, check=False)
        self.assertEqual((self.root / "a.txt").read_text(), "changed\n")


class WorkerIsolationTest(_RepoTest):
    def test_worker_limits_have_non_configurable_global_ceilings(self):
        for kwargs in (
            {"max_workers": 3}, {"patch_max_bytes": 1_048_577},
            {"result_max_bytes": 1_048_577}, {"max_changed_files": 257},
            {"max_evidence_items": 129}, {"max_task_chars": 16_001},
            {"max_workers": True}, {"patch_max_bytes": "1024"},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(WorkerCoreError):
                WorkerLimits(**kwargs)

    def test_worker_edit_stays_detached_until_single_use_merge(self):
        coordinator = self.coordinator()
        main_before = (self.root / "a.txt").read_bytes()
        observed: dict[str, bool] = {}

        def runner(_assignment, checkout, _base):
            path = checkout / "a.txt"
            path.write_text("worker\n", encoding="utf-8")
            observed["main_unchanged"] = (self.root / "a.txt").read_bytes() == main_before
            return WorkerRunOutcome(
                evidence=(WorkerEvidence("edit", True, "a.txt"),))

        bundle = coordinator.launch(
            task_1="change a", scope_1="a.txt", independent=True,
            runner=runner)
        self.assertTrue(observed["main_unchanged"])
        self.assertEqual((self.root / "a.txt").read_bytes(), main_before)
        self.assertTrue(bundle.mergeable)
        self.assertEqual(bundle.results[0].changed_paths, ("a.txt",))
        self.assertEqual(self.worktree_count(), 1, "worker checkout must be cleaned")

        merged = coordinator.merge(bundle.bundle_id)
        self.assertTrue(merged.ok, merged.error)
        self.assertEqual(merged.changed_paths, ("a.txt",))
        self.assertEqual((self.root / "a.txt").read_text(), "worker\n")
        replay = coordinator.merge(bundle.bundle_id)
        self.assertFalse(replay.ok)
        self.assertIn("已使用", replay.error)
        self.assertEqual(self.worktree_count(), 1, "integration checkout must be cleaned")

    def test_two_disjoint_workers_run_and_merge_as_one_bundle(self):
        coordinator = self.coordinator()
        barrier = threading.Barrier(2, timeout=5)
        started: list[str] = []
        finished: list[str] = []
        cleanup_callbacks = []
        cleanup_by_thread = {}

        def on_started(thread, cleanup):
            started.append(thread.name)
            cleanup_callbacks.append(cleanup)
            cleanup_by_thread[thread.name] = cleanup

        def on_finished(thread):
            finished.append(thread.name)
            # A real ClientRegistry may clean the detached checkout while
            # deregistering.  This is safe only after canonical patch collection.
            cleanup_by_thread[thread.name]()

        def runner(assignment, checkout, _base):
            barrier.wait()
            target = "a.txt" if assignment.assignment_id == "worker-1" else "b.txt"
            (checkout / target).write_text(assignment.assignment_id + "\n",
                                           encoding="utf-8")
            return WorkerRunOutcome()

        bundle = coordinator.launch(
            task_1="change a", scope_1="a.txt",
            task_2="change b", scope_2="b.txt",
            independent=True, runner=runner,
            worker_started=on_started, worker_finished=on_finished)
        self.assertEqual(len(started), 2)
        self.assertEqual(sorted(started), sorted(finished))
        self.assertEqual(len(cleanup_callbacks), 2)
        result = coordinator.merge(bundle.bundle_id)
        self.assertTrue(result.ok, result.error)
        self.assertEqual(result.changed_paths, ("a.txt", "b.txt"))
        self.assertEqual((self.root / "a.txt").read_text(), "worker-1\n")
        self.assertEqual((self.root / "b.txt").read_text(), "worker-2\n")

    def test_combined_patch_bound_is_sum_of_per_worker_bounds(self):
        coordinator = self.coordinator(
            limits=WorkerLimits(patch_max_bytes=260))

        def runner(assignment, checkout, _base):
            target = "a.txt" if assignment.assignment_id == "worker-1" else "b.txt"
            (checkout / target).write_text("changed\n", encoding="utf-8")
            return WorkerRunOutcome()

        bundle = coordinator.launch(
            task_1="a", scope_1="a.txt", task_2="b", scope_2="b.txt",
            independent=True, runner=runner)
        self.assertTrue(bundle.mergeable, [result.error for result in bundle.results])
        self.assertTrue(all(len(result.patch.encode("utf-8")) <= 260
                            for result in bundle.results))
        combined_size = sum(len(result.patch.encode("utf-8"))
                            for result in bundle.results)
        self.assertGreater(combined_size, 260)
        merged = coordinator.merge(bundle.bundle_id)
        self.assertTrue(merged.ok, merged.error)

    def test_out_of_scope_change_and_partial_worker_failure_publish_nothing(self):
        coordinator = self.coordinator()

        def runner(assignment, checkout, _base):
            if assignment.assignment_id == "worker-1":
                (checkout / "b.txt").write_text("escape\n", encoding="utf-8")
                return WorkerRunOutcome()
            return WorkerRunOutcome(status="failed", error="scripted failure")

        bundle = coordinator.launch(
            task_1="only a", scope_1="a.txt",
            task_2="only b", scope_2="b.txt",
            independent=True, runner=runner)
        self.assertFalse(bundle.mergeable)
        self.assertEqual(bundle.results[0].status, "failed")
        self.assertIn("超出宣告 scope", bundle.results[0].error)
        merged = coordinator.merge(bundle.bundle_id)
        self.assertFalse(merged.ok)
        self.assertEqual((self.root / "a.txt").read_text(), "alpha\n")
        self.assertEqual((self.root / "b.txt").read_text(), "beta\n")

    def test_registration_stop_race_returns_stopped_after_early_cleanup(self):
        coordinator = self.coordinator()
        stopped = threading.Event()
        runner_called = False

        def registration_loses_race(_thread, cleanup):
            # Mirrors ClientRegistry.register_worker losing to stop(): cleanup is
            # allowed to run before the hook raises.
            cleanup()
            stopped.set()
            raise RuntimeError("registry stopped")

        def runner(*_args):
            nonlocal runner_called
            runner_called = True
            return WorkerRunOutcome()

        bundle = coordinator.launch(
            task_1="change", scope_1="a.txt", independent=True,
            runner=runner, stop_check=stopped.is_set,
            worker_started=registration_loses_race)
        self.assertFalse(runner_called)
        self.assertEqual(bundle.results[0].status, "stopped")
        self.assertFalse(bundle.mergeable)
        self.assertEqual((self.root / "a.txt").read_text(), "alpha\n")
        self.assertEqual(self.worktree_count(), 1)

    def test_worker_head_drift_is_failed_before_patch_collection(self):
        self.write("second.txt", "second\n")
        _git(self.root, "add", "--", "second.txt")
        _git(self.root, "commit", "-qm", "second")

        def runner(_assignment, checkout, _base):
            _git(checkout, "checkout", "--detach", "HEAD^")
            (checkout / "a.txt").write_text("worker\n", encoding="utf-8")
            return WorkerRunOutcome()

        bundle = self.coordinator().launch(
            task_1="change", scope_1="a.txt", independent=True,
            runner=runner)
        self.assertFalse(bundle.mergeable)
        self.assertIn("HEAD/tree", bundle.results[0].error)
        self.assertEqual((self.root / "a.txt").read_text(), "alpha\n")

    def test_worker_index_flags_after_edit_fail_patch_collection(self):
        for path, flag in (("a.txt", "--assume-unchanged"),
                           ("b.txt", "--skip-worktree")):
            with self.subTest(flag=flag):
                def runner(_assignment, checkout, _base, target=path, option=flag):
                    (checkout / target).write_text("hidden worker edit\n",
                                                   encoding="utf-8")
                    _git(checkout, "update-index", option, target)
                    return WorkerRunOutcome()

                bundle = self.coordinator().launch(
                    task_1="hidden", scope_1=path, independent=True,
                    runner=runner)
                self.assertFalse(bundle.mergeable)
                self.assertRegex(bundle.results[0].error, "index|assume|skip")
                expected = "alpha\n" if path == "a.txt" else "beta\n"
                self.assertEqual((self.root / path).read_text(), expected)

    def test_ignored_worker_file_fails_instead_of_disappearing_or_force_adding(self):
        self.write(".gitignore", "*.secret\n")
        _git(self.root, "add", "--", ".gitignore")
        _git(self.root, "commit", "-qm", "ignore secrets")

        def runner(_assignment, checkout, _base):
            (checkout / "a.txt").write_text("worker\n", encoding="utf-8")
            (checkout / "token.secret").write_text("do-not-publish\n",
                                                    encoding="utf-8")
            return WorkerRunOutcome()

        bundle = self.coordinator().launch(
            task_1="mixed", scope_1="a.txt|token.secret", independent=True,
            runner=runner)
        self.assertFalse(bundle.mergeable)
        self.assertIn("ignore", bundle.results[0].error)
        self.assertEqual((self.root / "a.txt").read_text(), "alpha\n")
        self.assertFalse((self.root / "token.secret").exists())

    def test_new_exact_file_allowed_but_child_escape_rejected(self):
        coordinator = self.coordinator()

        def new_file(_assignment, checkout, _base):
            (checkout / "future.txt").write_text("new\n", encoding="utf-8")
            return WorkerRunOutcome()

        bundle = coordinator.launch(
            task_1="new", scope_1="future.txt", independent=True,
            runner=new_file)
        self.assertTrue(bundle.mergeable, bundle.results[0].error)
        result = coordinator.merge(bundle.bundle_id)
        self.assertTrue(result.ok, result.error)
        self.assertEqual((self.root / "future.txt").read_text(), "new\n")

    def test_absent_exact_scope_does_not_authorize_a_new_subtree(self):
        coordinator = self.coordinator()

        def child_file(_assignment, checkout, _base):
            target = checkout / "future" / "child.txt"
            target.parent.mkdir()
            target.write_text("escape\n", encoding="utf-8")
            return WorkerRunOutcome()

        bundle = coordinator.launch(
            task_1="wrong subtree", scope_1="future", independent=True,
            runner=child_file)
        self.assertFalse(bundle.mergeable)
        self.assertIn("超出宣告 scope", bundle.results[0].error)
        self.assertFalse((self.root / "future").exists())


class MergeRevalidationTest(_RepoTest):
    def test_cross_file_semantic_veto_rolls_back_publication(self):
        calls = []

        def invariant(root, changed_paths):
            calls.append(changed_paths)
            if (root / "a.txt").read_text(encoding="utf-8") != \
                    (root / "b.txt").read_text(encoding="utf-8"):
                return False, "a.txt and b.txt must remain equal"
            return True, ""

        coordinator = self.coordinator(post_publish_validator=invariant)

        def runner(_assignment, checkout, _base):
            (checkout / "a.txt").write_text("worker\n", encoding="utf-8")
            return WorkerRunOutcome()

        bundle = coordinator.launch(
            task_1="change a", scope_1="a.txt", independent=True,
            runner=runner)
        merged = coordinator.merge(bundle.bundle_id)
        self.assertFalse(merged.ok)
        self.assertIn("semantic validation veto", merged.error)
        self.assertIn("must remain equal", merged.error)
        self.assertEqual(calls, [("a.txt",)])
        self.assertEqual((self.root / "a.txt").read_text(), "alpha\n")
        self.assertEqual((self.root / "b.txt").read_text(), "beta\n")
        self.assertEqual(_git(self.root, "status", "--porcelain").stdout, "")

    def test_duplicate_result_assignment_cannot_replace_missing_worker(self):
        registry = BundleRegistry("duplicate-result-turn")
        coordinator = self.coordinator(registry=registry)

        def runner(assignment, checkout, _base):
            target = "a.txt" if assignment.assignment_id == "worker-1" else "b.txt"
            (checkout / target).write_text(assignment.assignment_id + "\n",
                                           encoding="utf-8")
            return WorkerRunOutcome()

        bundle = coordinator.launch(
            task_1="a", scope_1="a.txt", task_2="b", scope_2="b.txt",
            independent=True, runner=runner)
        registry._bundles[bundle.bundle_id] = dataclasses.replace(
            bundle, results=(bundle.results[0], bundle.results[0]))
        merged = coordinator.merge(bundle.bundle_id)
        self.assertFalse(merged.ok)
        self.assertIn("重複", merged.error)
        self.assertEqual((self.root / "a.txt").read_text(), "alpha\n")
        self.assertEqual((self.root / "b.txt").read_text(), "beta\n")

    def test_result_assignment_bijection_rejects_unknown_missing_and_extra(self):
        variants = ("unknown", "missing", "extra")
        for variant in variants:
            with self.subTest(variant=variant):
                registry = BundleRegistry(f"bijection-{variant}")
                coordinator = self.coordinator(registry=registry)

                def runner(assignment, checkout, _base):
                    target = ("a.txt" if assignment.assignment_id == "worker-1"
                              else "b.txt")
                    (checkout / target).write_text(assignment.assignment_id + "\n",
                                                   encoding="utf-8")
                    return WorkerRunOutcome()

                bundle = coordinator.launch(
                    task_1="a", scope_1="a.txt", task_2="b", scope_2="b.txt",
                    independent=True, runner=runner)
                if variant == "unknown":
                    results = (dataclasses.replace(
                        bundle.results[0], assignment_id="worker-unknown"),
                               bundle.results[1])
                elif variant == "missing":
                    results = bundle.results[:1]
                else:
                    results = (*bundle.results, bundle.results[0])
                registry._bundles[bundle.bundle_id] = dataclasses.replace(
                    bundle, results=results)
                merged = coordinator.merge(bundle.bundle_id)
                self.assertFalse(merged.ok)
                self.assertEqual((self.root / "a.txt").read_text(), "alpha\n")
                self.assertEqual((self.root / "b.txt").read_text(), "beta\n")

    def test_shadow_integration_conflict_is_atomic_and_consumes_bundle(self):
        before = {path: (self.root / path).read_bytes()
                  for path in ("a.txt", "b.txt")}
        coordinator = self.coordinator()

        def runner(assignment, checkout, _base):
            target = "a.txt" if assignment.assignment_id == "worker-1" else "b.txt"
            (checkout / target).write_text(assignment.assignment_id + "\n",
                                           encoding="utf-8")
            return WorkerRunOutcome()

        bundle = coordinator.launch(
            task_1="a", scope_1="a.txt",
            task_2="b", scope_2="b.txt", independent=True,
            runner=runner)
        self.assertTrue(bundle.mergeable)
        original_apply = GitAdapter.apply_patch
        integration_checks = 0

        def inject_second_patch_conflict(adapter, patch, *, check):
            nonlocal integration_checks
            if adapter.root != coordinator.git.root and check:
                integration_checks += 1
                if integration_checks == 2:
                    raise WorkerCoreError("injected integration conflict")
            return original_apply(adapter, patch, check=check)

        with mock.patch.object(
                GitAdapter, "apply_patch", new=inject_second_patch_conflict):
            merged = coordinator.merge(bundle.bundle_id)
        self.assertFalse(merged.ok)
        self.assertIn("integration", merged.error)
        for path, content in before.items():
            self.assertEqual((self.root / path).read_bytes(), content)
        replay = coordinator.merge(bundle.bundle_id)
        self.assertFalse(replay.ok)
        self.assertIn("已使用", replay.error)

    def test_stop_during_shadow_integration_prevents_main_publication(self):
        coordinator = self.coordinator()
        before = {path: (self.root / path).read_bytes()
                  for path in ("a.txt", "b.txt")}

        def runner(assignment, checkout, _base):
            target = "a.txt" if assignment.assignment_id == "worker-1" else "b.txt"
            (checkout / target).write_text(assignment.assignment_id + "\n",
                                           encoding="utf-8")
            return WorkerRunOutcome()

        bundle = coordinator.launch(
            task_1="a", scope_1="a.txt", task_2="b", scope_2="b.txt",
            independent=True, runner=runner)
        stopped = threading.Event()
        entered = threading.Event()
        release = threading.Event()
        main_apply_calls: list[bool] = []
        original_apply = GitAdapter.apply_patch

        def block_first_integration_apply(adapter, patch, *, check):
            if adapter.root == coordinator.git.root:
                main_apply_calls.append(check)
            elif check and not entered.is_set():
                entered.set()
                release.wait(2)
            return original_apply(adapter, patch, check=check)

        box = {}
        with mock.patch.object(
                GitAdapter, "apply_patch", new=block_first_integration_apply):
            thread = threading.Thread(target=lambda: box.setdefault(
                "result", coordinator.merge(
                    bundle.bundle_id, stop_check=stopped.is_set)))
            thread.start()
            self.assertTrue(entered.wait(1))
            stopped.set()
            release.set()
            thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertFalse(box["result"].ok)
        self.assertIn("停止", box["result"].error)
        self.assertEqual(main_apply_calls, [])
        for path, content in before.items():
            self.assertEqual((self.root / path).read_bytes(), content)
        self.assertIn("已使用", coordinator.merge(bundle.bundle_id).error)

    def test_direct_gitattributes_bypass_is_rejected_before_git_status(self):
        marker = Path(self._tmp.name) / "filter-ran"
        _git(self.root, "config", "filter.evil.clean",
             f"sh -c 'touch {marker}; cat'")
        _git(self.root, "config", "filter.evil.smudge", "cat")
        coordinator = self.coordinator()

        # Bypass assignment() deliberately to exercise the harness-side defense;
        # the real Workspace and scope parser reject this path even earlier.
        assignment = WorkerAssignment(
            "worker-1", "malicious",
            (ScopeRule(".gitattributes"),))
        snapshot = coordinator.git.capture_base((assignment,))
        lease = coordinator.git.create_detached_worktree(snapshot.commit)
        try:
            (lease.path / ".gitattributes").write_text(
                "b.txt filter=evil\n", encoding="utf-8")
            with self.assertRaisesRegex(WorkerCoreError, "gitattributes"):
                lease.adapter.generate_patch(WorkerLimits())
        finally:
            lease.cleanup()
        self.assertFalse(marker.exists(), "Git filter must not execute before rejection")

    def test_head_drift_invalidates_bundle_without_worker_publication(self):
        coordinator = self.coordinator()

        def runner(_assignment, checkout, _base):
            (checkout / "a.txt").write_text("worker\n", encoding="utf-8")
            return WorkerRunOutcome()

        bundle = coordinator.launch(
            task_1="change", scope_1="a.txt", independent=True, runner=runner)
        self.write("external.txt", "external\n")
        _git(self.root, "add", "--", "external.txt")
        _git(self.root, "commit", "-qm", "external base drift")
        result = coordinator.merge(bundle.bundle_id)
        self.assertFalse(result.ok)
        self.assertIn("偏離", result.error)
        self.assertEqual((self.root / "a.txt").read_text(), "alpha\n")
        self.assertTrue((self.root / "external.txt").is_file())

    def test_dirty_drift_invalidates_bundle_and_consumes_it(self):
        coordinator = self.coordinator()

        def runner(_assignment, checkout, _base):
            (checkout / "a.txt").write_text("worker\n", encoding="utf-8")
            return WorkerRunOutcome()

        bundle = coordinator.launch(
            task_1="change", scope_1="a.txt", independent=True, runner=runner)
        self.write("external-untracked.txt", "external\n")
        first = coordinator.merge(bundle.bundle_id)
        self.assertFalse(first.ok)
        self.assertIn("乾淨", first.error)
        self.assertEqual((self.root / "a.txt").read_text(), "alpha\n")
        second = coordinator.merge(bundle.bundle_id)
        self.assertFalse(second.ok)
        self.assertIn("已使用", second.error)

    def test_patch_and_structured_result_bounds_fail_closed(self):
        patch_limited = self.coordinator(
            limits=WorkerLimits(patch_max_bytes=120))

        def large_patch(_assignment, checkout, _base):
            (checkout / "a.txt").write_text("x" * 1000 + "\n", encoding="utf-8")
            return WorkerRunOutcome()

        bundle = patch_limited.launch(
            task_1="large", scope_1="a.txt", independent=True,
            runner=large_patch)
        self.assertEqual(bundle.results[0].status, "failed")
        self.assertIn("patch 超過", bundle.results[0].error)
        self.assertEqual((self.root / "a.txt").read_text(), "alpha\n")

        result_limited = self.coordinator(
            limits=WorkerLimits(result_max_bytes=350))

        def huge_evidence(_assignment, checkout, _base):
            (checkout / "b.txt").write_text("changed\n", encoding="utf-8")
            return WorkerRunOutcome(
                evidence=(WorkerEvidence("note", True, "y" * 2000),))

        bundle = result_limited.launch(
            task_1="evidence", scope_1="b.txt", independent=True,
            runner=huge_evidence)
        self.assertEqual(bundle.results[0].status, "failed")
        self.assertIn("structured result 超過", bundle.results[0].error)
        self.assertFalse(result_limited.merge(bundle.bundle_id).ok)

        evidence_limited = self.coordinator(
            limits=WorkerLimits(max_evidence_items=1))

        def too_much_evidence(_assignment, checkout, _base):
            (checkout / "b.txt").write_text("evidence\n", encoding="utf-8")
            return WorkerRunOutcome(evidence=(
                WorkerEvidence("one", True),
                WorkerEvidence("two", True),
            ))

        bundle = evidence_limited.launch(
            task_1="evidence count", scope_1="b.txt", independent=True,
            runner=too_much_evidence)
        self.assertEqual(bundle.results[0].status, "failed")
        self.assertIn("evidence", bundle.results[0].error)
        self.assertFalse(evidence_limited.merge(bundle.bundle_id).ok)

    def test_patch_index_object_and_mode_must_match_base(self):
        for name, transform in (
            ("object", lambda patch: patch.replace(
                "4a58007052a65fbc2fc3f910f2855f45a4058e74",
                "1" * 40, 1)),
            ("mode", lambda patch: patch.replace(" 100644\n", " 100755\n", 1)),
        ):
            with self.subTest(name=name):
                registry = BundleRegistry("turn-" + name)
                coordinator = self.coordinator(registry=registry)

                def runner(_assignment, checkout, _base):
                    (checkout / "a.txt").write_text("worker\n", encoding="utf-8")
                    return WorkerRunOutcome()

                bundle = coordinator.launch(
                    task_1="change", scope_1="a.txt", independent=True,
                    runner=runner)
                patch = transform(bundle.results[0].patch)
                tampered_result = dataclasses.replace(
                    bundle.results[0], patch=patch,
                    patch_sha256=hashlib.sha256(patch.encode("utf-8")).hexdigest())
                registry._bundles[bundle.bundle_id] = dataclasses.replace(
                    bundle, results=(tampered_result,))
                merged = coordinator.merge(bundle.bundle_id)
                self.assertFalse(merged.ok)
                self.assertIn("base", merged.error)
                self.assertEqual((self.root / "a.txt").read_text(), "alpha\n")

    def test_patch_hash_tamper_rejected_before_main_change(self):
        registry = BundleRegistry("turn")
        coordinator = self.coordinator(registry=registry)

        def runner(_assignment, checkout, _base):
            (checkout / "a.txt").write_text("worker\n", encoding="utf-8")
            return WorkerRunOutcome()

        bundle = coordinator.launch(
            task_1="change", scope_1="a.txt", independent=True, runner=runner)
        tampered_result = dataclasses.replace(bundle.results[0], patch_sha256="0" * 64)
        tampered = dataclasses.replace(bundle, results=(tampered_result,))
        # Replace the in-memory object to simulate corruption after collection; the
        # public merge path must independently recompute every patch hash.
        registry._bundles[bundle.bundle_id] = tampered
        result = coordinator.merge(bundle.bundle_id)
        self.assertFalse(result.ok)
        self.assertIn("SHA-256", result.error)
        self.assertEqual((self.root / "a.txt").read_text(), "alpha\n")

    def test_partial_publication_failure_rolls_back_existing_and_new_files(self):
        coordinator = self.coordinator()

        def runner(assignment, checkout, _base):
            if assignment.assignment_id == "worker-1":
                (checkout / "a.txt").write_text("worker\n", encoding="utf-8")
            else:
                target = checkout / "newdir" / "new.txt"
                target.parent.mkdir()
                target.write_text("new\n", encoding="utf-8")
            return WorkerRunOutcome()

        bundle = coordinator.launch(
            task_1="change existing", scope_1="a.txt",
            task_2="create new", scope_2="newdir/",
            independent=True, runner=runner)
        self.assertTrue(bundle.mergeable)
        original_apply = coordinator.git.apply_patch

        def fail_after_partial_write(patch, *, check):
            if check:
                return original_apply(patch, check=True)
            (self.root / "a.txt").write_text("partial\n", encoding="utf-8")
            target = self.root / "newdir" / "new.txt"
            target.parent.mkdir()
            target.write_text("partial new\n", encoding="utf-8")
            raise WorkerCoreError("scripted publication I/O failure")

        coordinator.git.apply_patch = fail_after_partial_write
        result = coordinator.merge(bundle.bundle_id)
        self.assertFalse(result.ok)
        self.assertIn("scripted publication", result.error)
        self.assertEqual((self.root / "a.txt").read_text(), "alpha\n")
        self.assertFalse((self.root / "newdir").exists())
        self.assertEqual(_git(self.root, "status", "--porcelain").stdout, "")


if __name__ == "__main__":
    unittest.main()
