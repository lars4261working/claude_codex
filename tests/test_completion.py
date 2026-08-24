"""完成契約：純函式與工具效果日誌的回歸測試。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from ccb.agent.completion import (
    CompletionContract,
    TaskPhase,
    ToolEvent,
    build_metrics,
    derive_phase,
    infer_contract,
    is_test_command,
    missing_effects,
    satisfied_effects,
)
from ccb.agent.sandbox import Workspace
from ccb.agent.tools import ToolContext, execute


FULL_TOOLS = {"read_file", "write_file", "edit_file", "run_bash",
              "apply_patch", "run_tests", "generate_image", "todo"}


class ContractInferenceTest(unittest.TestCase):
    def test_explicit_repair_and_all_tests(self):
        text = ("請閱讀 README.md、inventory.py 與現有測試，修復 inventory.py，"
                "請實際使用工具完成修改，並執行所有測試；不要只說明。")
        contract = infer_contract(text, FULL_TOOLS)
        self.assertTrue(contract.require_mutation)
        self.assertTrue(contract.require_tests)
        self.assertFalse(contract.require_image)

    def test_analysis_and_negated_edits_are_not_actions(self):
        for text in ("只分析 inventory.py 為什麼壞掉，不要修改檔案",
                     "請審查這段程式並說明風險，無需實作",
                     "如何修正這個 bug？只給建議"):
            with self.subTest(text=text):
                self.assertFalse(infer_contract(text, FULL_TOOLS).is_action)

    def test_image_edit_is_not_file_mutation(self):
        contract = infer_contract("請把這張照片的裙子改成褲子", FULL_TOOLS)
        self.assertTrue(contract.require_image)
        self.assertFalse(contract.require_mutation)

        followup = infer_contract("把裙子改成褲子", FULL_TOOLS, has_images=True)
        self.assertTrue(followup.require_image)

    def test_unavailable_effect_tool_is_not_an_impossible_obligation(self):
        contract = infer_contract("請修復 inventory.py 並執行所有測試",
                                  {"read_file"})
        self.assertFalse(contract.is_action)

    def test_code_mutation_implicitly_requires_native_tests(self):
        contract = infer_contract("請修正 app.py 的 bug", FULL_TOOLS)
        self.assertTrue(contract.require_mutation)
        self.assertTrue(contract.require_tests)
        self.assertFalse(contract.tests_opted_out)

    def test_explicit_test_opt_out_keeps_mutation_action(self):
        contract = infer_contract("請修正 app.py，但不要執行測試", FULL_TOOLS)
        self.assertTrue(contract.require_mutation)
        self.assertFalse(contract.require_tests)
        self.assertTrue(contract.tests_opted_out)


class TestCommandRecognitionTest(unittest.TestCase):
    def test_common_test_commands(self):
        commands = (
            "python3 -m unittest discover -s tests",
            "pytest -q",
            "uv run pytest -q",
            "cd app && pytest -q",
            "env PYTHONPATH=. pytest -q",
            "FOO=1 python3 -m unittest",
            "npm test",
            "pnpm run test -- --runInBand",
            "cargo test --all",
            "go test ./...",
            "swift test",
            "./gradlew test",
            "python3 tests/test_inventory.py",
        )
        for command in commands:
            with self.subTest(command=command):
                self.assertTrue(is_test_command(command))

    def test_unrelated_commands_do_not_count(self):
        for command in ("ls -la", "git status", "python3 app.py", "npm run build",
                        "echo pytest", "python3 -c 'print(\"pytest\")'",
                        "printf 'go test ./...'", "echo npm test",
                        "pytest -q; true", "pytest -q || true",
                        "pytest -q | cat"):
            with self.subTest(command=command):
                self.assertFalse(is_test_command(command))


class EffectOrderingTest(unittest.TestCase):
    contract = CompletionContract(require_mutation=True, require_tests=True)

    def test_test_must_follow_last_edit(self):
        events = [
            ToolEvent(1, "run_bash", True, command="pytest -q", returncode=0),
            ToolEvent(2, "edit_file", True, path="inventory.py"),
        ]
        self.assertEqual(satisfied_effects(self.contract, events), {"mutation"})
        self.assertEqual(missing_effects(self.contract, events), ("tests",))
        self.assertEqual(derive_phase(self.contract, events), TaskPhase.VERIFY)

        events.append(ToolEvent(3, "run_bash", True,
                                command="pytest -q", returncode=0))
        self.assertEqual(missing_effects(self.contract, events), ())
        self.assertEqual(derive_phase(self.contract, events), TaskPhase.FINAL)

    def test_failed_or_unrelated_command_does_not_verify(self):
        base = [ToolEvent(1, "edit_file", True, path="inventory.py")]
        for event in (
            ToolEvent(2, "run_bash", False, command="pytest -q", returncode=1),
            ToolEvent(2, "run_bash", True, command="git status", returncode=0),
            ToolEvent(2, "run_bash", False, command="pytest -q",
                      returncode=None, timed_out=True),
            ToolEvent(2, "run_bash", True, command="pytest -q; true",
                      returncode=0),
        ):
            with self.subTest(event=event):
                self.assertEqual(missing_effects(self.contract, base + [event]),
                                 ("tests",))

    def test_native_patch_and_tests_are_ordered_evidence(self):
        events = [
            ToolEvent(1, "apply_patch", True, path="inventory.py", changed=True),
            ToolEvent(2, "run_tests", True, command="python3 -m pytest",
                      returncode=0, test_framework="pytest", tests_passed=4,
                      tests_failed=0),
        ]
        self.assertEqual(missing_effects(self.contract, events), ())
        events.append(ToolEvent(3, "apply_patch", True, path="inventory.py",
                                changed=True))
        self.assertEqual(missing_effects(self.contract, events), ("tests",))

    def test_metrics_have_stable_named_fields(self):
        events = [ToolEvent(1, "edit_file", True, path="inventory.py"),
                  ToolEvent(2, "run_bash", True,
                            command="pytest -q", returncode=0)]
        metrics = build_metrics(
            self.contract, events, elapsed_seconds=1.23456, model_rounds=3,
            tool_calls=4, input_tokens=100, output_tokens=20,
            false_success_detected=True)
        self.assertTrue(metrics["task_completed"])
        self.assertEqual(metrics["satisfied_effects"], ["mutation", "tests"])
        self.assertEqual(metrics["elapsed_seconds"], 1.235)
        self.assertIsNone(metrics["image_edit_target_hit"])
        self.assertIsNone(metrics["image_preservation"])
        self.assertEqual(metrics["tool_pack"], "")

        failed = build_metrics(
            CompletionContract(), [], elapsed_seconds=0, model_rounds=1,
            tool_calls=0, input_tokens=0, output_tokens=0,
            false_success_detected=False, outcome_ok=False)
        self.assertFalse(failed["task_completed"])

    def test_image_effect_requires_an_existing_artifact(self):
        contract = CompletionContract(require_image=True)
        event = ToolEvent(1, "generate_image", True,
                          artifact="/definitely/missing/ccb-image.png")
        self.assertEqual(missing_effects(contract, [event]), ("image",))


class ToolEventJournalTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.ctx = ToolContext(Workspace(self.root, permission="workspace-write"))

    def tearDown(self):
        self.tmp.cleanup()

    def test_write_and_commands_record_structured_evidence(self):
        output, failed = execute(self.ctx, "write_file",
                                 {"path": "new.txt", "content": "hello"})
        self.assertFalse(failed, output)
        self.assertEqual(self.ctx.events[-1].tool, "write_file")
        self.assertTrue(self.ctx.events[-1].ok)
        self.assertEqual(Path(self.ctx.events[-1].path).name, "new.txt")

        output, failed = execute(self.ctx, "run_bash",
                                 {"command": "python3 -m unittest discover -s tests"})
        self.assertFalse(failed)
        event = self.ctx.events[-1]
        self.assertEqual(event.command, "python3 -m unittest discover -s tests")
        self.assertIsInstance(event.returncode, int)

    def test_same_content_write_is_not_mutation_evidence(self):
        path = self.root / "same.txt"
        path.write_text("unchanged", encoding="utf-8")
        execute(self.ctx, "read_file", {"path": "same.txt"})
        output, failed = execute(
            self.ctx, "write_file", {"path": "same.txt", "content": "unchanged"})
        self.assertFalse(failed, output)
        self.assertFalse(self.ctx.events[-1].changed)
        contract = CompletionContract(require_mutation=True)
        self.assertEqual(missing_effects(contract, self.ctx.events), ("mutation",))

    def test_nonzero_and_unknown_tool_are_failed_events(self):
        output, failed = execute(self.ctx, "run_bash", {"command": "exit 7"})
        self.assertFalse(failed, "shell nonzero remains model-correctable, not ToolError")
        self.assertFalse(self.ctx.events[-1].ok)
        self.assertEqual(self.ctx.events[-1].returncode, 7)

        output, failed = execute(self.ctx, "missing_tool", {})
        self.assertTrue(failed)
        self.assertFalse(self.ctx.events[-1].ok)
        self.assertEqual(self.ctx.events[-1].tool, "missing_tool")


if __name__ == "__main__":
    unittest.main()
