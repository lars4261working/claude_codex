"""Qwen action checkpoint validation, minimization, and summaries."""

from __future__ import annotations

import unittest

from ccb.agent.checkpoint import (build_checkpoint, is_resume_request,
                                  public_summary, restore_checkpoint, summary)
from ccb.agent.completion import CompletionContract, ToolEvent, missing_effects


class ResumeIntentTest(unittest.TestCase):
    def test_narrow_explicit_phrases_match(self):
        for text in ("繼續", "繼續上次未完成的任務", "接著完成剛才工作",
                     "continue", "resume the unfinished task"):
            with self.subTest(text=text):
                self.assertTrue(is_resume_request(text))

    def test_unrelated_use_of_continue_does_not_match(self):
        for text in ("繼續說明 Python 的歷史", "請繼續產生三個選項",
                     "continue reading this file", "resume.pdf 在哪裡"):
            with self.subTest(text=text):
                self.assertFalse(is_resume_request(text))


class CheckpointDataTest(unittest.TestCase):
    contract = CompletionContract(require_mutation=True, require_tests=True)

    def test_round_trip_preserves_order_contract_todos_and_counts(self):
        events = [
            ToolEvent(5, "apply_patch", True, path="/tmp/app.py", changed=True),
            ToolEvent(9, "run_tests", False, command="python3 -m pytest",
                      returncode=1, test_framework="pytest", tests_passed=3,
                      tests_failed=1),
        ]
        raw = build_checkpoint(
            "請修正 app.py", self.contract, events,
            [{"status": "in_progress", "content": "修測試"}],
            repair_attempts=1)
        restored = restore_checkpoint(raw)
        self.assertIsNotNone(restored)
        self.assertEqual([event.sequence for event in restored.events], [1, 2])
        self.assertEqual(restored.events[-1].tests_failed, 1)
        self.assertEqual(restored.repair_attempts, 1)
        self.assertTrue(restored.contract.require_tests)
        self.assertEqual(restored.todos[0]["content"], "修測試")

    def test_raw_outputs_reasoning_and_generic_commands_are_never_saved(self):
        events = [
            ToolEvent(1, "run_bash", True,
                      command="SECRET_TOKEN=abc python3 app.py", returncode=0),
            ToolEvent(2, "run_tests", False, command="python3 -m pytest",
                      returncode=1),
        ]
        raw = build_checkpoint("修程式", self.contract, events, [])
        rendered = repr(raw)
        self.assertNotIn("SECRET_TOKEN", rendered)
        self.assertNotIn("stdout", rendered)
        self.assertNotIn("reasoning", rendered)
        self.assertEqual(raw["events"][1]["command"], "python3 -m pytest")

    def test_invalid_version_and_shape_are_rejected(self):
        self.assertIsNone(restore_checkpoint({"version": 999}))
        raw = build_checkpoint("修程式", self.contract, [], [])
        raw["events"] = "not-a-list"
        self.assertIsNone(restore_checkpoint(raw))

    def test_public_summary_exposes_no_question_or_paths(self):
        raw = build_checkpoint(
            "修正含有 private-name 的檔案", self.contract,
            [ToolEvent(1, "apply_patch", True,
                       path="/private/secret/app.py", changed=True)], [])
        shown = public_summary(raw)
        self.assertIn("phase=verify", shown)
        self.assertIn("測試", shown)
        self.assertNotIn("private-name", shown)
        self.assertNotIn("/private/secret", shown)
        trusted = summary(restore_checkpoint(raw))
        self.assertIn("原始任務", trusted)

    def test_web_queries_urls_and_sources_are_not_persisted(self):
        contract = CompletionContract(require_web_source=True,
                                      require_download=True)
        events = [
            ToolEvent(1, "web_search", True,
                      url="https://search.example/?q=private-token"),
            ToolEvent(2, "read_webpage", True, source_id="S1",
                      url="https://docs.example/?token=secret"),
            ToolEvent(3, "download_file", True,
                      url="https://files.example/?token=secret",
                      artifact="/tmp/data.bin", content_type="application/octet-stream",
                      byte_count=12, sha256="a" * 64),
        ]
        raw = build_checkpoint("請下載並附來源", contract, events, [])
        rendered = repr(raw)
        self.assertNotIn("private-token", rendered)
        self.assertNotIn("docs.example", rendered)
        self.assertNotIn("files.example", rendered)
        self.assertNotIn("source_id", rendered)
        self.assertEqual(len(raw["events"]), 1)
        self.assertEqual(raw["events"][0]["tool"], "download_file")
        self.assertEqual(raw["events"][0]["sha256"], "a" * 64)
        restored = restore_checkpoint(raw)
        self.assertEqual(missing_effects(restored.contract, restored.events),
                         ("web_source", "download"))


if __name__ == "__main__":
    unittest.main()
