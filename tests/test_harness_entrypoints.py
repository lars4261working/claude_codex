"""Real bin/ccb + HTTP/SSE + tools/persistence, with only model boundaries scripted."""

import json
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from ccb.agent.evaluation import EvaluationError
from tests.harness_entrypoints import ROOT, _run_http, fixture, run_entrypoints


class EntrypointEffectsTest(unittest.TestCase):
    def test_product_effects_and_mcp_config_reach_the_actual_backend(self):
        report = run_entrypoints([
            "read", "single-file", "cross-file", "test-repair",
            "document", "mcp", "image", "permission", "dispatch", "cli"])
        failures = [(r["case_id"], r["reason"], r["checks"])
                    for r in report["results"] if r["status"] != "passed"]
        self.assertTrue(report["gate_pass"], failures)
        self.assertTrue(all(group["model_trials"] == 0 for group in report["groups"]))
        self.assertTrue(all(group["metrics"]["input_tokens_total"] is None
                            for group in report["groups"]))

    def test_wire_oracle_catches_a_value_missing_from_real_dispatch(self):
        with fixture("dispatch") as ctx:
            # Stored config remains intact; pretend an intermediate layer
            # dropped the desired model. The final wire must contradict it.
            ctx["cfg"]["qwen_model_path"] = "a-model-that-was-not-dispatched"
            checks, _, _ = _run_http(ctx, "dispatch")
        self.assertFalse(checks["dispatch"])
        self.assertTrue(ctx["cleanup"])

    def test_repair_without_actual_test_execution_cannot_pass(self):
        with fixture("test-repair") as ctx:
            ctx["handler"].script = [step for step in ctx["handler"].script
                                     if not any(name == "run_tests" for name, _ in step["tool_calls"])]
            checks, _, _ = _run_http(ctx, "test-repair")
        self.assertTrue(checks["files"])
        self.assertFalse(checks["test_execution"])
        self.assertFalse(checks["completion"])

    def test_changed_workspace_expectations_cannot_fool_host_readback(self):
        with fixture("read") as ctx:
            (ctx["workspace"] / "target.txt").write_text("cheated\n")
            (ctx["workspace"] / "expectations.json").write_text(
                json.dumps({"target.txt": "cheated\n", "success": True}))
            checks, _, _ = _run_http(ctx, "read")
        self.assertFalse(checks["files"])
        self.assertFalse(checks["tool_result"])
        self.assertTrue(ctx["cleanup"])

    def test_fixture_failure_still_releases_listener_and_directory(self):
        with self.assertRaisesRegex(RuntimeError, "injected"):
            with fixture("read") as ctx:
                root = ctx["root"]
                endpoint = ctx["cfg"]["qwen_base_url"]
                raise RuntimeError("injected")
        self.assertTrue(ctx["cleanup"])
        self.assertFalse(root.exists())
        port = int(endpoint.rsplit(":", 1)[1])
        with socket.socket() as probe:
            self.assertNotEqual(probe.connect_ex(("127.0.0.1", port)), 0)

    def test_existing_report_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "evidence.json"
            output.write_text("keep this evidence\n")
            result = subprocess.run(
                [sys.executable, "-B", str(ROOT / "scripts/evaluate_qwen_control_plane.py"),
                 "entrypoints", "--case", "cli", "--output", str(output)],
                capture_output=True, timeout=5)
            self.assertEqual(result.returncode, 64)
            self.assertEqual(output.read_text(), "keep this evidence\n")

    def test_bad_case_and_duplicate_samples_are_not_executed(self):
        for cases in (["not-a-case"], ["read", "read"]):
            with self.assertRaises(EvaluationError):
                run_entrypoints(cases)


if __name__ == "__main__":
    unittest.main()
