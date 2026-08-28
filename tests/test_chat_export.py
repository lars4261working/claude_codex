"""Markdown audit-export privacy, trace, and atomic-write tests."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from ccb.agent.trajectory import EventKind, EventSource, EventState, TraceStore
from ccb.chat.conversation import Conversation
from ccb.chat.export import (
    ExportRequest,
    export_conversation,
    parse_request,
    render_markdown,
)


class ExportRequestTest(unittest.TestCase):
    def test_legacy_path_and_explicit_modes(self):
        self.assertEqual(parse_request("report.md"),
                         ExportRequest("concise", "report.md"))
        self.assertEqual(
            parse_request("diagnostic-redacted 'my report.md'"),
            ExportRequest("diagnostic-redacted", "my report.md"))
        self.assertEqual(
            parse_request("--mode=full-local /tmp/a.md"),
            ExportRequest("full-local", "/tmp/a.md"))
        with self.assertRaises(ValueError):
            parse_request("--mode=unknown x.md")


class MarkdownAuditExportTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ccb-export-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.chat_dir = self.root / "chat"
        self.trace_root = self.root / "traces"
        self.conv = Conversation.new(self.chat_dir)
        self.conv.title = "Audit /Users/lars/private"
        self.conv.add_user("inspect /Users/lars/private with sk-abcdefghijklmnop")

        store = TraceStore(self.trace_root)
        self.journal = store.journal(
            self.conv.id, trace_id="trace-export", turn_id="turn-export")
        blobs = store.blobs(self.conv.id, max_bytes=1024 * 1024)
        raw_ref = blobs.put("RAW_BLOB_SECRET password=hunter2")
        started = self.journal.append(
            EventKind.TURN_STARTED, source=EventSource.HARNESS,
            state=EventState.STARTED,
            payload={"path": "/Users/lars/private",
                     "authorization": "Bearer abcdefghijklmnop"},
            durable=True)
        self.journal.append(
            EventKind.TURN_FINISHED, source=EventSource.HARNESS,
            state=EventState.SUCCEEDED, parent_span_id=started.span_id,
            payload={"outcome": "partial"}, payload_ref=raw_ref,
            durable=True)

        self.conv.add_assistant(
            "qwen", "Qwen3.8-27B", "Useful partial result", True,
            activities=["💭 backend thought", "read_file /Users/lars/private",
                        "tool token sk-abcdefghijklmnop"],
            trace_id="trace-export", turn_id="turn-export",
            outcome="partial",
            evidence=[{
                "evidence_id": "evidence-1", "verified": True,
                "kind": "read", "path": "/Users/lars/private",
                "metadata": {"password": "hunter2"},
            }],
            pending_work=["run tests with password=hunter2"],
            durable_progress="- read_file complete: /Users/lars/private",
            prompt_reference={
                "system_sha256": "a" * 64,
                "tool_schema_sha256": "b" * 64,
                "trajectory_schema": 1,
            })
        self.conv.save()

    def test_concise_is_legacy_compatible_and_declares_omissions(self):
        text, warnings = render_markdown(
            self.conv, trace_root=self.trace_root, mode="concise")
        self.assertEqual(warnings, [])
        self.assertIn("Useful partial result", text)
        self.assertIn("partial / 部分完成", text)
        self.assertNotIn("backend thought", text)
        self.assertNotIn("Causal spans", text)
        self.assertIn("concise 不包含 causal spans", text)

    def test_diagnostic_redacts_secrets_and_includes_provenance(self):
        text, warnings = render_markdown(
            self.conv, trace_root=self.trace_root,
            mode="diagnostic-redacted")
        self.assertEqual(warnings, [])
        self.assertIn("Backend-emitted timeline", text)
        self.assertIn("Evidence provenance", text)
        self.assertIn("Causal spans", text)
        self.assertIn("Prompt/version reference", text)
        self.assertIn("[REDACTED]", text)
        self.assertIn("/Users/<redacted>", text)
        self.assertNotIn("hunter2", text)
        self.assertNotIn("sk-abcdefghijklmnop", text)
        self.assertNotIn("RAW_BLOB_SECRET", text)

    def test_full_local_warns_and_includes_available_raw_material(self):
        text, warnings = render_markdown(
            self.conv, trace_root=self.trace_root, mode="full-local")
        self.assertTrue(warnings)
        self.assertIn("backend thought", text)
        self.assertIn("sk-abcdefghijklmnop", text)
        self.assertIn("RAW_BLOB_SECRET", text)
        self.assertIn("Full-local export", text)

    def test_atomic_export_is_private_and_survives_reload(self):
        target = self.root / "out" / "audit.md"
        result = export_conversation(
            self.conv, trace_root=self.trace_root,
            default_dir=self.root / "default",
            request=ExportRequest("diagnostic-redacted", str(target)))
        self.assertEqual(result.path, target)
        self.assertTrue(target.is_file())
        self.assertEqual(os.stat(target).st_mode & 0o777, 0o600)
        self.assertEqual(list(target.parent.glob("*.tmp")), [])
        loaded = Conversation.load(self.chat_dir, self.conv.id)
        replay, _ = render_markdown(
            loaded, trace_root=self.trace_root,
            mode="diagnostic-redacted")
        self.assertIn("trace-export", replay)

    def test_missing_reasoning_and_legacy_trace_are_explicit(self):
        legacy = Conversation.new(self.chat_dir)
        legacy.add_user("hello")
        legacy.add_assistant("qwen", "Q", "plain response", True)
        text, _ = render_markdown(
            legacy, trace_root=self.trace_root,
            mode="diagnostic-redacted")
        self.assertIn("legacy/unverified", text)
        self.assertIn("Backend emitted no thinking/activity", text)
        self.assertIn("No valid turn identifier", text)


if __name__ == "__main__":
    unittest.main()
