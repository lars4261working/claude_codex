"""compact.py（/compact、/recap 的摘要與壓縮核心）測試。

一律用 tests/fake_backend.py 的假後端（monkeypatch ccb.chat.backends.BACKEND_CLASSES），
絕不啟動真的 claude/codex/qwen 行程；一律 tempfile，絕不碰使用者真實檔案。

同時涵蓋 role="summary" 這個新角色在其他三層（conversation.build_messages /
build_prompt、tuiview.build_lines）的渲染——這是「壓縮」這個功能能不能被使用者
看懂、能不能被模型正確接續的關鍵，值得跨檔案一起測。
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import ccb.chat.backends as backends_mod
from ccb.chat import compact as compact_mod
from ccb.chat import tuiview
from ccb.chat.conversation import Conversation
from ccb.config import Project
from ccb.markers import CCB_INTERNAL_MARKER
from tests.fake_backend import make_fake


def make_project() -> Project:
    tmp = Path(tempfile.mkdtemp(prefix="ccb-compact-proj-"))
    (tmp / ".ai-shared").mkdir()
    return Project(tmp)


def make_conv(n_pairs: int) -> Conversation:
    """建一個有 n_pairs 組（使用者問＋Claude答）訊息的對話。"""
    d = Path(tempfile.mkdtemp(prefix="ccb-compact-conv-"))
    conv = Conversation.new(d)
    for i in range(n_pairs):
        conv.add_user(f"問{i}")
        conv.add_assistant("claude", None, f"答{i}", True)
    return conv


# ------------------------------------------------------------------ 1. build_transcript

class BuildTranscriptTest(unittest.TestCase):
    def test_labels_user_assistant_summary(self):
        messages = [
            {"role": "user", "text": "使用者說的話"},
            {"role": "assistant", "backend": "claude", "text": "Claude回覆"},
            {"role": "summary", "text": "摘要內容", "covers": 3},
        ]
        transcript = compact_mod.build_transcript(messages)
        self.assertIn("【使用者】使用者說的話", transcript)
        self.assertIn("【Claude】Claude回覆", transcript)
        self.assertIn("【更早的摘要】摘要內容", transcript)

    def test_drops_oldest_when_over_limit_and_notes_count(self):
        """超過字元上限時要從最舊的開始丟，並在最前面註明丟了幾則——
        否則使用者看不出摘要漏掉了什麼。"""
        messages = [{"role": "user", "text": f"訊息{i}" * 30} for i in range(6)]
        transcript = compact_mod.build_transcript(messages, limit=300)
        self.assertIn("因篇幅未納入", transcript)
        self.assertIn("訊息5", transcript)      # 最新的一定留著
        self.assertNotIn("訊息0", transcript)    # 最舊的被丟了

    def test_empty_messages_are_skipped(self):
        messages = [{"role": "user", "text": ""},
                   {"role": "user", "text": "   "},
                   {"role": "user", "text": "有內容"}]
        transcript = compact_mod.build_transcript(messages)
        self.assertEqual(transcript, "【使用者】有內容")


# ------------------------------------------------------------------ 2. build_prompt

class BuildPromptTest(unittest.TestCase):
    def test_starts_with_ccb_internal_marker(self):
        """`ccb sync` 靠這個標記整筆略過摘要 prompt，否則 HANDOFF.md 會被洗版。"""
        messages = [{"role": "user", "text": "任意內容"}]
        prompt = compact_mod.build_prompt(messages)
        self.assertTrue(prompt.startswith(CCB_INTERNAL_MARKER))

    def test_instruction_appears_in_prompt(self):
        messages = [{"role": "user", "text": "任意內容"}]
        prompt = compact_mod.build_prompt(messages, instruction="著重在 API 變更")
        self.assertIn("著重在 API 變更", prompt)

    def test_no_instruction_still_valid_prompt(self):
        messages = [{"role": "user", "text": "任意內容"}]
        prompt = compact_mod.build_prompt(messages, instruction="")
        self.assertTrue(prompt.startswith(CCB_INTERNAL_MARKER))
        self.assertIn("任意內容", prompt)


# ------------------------------------------------------------------ 3. compact()

class CompactTest(unittest.TestCase):
    def test_below_keep_recent_threshold_is_noop(self):
        conv = make_conv(2)   # 4 則訊息，keep_recent 預設 6 > 4
        before = list(conv.messages)
        covered, backup = compact_mod.compact(conv, "摘要文字")
        self.assertEqual((covered, backup), (0, None))
        self.assertEqual(conv.messages, before)

    def test_normal_compaction_shape(self):
        conv = make_conv(5)   # 10 則訊息
        keep = 6
        covered, backup = compact_mod.compact(conv, "摘要文字", keep_recent=keep)
        self.assertEqual(covered, 10 - keep)
        self.assertEqual(len(conv.messages), keep + 1)
        self.assertEqual(conv.messages[0]["role"], "summary")
        self.assertEqual(conv.messages[0]["covers"], covered)
        self.assertEqual(conv.messages[0]["text"], "摘要文字")

    def test_backup_is_written_under_chat_archive_with_full_pre_compact_content(self):
        """「救得回來」的保證：備份必須是壓縮前的完整對話，且真的落在 chat/archive/。"""
        conv = make_conv(5)
        original = list(conv.messages)   # 壓縮前的淺拷貝：compact() 是整批換掉 messages，
                                         # 不會原地修改這些 dict，所以這份拷貝仍代表壓縮前內容
        covered, backup = compact_mod.compact(conv, "摘要文字", keep_recent=6)
        self.assertIsNotNone(backup)
        self.assertTrue(backup.is_file())
        self.assertEqual(backup.parent, conv.chat_dir / "archive")
        data = json.loads(backup.read_text(encoding="utf-8"))
        self.assertEqual(data["messages"], original)

    def test_watermark_clamped_to_new_message_count(self):
        """壓縮前 seen 超前的後端，壓縮後不能超過新的訊息數，否則下次交接
        會用負的 gap；seen=0（從沒交接過）要維持 0。"""
        conv = make_conv(5)   # 10 則
        conv.backends["claude"]["seen"] = 20   # 刻意設成超前
        conv.backends["codex"]["seen"] = 0
        compact_mod.compact(conv, "摘要文字", keep_recent=6)
        new_len = len(conv.messages)   # keep_recent + 1 = 7
        self.assertLessEqual(conv.backends["claude"]["seen"], new_len)
        self.assertEqual(conv.backends["codex"]["seen"], 0)

    def test_compact_saves_conversation_to_disk(self):
        conv = make_conv(5)
        compact_mod.compact(conv, "摘要文字", keep_recent=6)
        saved = json.loads((conv.chat_dir / f"{conv.id}.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["messages"][0]["role"], "summary")


# ------------------------------------------------------------------ 4. summarize()

class SummarizeTest(unittest.TestCase):
    """絕不呼叫真的 claude/codex/qwen：BACKEND_CLASSES 整個換成假後端。"""

    def setUp(self):
        self._orig_backend_classes = backends_mod.BACKEND_CLASSES

    def tearDown(self):
        backends_mod.BACKEND_CLASSES = self._orig_backend_classes

    def test_success_path_returns_summary_and_empty_error(self):
        backends_mod.BACKEND_CLASSES = {"claude": make_fake(reply="這是摘要文字")}
        project = make_project()
        text, error = compact_mod.summarize(
            project, [{"role": "user", "text": "問題"}], backend="claude")
        self.assertEqual(error, "")
        self.assertEqual(text, "這是摘要文字")

    def test_failure_path_returns_empty_text_and_error_message(self):
        backends_mod.BACKEND_CLASSES = {
            "claude": make_fake(reply="", ok=False, error="爆炸了")}
        project = make_project()
        text, error = compact_mod.summarize(
            project, [{"role": "user", "text": "問題"}], backend="claude")
        self.assertEqual(text, "")
        self.assertEqual(error, "爆炸了")

    def test_empty_conversation_returns_error(self):
        backends_mod.BACKEND_CLASSES = {"claude": make_fake()}
        project = make_project()
        text, error = compact_mod.summarize(project, [], backend="claude")
        self.assertEqual(text, "")
        self.assertIn("還沒有內容", error)

    def test_only_blank_messages_treated_as_empty_conversation(self):
        backends_mod.BACKEND_CLASSES = {"claude": make_fake()}
        project = make_project()
        text, error = compact_mod.summarize(
            project, [{"role": "user", "text": "   "}], backend="claude")
        self.assertEqual(text, "")
        self.assertIn("還沒有內容", error)

    def test_unknown_backend_returns_error_without_touching_real_backends(self):
        backends_mod.BACKEND_CLASSES = {"claude": make_fake()}
        project = make_project()
        text, error = compact_mod.summarize(
            project, [{"role": "user", "text": "問題"}], backend="不存在的後端")
        self.assertEqual(text, "")
        self.assertIn("未知的摘要後端", error)


# ------------------------------------------------------------------ 5. context_stats()

class ContextStatsTest(unittest.TestCase):
    def test_char_counts_and_role_breakdown(self):
        conv = make_conv(0)
        conv.messages = [
            {"role": "user", "text": "使用者" * 2},        # 3字*2 = 6 字元
            {"role": "assistant", "backend": "claude", "text": "AI回覆" * 3},  # 4字*3 = 12 字元
            {"role": "summary", "text": "摘要" * 4, "covers": 2},  # 2字*4 = 8 字元
        ]
        stats = compact_mod.context_stats(conv)
        self.assertEqual(stats["messages"], 3)
        self.assertEqual(stats["user_chars"], 6)
        self.assertEqual(stats["assistant_chars"], 12)
        self.assertEqual(stats["summary_chars"], 8)
        self.assertEqual(stats["chars"], 6 + 12 + 8)
        self.assertEqual(stats["approx_tokens"], int((6 + 12 + 8) / 1.6))


# ------------------------------------------------------------------ 6. summary role 的跨層渲染

class SummaryRoleCrossLayerTest(unittest.TestCase):
    """role="summary" 是這次新增的角色，必須在三層都正確渲染，
    否則使用者或模型會看不出「這裡壓縮過」。"""

    def _conv_with_summary(self):
        d = Path(tempfile.mkdtemp(prefix="ccb-compact-summary-"))
        conv = Conversation.new(d)
        conv.messages.append({"role": "summary", "text": "摘要內容",
                              "covers": 5, "ts": 0})
        return conv

    def test_build_messages_places_summary_at_user_role_with_prefix(self):
        conv = self._conv_with_summary()
        msgs = conv.build_messages("claude")
        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0]["role"], "user")
        self.assertIn("先前 5 則對話的摘要", msgs[0]["content"])
        self.assertIn("摘要內容", msgs[0]["content"])

    def test_build_prompt_labels_summary_with_handoff_tag(self):
        conv = self._conv_with_summary()
        prompt = conv.build_prompt("claude", "新問題")
        self.assertIn("【先前 5 則對話的摘要】", prompt)
        self.assertIn("摘要內容", prompt)
        self.assertTrue(prompt.endswith("新問題"))

    def test_tuiview_build_lines_renders_meta_style_heading(self):
        conv = self._conv_with_summary()
        lines = tuiview.build_lines({"messages": conv.messages}, width=80)
        heading = next((text for text, style in lines if text.startswith("✻")), None)
        self.assertIsNotNone(heading, "沒有找到 ✻ 開頭的摘要標題行")
        self.assertIn("先前 5 則對話已壓縮成摘要", heading)
        found_style = next(style for text, style in lines if text.startswith("✻"))
        self.assertEqual(found_style, "meta")



class BackupFailureTest(unittest.TestCase):
    """備份寫不出去時，壓縮必須完全不動對話。

    壓縮會蓋掉原始訊息，沒有備份就等於永久刪除。這條測試把
    「寧可什麼都不做」的行為鎖住——曾經的實作是備份失敗照樣壓縮。
    """

    def test_backup_failure_aborts_without_touching_conversation(self):
        chat_dir = Path(tempfile.mkdtemp(prefix="ccb-backupfail-"))
        conv = Conversation.new(chat_dir)
        for i in range(10):
            conv.add_user(f"問{i}")
            conv.add_assistant("claude", None, f"答{i}", True)
        before = [dict(m) for m in conv.messages]
        before_seen = {k: dict(v) for k, v in conv.backends.items()}

        original = compact_mod.archive
        compact_mod.archive = lambda c: None      # 模擬磁碟滿 / 沒權限
        try:
            with self.assertRaises(compact_mod.BackupFailed):
                compact_mod.compact(conv, "摘要", keep_recent=6)
        finally:
            compact_mod.archive = original

        self.assertEqual(conv.messages, before, "壓縮中止後訊息不該被更動")
        self.assertEqual(conv.backends, before_seen, "水位線也不該被更動")


class TokenEstimateTest(unittest.TestCase):
    """ccb 載不進 tokenizer（mlx_lm 在另一個 venv），所以用真實用量反推比例。"""

    def test_calibration_moves_toward_observed_ratio(self):
        from ccb.chat.tokens import DEFAULT_CHARS_PER_TOKEN, calibrate
        ratio = DEFAULT_CHARS_PER_TOKEN
        for _ in range(20):
            ratio = calibrate(ratio, 40000, 10000)      # 觀察值 4.0
        self.assertGreater(ratio, 3.0, "多次觀察後要收斂到觀察值附近")

    def test_calibration_ignores_garbage(self):
        from ccb.chat.tokens import calibrate
        for chars, tokens in ((0, 100), (100, 0), (100, -5), (1, 1000)):
            self.assertEqual(calibrate(2.0, chars, tokens), 2.0, (chars, tokens))

    def test_out_of_range_ratio_falls_back_to_default(self):
        from ccb.chat.tokens import DEFAULT_CHARS_PER_TOKEN, estimate_tokens
        self.assertEqual(estimate_tokens(1000, 0),
                         estimate_tokens(1000, DEFAULT_CHARS_PER_TOKEN))
        self.assertEqual(estimate_tokens(1000, "亂寫"),
                         estimate_tokens(1000, DEFAULT_CHARS_PER_TOKEN))


class AutoCompactTest(unittest.TestCase):
    """手動 /compact 的前提是使用者先注意到，但通常撞牆了才發現。"""

    def _project_with_long_conversation(self, turns=30):
        root = Path(tempfile.mkdtemp(prefix="ccb-auto-"))
        (root / ".ai-shared").mkdir()
        project = Project(root)
        project.update_config({"context_window_tokens": 20000,
                               "auto_compact_at": 0.75,
                               "compact_backend": "claude"})
        conv = Conversation.new(root / ".ai-shared" / "chat")
        for i in range(turns):
            conv.add_user(f"問題{i}" + "字" * 500)
            conv.add_assistant("qwen", "Q", f"回答{i}" + "字" * 500, True)
        conv.save()
        return project, conv

    def _fake_summarizer(self):
        original = backends_mod.BACKEND_CLASSES
        backends_mod.BACKEND_CLASSES = dict(
            original, claude=make_fake(reply="‧ 摘要重點"))
        return original

    def test_state_reports_percentage_and_due(self):
        project, conv = self._project_with_long_conversation()
        state = compact_mod.auto_compact_state(project, conv)
        self.assertGreater(state["percent"], 75)
        self.assertTrue(state["due"])

    def test_short_conversation_is_not_due(self):
        root = Path(tempfile.mkdtemp(prefix="ccb-auto2-"))
        (root / ".ai-shared").mkdir()
        project = Project(root)
        conv = Conversation.new(root / ".ai-shared" / "chat")
        conv.add_user("短")
        self.assertFalse(compact_mod.auto_compact_state(project, conv)["due"])

    def test_auto_compact_shrinks_and_reports(self):
        project, conv = self._project_with_long_conversation()
        before = len(conv.messages)
        original = self._fake_summarizer()
        notes = []
        try:
            changed = compact_mod.maybe_auto_compact(project, conv, notes.append)
        finally:
            backends_mod.BACKEND_CLASSES = original
        self.assertTrue(changed)
        self.assertLess(len(conv.messages), before)
        self.assertEqual(conv.messages[0]["role"], "summary")
        joined = " ".join(notes)
        self.assertIn("自動壓縮中", joined, "有感的延遲一定要講出來")
        self.assertIn("已自動壓縮", joined)

    def test_disabled_setting_stops_it(self):
        project, conv = self._project_with_long_conversation()
        project.update_config({"auto_compact": False})
        before = len(conv.messages)
        notes = []
        self.assertFalse(compact_mod.maybe_auto_compact(project, conv, notes.append))
        self.assertEqual(len(conv.messages), before)
        self.assertEqual(notes, [])

    def test_summariser_failure_leaves_conversation_intact(self):
        project, conv = self._project_with_long_conversation()
        before = [dict(m) for m in conv.messages]
        original = backends_mod.BACKEND_CLASSES
        backends_mod.BACKEND_CLASSES = dict(
            original, claude=make_fake(reply="", ok=False, error="摘要器掛了"))
        notes = []
        try:
            self.assertFalse(compact_mod.maybe_auto_compact(project, conv, notes.append))
        finally:
            backends_mod.BACKEND_CLASSES = original
        self.assertEqual(conv.messages, before, "壓縮失敗不可以動到對話")
        self.assertTrue(any("失敗" in n for n in notes))


# ============================================ 任務感知的摘要（agent-context-budget）

class TaskAwareSummaryTest(unittest.TestCase):
    """摘要會**取代**原始訊息，所以下一步要用的東西不能被摘掉。"""

    CHECKPOINT = {
        "question": "把生圖的取消路徑修好",
        "todos": [
            {"status": "completed", "content": "找出 runner 的 process group"},
            {"status": "in_progress", "content": "讓 /cancel 清掉整個 group"},
            {"status": "pending", "content": "補一個取消後仍能排下一件的測試"},
        ],
    }

    def test_unfinished_items_and_goal_reach_the_prompt(self):
        prompt = compact_mod.build_prompt(
            [{"role": "user", "text": "嗨"}], "", self.CHECKPOINT)

        self.assertIn("把生圖的取消路徑修好", prompt)
        self.assertIn("讓 /cancel 清掉整個 group", prompt)
        self.assertIn("補一個取消後仍能排下一件的測試", prompt)

    def test_completed_items_are_not_carried(self):
        """已完成的事不必再保留，帶進去只會稀釋指示。"""
        prompt = compact_mod.build_prompt(
            [{"role": "user", "text": "嗨"}], "", self.CHECKPOINT)
        self.assertNotIn("找出 runner 的 process group", prompt)

    def test_without_todo_state_the_prompt_is_unchanged(self):
        """spec：沒有待辦狀態時，prompt 必須跟今天一字不差。"""
        messages = [{"role": "user", "text": "嗨"}]
        baseline = compact_mod.build_prompt(messages)

        for empty in (None, {}, {"todos": []},
                      {"todos": [{"status": "completed", "content": "做完了"}]}):
            with self.subTest(empty=empty):
                self.assertEqual(
                    compact_mod.build_prompt(messages, "", empty), baseline)

    def test_malformed_checkpoint_is_ignored_not_fatal(self):
        messages = [{"role": "user", "text": "嗨"}]
        baseline = compact_mod.build_prompt(messages)

        for junk in ("字串", 42, {"todos": "不是清單"},
                     {"todos": [None, 7, {"status": "pending"}]}):
            with self.subTest(junk=junk):
                self.assertEqual(
                    compact_mod.build_prompt(messages, "", junk), baseline)

    def test_task_block_is_bounded(self):
        """待辦清單不可以把摘要指示本身擠掉。"""
        huge = {"question": "目標" * 5_000,
                "todos": [{"status": "pending", "content": "項目" * 5_000}
                          for _ in range(50)]}
        block = compact_mod.task_context(huge)

        self.assertLess(len(block), 12_000)
        self.assertLessEqual(block.count("[ ]"), 12)

    def test_instruction_and_task_coexist(self):
        prompt = compact_mod.build_prompt(
            [{"role": "user", "text": "嗨"}], "只留結論", self.CHECKPOINT)

        self.assertIn("只留結論", prompt)
        self.assertIn("讓 /cancel 清掉整個 group", prompt)


if __name__ == "__main__":
    unittest.main()
