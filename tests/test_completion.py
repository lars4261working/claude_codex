"""完成契約：純函式與工具效果日誌的回歸測試。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from ccb.agent.completion import (
    CompletionContract,
    TaskPhase,
    ToolEvent,
    append_source_footer,
    build_metrics,
    derive_phase,
    infer_contract,
    is_test_command,
    missing_effects,
    satisfied_effects,
)
from ccb.agent.sandbox import Workspace
from ccb.agent.tools import ToolContext, execute, web_intents_for_task


FULL_TOOLS = {"read_file", "write_file", "edit_file", "run_bash",
              "apply_patch", "run_tests", "generate_image", "todo",
              "web_search", "read_webpage", "download_file"}


class ContractInferenceTest(unittest.TestCase):
    def test_web_selection_and_completion_intents_stay_aligned(self):
        # Selection/preflight and completion deliberately live in different
        # modules.  This corpus prevents one regex from evolving without the
        # other and reopening a false-success path.
        requests = (
            "Search Python packaging documentation",
            "幫我搜尋 Qwen Image Edit LoRA",
            "請附來源",
            "Search app.py for TODO",
            "查一下工作區 config",
            "Download https://example.com/data.bin to artifacts/data.bin",
            "Download https://example.com/page.html and summarize it.",
        )
        for text in requests:
            with self.subTest(text=text):
                contract = infer_contract(text, FULL_TOOLS)
                self.assertEqual(
                    (contract.require_web_source, contract.require_download),
                    web_intents_for_task(text),
                )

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

    def test_standalone_document_writes_do_not_invent_a_test_obligation(self):
        """建立介紹文件要驗證有寫入，但不能佇造一個沒有意義的測試義務。"""
        for text in (
                "幫我在 /tmp 寫入一份銀虎斑貓介紹.md 文件",
                "請建立一個 HTML 頁面預覽這張圖並介紹",
                "更新 README.md 的安裝說明",
        ):
            with self.subTest(text=text):
                contract = infer_contract(text, FULL_TOOLS)
                self.assertTrue(contract.require_mutation)
                self.assertFalse(contract.require_tests)

    def test_explicit_test_opt_out_keeps_mutation_action(self):
        contract = infer_contract("請修正 app.py，但不要執行測試", FULL_TOOLS)
        self.assertTrue(contract.require_mutation)
        self.assertFalse(contract.require_tests)
        self.assertTrue(contract.tests_opted_out)

    def test_web_and_download_require_real_tool_effects(self):
        research = infer_contract(
            "請搜尋網路最新版本並附上來源", FULL_TOOLS)
        self.assertTrue(research.require_web_source)
        self.assertFalse(research.require_download)
        download = infer_contract(
            "請下載 https://example.com/data.bin 到檔案", FULL_TOOLS)
        self.assertFalse(download.require_web_source,
                         "binary download must not require an unreadable page source")
        self.assertTrue(download.require_download)

        researched_download = infer_contract(
            "請搜尋最新資料、附來源，再下載 https://example.com/data.bin",
            FULL_TOOLS)
        self.assertTrue(researched_download.require_web_source)
        self.assertTrue(researched_download.require_download)

        mixed_urls = infer_contract(
            ("請下載 https://example.com/data.bin，並讀取 "
             "https://example.com/docs 的說明"), FULL_TOOLS)
        self.assertTrue(mixed_urls.require_web_source)
        self.assertTrue(mixed_urls.require_download)

        for text in (
                "Download https://example.com/page.html and summarize it.",
                "Download https://example.com/page.html, then explain its contents.",
                "Save https://example.com/data.json and inspect it."):
            with self.subTest(text=text):
                mixed_english = infer_contract(text, FULL_TOOLS)
                self.assertTrue(mixed_english.require_web_source)
                self.assertTrue(mixed_english.require_download)

        english_binary = infer_contract(
            "Download https://example.com/data.bin to artifacts/data.bin",
            FULL_TOOLS)
        self.assertFalse(english_binary.require_web_source)
        self.assertTrue(english_binary.require_download)

    def test_explicit_english_web_requests_require_a_read_source(self):
        requests = (
            "Search Python packaging documentation",
            "Please browse MDN for fetch examples",
            "Could you look up Qwen benchmarks?",
            "Cite the source for that claim",
            "Provide links for this recommendation",
            "List references for this answer",
            "Find a source supporting this statement",
            "Show sources for this answer",
            "Give me links for this claim",
            "I need references for this answer",
            "What sources support this?",
            "Where are the sources?",
            "Where can I find sources?",
            "Sources for this claim",
            "Sources: please list them",
            "Links: please provide them",
            "References: please find them",
        )
        for text in requests:
            with self.subTest(text=text):
                contract = infer_contract(text, FULL_TOOLS)
                self.assertTrue(contract.require_web_source)
                self.assertFalse(contract.require_download)

    def test_explicit_chinese_web_requests_require_a_read_source(self):
        requests = (
            "幫我搜尋 Qwen Image Edit LoRA",
            "請查一下 PEP 8",
            "找一下 Qwen benchmark",
            "請給我這個說法的來源",
            "請附來源",
            "PEP 8 有哪些參考連結？",
            "給我參考資料",
            "列出參考資料",
            "提供參考資料",
            "資料來源？",
            "這個說法的來源？",
            "來源在哪裡？",
        )
        for text in requests:
            with self.subTest(text=text):
                contract = infer_contract(text, FULL_TOOLS)
                self.assertTrue(contract.require_web_source)
                self.assertFalse(contract.require_download)

    def test_explicit_local_english_searches_do_not_require_web(self):
        local_requests = (
            "Could you search the workspace for TODO?",
            "Search app.py for TODO",
            "Please browse the project files for LICENSE",
            "Look up Widget in src/models.py",
            "find sources.py",
            "Find source files in the project",
            "List references in README.md",
            "Find links in app.py",
            "List source files in the project",
            "Show source files in app.py",
            "Sources for README.md",
            "搜尋目前 config 設定",
            "查詢目前 app.py 內容",
            "搜尋檔案中的來源",
            "搜尋 app.py 的 TODO",
            "查一下工作區 config",
            "搜尋功能",
            "列出專案來源檔案",
            "列出工作區的 source files",
        )
        for text in local_requests:
            with self.subTest(text=text):
                self.assertFalse(
                    infer_contract(text, FULL_TOOLS).require_web_source)

        strong_web_requests = (
            "Search the workspace for the latest official guidance",
            "Search app.py and provide a source link for this API",
            "Search this project online for current documentation",
            "Search app.py using https://docs.example.com/guide",
            "Search GitHub for examples using sources.py",
            "List references in README.md using the official web docs",
        )
        for text in strong_web_requests:
            with self.subTest(text=text):
                self.assertTrue(
                    infer_contract(text, FULL_TOOLS).require_web_source)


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

    def test_search_candidate_does_not_satisfy_source_and_download_needs_file(self):
        contract = CompletionContract(require_web_source=True,
                                      require_download=True)
        events = [ToolEvent(1, "web_search", True),
                  ToolEvent(2, "read_webpage", True,
                            source_id="S1", url="https://example.com/")]
        self.assertEqual(missing_effects(contract, events), ("download",))
        events.append(ToolEvent(3, "download_file", True,
                                artifact="/definitely/missing/data.bin"))
        self.assertEqual(missing_effects(contract, events), ("download",))


class SourceFooterTest(unittest.TestCase):
    def test_footer_uses_only_registered_https_sources_and_deduplicates(self):
        sources = [
            {"source_id": "S1", "title": "Official [Docs]", "url": "https://docs.example/"},
            {"source_id": "S2", "title": "Unsafe", "url": "http://unsafe.example/"},
            {"source_id": "S3", "title": "Duplicate", "url": "https://docs.example/"},
        ]
        output = append_source_footer("結論", sources)
        self.assertIn("來源：", output)
        self.assertIn("https://docs.example/", output)
        self.assertNotIn("unsafe.example", output)
        self.assertEqual(output.count("https://docs.example/"), 1)
        self.assertNotIn("[Docs]", output)

    def test_existing_exact_url_is_not_appended_again(self):
        text = "已引用 https://docs.example/"
        self.assertEqual(append_source_footer(
            text, [{"source_id": "S1", "url": "https://docs.example/"}]), text)

    def test_unregistered_model_citation_is_removed_after_a_real_read(self):
        text = ("可信：[S1](https://docs.example/)；"
                "搜尋候選：[R2](https://candidate.example/guess)；"
                "臆測 https://hallucinated.example/value")
        output = append_source_footer(
            text, [{"source_id": "S1", "title": "Docs",
                    "url": "https://docs.example/"}])
        self.assertIn("[S1](https://docs.example/)", output)
        self.assertNotIn("candidate.example", output)
        self.assertNotIn("hallucinated.example", output)
        self.assertEqual(output.count("未讀來源連結已移除"), 2)

    def test_no_read_sources_means_no_model_https_citation_survives(self):
        output = append_source_footer(
            "我記得是 [官方](https://memory.example/latest)", [])
        self.assertNotIn("https://", output)
        self.assertIn("未讀來源連結已移除", output)

    def test_code_urls_are_preserved_but_do_not_count_as_citations(self):
        text = ('```python\nrequests.get("https://api.example/v1")\n```\n'
                '`https://inline.example/value`\n'
                '[猜的](https://guess.example/)')
        output = append_source_footer(
            text, [{"source_id": "S1", "title": "Docs",
                    "url": "https://docs.example/"}])
        self.assertIn('requests.get("https://api.example/v1")', output)
        self.assertIn('`https://inline.example/value`', output)
        self.assertNotIn("guess.example", output)
        self.assertIn("https://docs.example/", output,
                      "a URL mentioned only as code must not satisfy citation")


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
