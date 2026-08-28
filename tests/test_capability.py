"""Path preflight, escalation policy and tool-schema quality tests."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ccb.agent.capability import (
    CapabilityBroker, extract_explicit_paths, preflight_explicit_paths,
)
from ccb.agent.sandbox import Workspace
from ccb.agent.tools import available_tools, lint_tool_schemas, openai_schema


class PathPreflightTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ccb-path-preflight-"))
        self.project = self.tmp / "project"
        self.external = self.tmp / "external"
        self.project.mkdir()
        self.external.mkdir()
        (self.project / "src").mkdir()
        (self.project / "src" / "main.c").write_text("int main(void){}")
        (self.external / "notes.md").write_text("notes")

    def test_extract_and_classify_file_directory_and_missing(self):
        workspace = Workspace(self.project, permission="workspace-write")
        text = f"請研究 {self.project / 'src'} 與 `src/main.c`"
        paths = extract_explicit_paths(text)
        self.assertIn(str(self.project / "src"), paths)
        self.assertIn("src/main.c", paths)
        results = preflight_explicit_paths(workspace, text)
        self.assertEqual({item.status for item in results}, {"file", "directory"})
        missing = preflight_explicit_paths(workspace, "查看 src/missing.c")
        self.assertEqual(missing[0].status, "not-found")

    def test_out_of_scope_becomes_readable_after_scope(self):
        raw = str(self.external / "notes.md")
        denied = preflight_explicit_paths(
            Workspace(self.project, permission="read-only"), f"讀取 {raw}")[0]
        self.assertEqual(denied.status, "out-of-scope")
        allowed = preflight_explicit_paths(
            Workspace(self.project, permission="read-only",
                      extra_roots=[self.external]), f"讀取 {raw}")[0]
        self.assertEqual(allowed.status, "file")
        self.assertTrue(allowed.readable)


class CapabilityBrokerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ccb-capability-"))

    def test_read_can_activate_but_write_and_web_respect_policy(self):
        workspace = Workspace(
            self.tmp, permission="read-only", allow_web=False)
        catalog = available_tools(workspace)
        broker = CapabilityBroker(workspace, catalog, initial=[])
        read = broker.request({"tool_names": ["read_file"]})
        self.assertTrue(read.approved)
        self.assertEqual([spec.name for spec in broker.activate_pending()],
                         ["read_file"])
        write = broker.request({"tool_names": ["edit_file"]})
        self.assertFalse(write.approved)
        self.assertTrue(any("permission" in reason for reason in write.denied))
        web = broker.request({"tool_names": ["web_search"]})
        self.assertFalse(web.approved)
        self.assertTrue(any("qwen_web_access" in reason for reason in web.denied))

    def test_explicit_allowlist_is_a_hard_ceiling(self):
        workspace = Workspace(self.tmp, permission="workspace-write")
        catalog = available_tools(workspace)
        broker = CapabilityBroker(
            workspace, catalog, initial=[], explicit_allowlist=["read_file"])
        denied = broker.request({"tool_names": ["run_tests"]})
        self.assertFalse(denied.approved)
        self.assertTrue(any("qwen_tool_names" in reason
                            for reason in denied.denied))

    def test_every_exposed_schema_has_guidance_boundaries_failure_and_example(self):
        workspace = Workspace(
            self.tmp, permission="workspace-write", allow_web=True)
        specs = available_tools(workspace)
        self.assertEqual(lint_tool_schemas(specs), [])
        for item in openai_schema(specs):
            description = item["function"]["description"]
            for marker in ("Use guidance:", "Boundary:",
                           "Failure semantics:", "Example arguments:"):
                self.assertIn(marker, description)


if __name__ == "__main__":
    unittest.main()
