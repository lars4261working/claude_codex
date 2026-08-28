"""conversation.py / markers.py 單元測試：水位線、交接前言、持久化。"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ccb.chat.conversation import Conversation, _HANDOFF_MSG_CHARS
from ccb.markers import CHAT_END_MARKER, extract_chat_user_text


class ConversationTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="ccb-conv-"))
        self.conv = Conversation.new(self.dir)

    def test_first_message_has_no_preamble(self):
        self.assertEqual(self.conv.build_prompt("claude", "第一句"), "第一句")

    def test_interleaved_watermarks(self):
        """claude→codex→claude 交錯，每個後端的 gap 必須不多不少。"""
        c = self.conv
        # 輪1：claude
        p1 = c.build_prompt("claude", "問1")
        self.assertEqual(p1, "問1")
        c.add_user("問1"); c.add_assistant("claude", "opus", "答1", True)
        c.mark_seen("claude")
        # 輪2：codex —— gap 應含 問1+答1
        p2 = c.build_prompt("codex", "問2")
        self.assertIn("問1", p2); self.assertIn("答1", p2); self.assertIn("問2", p2)
        c.add_user("問2"); c.add_assistant("codex", None, "答2", True)
        c.mark_seen("codex")
        # 輪3：claude —— gap 應只含 問2+答2（不得重複帶自己看過的 問1/答1）
        p3 = c.build_prompt("claude", "問3")
        self.assertIn("問2", p3); self.assertIn("答2", p3)
        self.assertNotIn("問1", p3); self.assertNotIn("答1", p3)

    def test_failed_reply_does_not_advance(self):
        c = self.conv
        c.add_user("問1"); c.add_assistant("claude", None, "", False, "炸了")
        # 失敗未 mark_seen → 下一輪 codex 應帶到 問1
        self.assertIn("問1", c.build_prompt("codex", "問2"))
        # claude 也一樣（沒 mark_seen）
        self.assertIn("問1", c.build_prompt("claude", "問2"))

    def test_long_message_truncated_in_gap(self):
        c = self.conv
        c.add_user("Ａ" * (_HANDOFF_MSG_CHARS + 500))
        prompt = c.build_prompt("codex", "新")
        self.assertIn("…（截斷）", prompt)
        self.assertLess(len(prompt), _HANDOFF_MSG_CHARS + 2000)

    def test_qwen_full_history_ignores_seen_watermark(self):
        """Qwen 沒有原生 session；每回合都必須重帶完整對話。"""
        c = self.conv
        c.add_user("上一份文件內容")
        c.add_assistant("qwen", "Qwen3.8-27B", "已讀取", True)
        c.mark_seen("qwen")
        prompt = c.build_prompt(
            "qwen", "請繼續摘要", full_history=True,
            total_char_limit=20_000)
        self.assertIn("上一份文件內容", prompt)
        self.assertIn("已讀取", prompt)
        self.assertTrue(prompt.endswith("請繼續摘要"))

    def test_qwen_history_budget_prefers_newest_messages(self):
        c = self.conv
        c.add_user("最舊內容" + "A" * 1200)
        c.add_assistant("claude", None, "最新回覆", True)
        prompt = c.build_prompt(
            "qwen", "新問題", full_history=True, total_char_limit=1500)
        self.assertIn("最新回覆", prompt)
        self.assertIn("新問題", prompt)
        self.assertNotIn("最舊內容", prompt)
        self.assertLessEqual(len(prompt), 1800)  # 含交接標記的少量開銷

    def test_persistence_roundtrip(self):
        c = self.conv
        c.add_user("中文 & <標籤> \"引號\""); c.add_assistant("codex", "gpt-5", "回", True)
        c.set_session_id("codex", "tid-1"); c.mark_seen("codex"); c.save()
        loaded = Conversation.load(self.dir, c.id)
        self.assertEqual(loaded.to_dict(), c.to_dict())

    def test_completion_metrics_persist_without_entering_prompt_text(self):
        metrics = {"task_completed": False, "missing_effects": ["tests"],
                   "model_rounds": 3, "tool_calls": 2}
        self.conv.add_assistant("qwen", "Qwen3.8-27B", "尚未完成", False,
                                completion=metrics)
        self.conv.save()
        loaded = Conversation.load(self.dir, self.conv.id)
        self.assertEqual(loaded.messages[-1]["completion"], metrics)
        self.assertNotIn("task_completed", loaded.build_prompt("claude", "繼續"))

    def test_semantic_turn_metadata_survives_restart_outside_prompt(self):
        self.conv.add_assistant(
            "qwen", "Qwen3.8-27B", "部分完成", True,
            trace_id="trace-one", turn_id="turn-one", outcome="partial",
            evidence=[{"evidence_id": "e-1", "verified": True}],
            pending_work=["尚需跑測試"],
            durable_progress="- read_file 完成",
            prompt_reference={"system_sha256": "a" * 64})
        self.conv.save()
        loaded = Conversation.load(self.dir, self.conv.id)
        message = loaded.messages[-1]
        self.assertEqual(message["outcome"], "partial")
        self.assertEqual(message["trace_id"], "trace-one")
        self.assertEqual(message["turn_id"], "turn-one")
        self.assertEqual(message["pending_work"], ["尚需跑測試"])
        self.assertEqual(message["evidence"][0]["evidence_id"], "e-1")
        prompt = loaded.build_prompt("claude", "繼續")
        self.assertNotIn("trace-one", prompt)
        self.assertNotIn("system_sha256", prompt)

    def test_qwen_checkpoint_roundtrip_is_outside_prompt_text(self):
        checkpoint = {"version": 1, "question": "private task",
                      "contract": {"require_mutation": True}, "events": []}
        self.conv.set_qwen_checkpoint(checkpoint)
        self.conv.save()
        loaded = Conversation.load(self.dir, self.conv.id)
        self.assertEqual(loaded.qwen_checkpoint, checkpoint)
        self.assertNotIn("private task", loaded.build_prompt("qwen", "一般追問"))
        loaded.set_qwen_checkpoint(None)
        loaded.save()
        self.assertNotIn("qwen_checkpoint",
                         json.loads((self.dir / f"{self.conv.id}.json").read_text()))

    def test_load_corrupt_json_returns_none(self):
        (self.dir / "bad123.json").write_text("{oops", encoding="utf-8")
        self.assertIsNone(Conversation.load(self.dir, "bad123"))
        # list_all 也不能炸
        Conversation.list_all(self.dir)

    def test_title_from_first_line(self):
        self.conv.add_user("\n\n  標題行在這\n第二行")
        self.assertEqual(self.conv.title, "標題行在這")

    def test_empty_text_no_crash(self):
        for text in ("", "   ", "\n\t"):
            c = Conversation.new(self.dir)
            c.add_user(text)   # 不可 IndexError
            self.assertEqual(c.title, "（空白對話）")

    def test_activity_only_interrupted_turn_is_visible_to_next_qwen_turn(self):
        """舊版中止回合 text="" 時，不能再整輪從 history 消失。"""
        c = self.conv
        c.add_user("分析程式碼")
        c.add_assistant(
            "qwen", "Qwen3.8-27B", "", False, "已由使用者停止",
            activities=["read_file src/main.c", "run_bash echo PRIVATE",
                        "本回合共呼叫工具 11 次、模型 7 輪"],
            parts=[{"t": "act", "v": "探索結果：目前確認邊界檢查不完整"}],
            completion={"task_completed": False, "tool_calls": 11,
                        "model_rounds": 7})

        messages = c.build_messages("qwen")
        assistant = next(m["content"] for m in messages
                         if m["role"] == "assistant")
        self.assertIn("被中止", assistant)
        self.assertIn("工具 11 次", assistant)
        self.assertIn("read_file src/main.c", assistant)
        self.assertIn("邊界檢查不完整", assistant)
        self.assertNotIn("PRIVATE", assistant,
                         "shell 指令不可作為 activity-only 歷史重播")

    def test_title_strips_markdown(self):
        self.conv.add_user("# 標題 **粗體**\n內文")
        self.assertEqual(self.conv.title, "標題 **粗體**")

    def test_missing_backend_key_hardened(self):
        c = Conversation.new(self.dir)
        c.backends = {"claude": {"session_id": None, "seen": 0}}  # 缺 codex
        c.build_prompt("codex", "x")     # 不可 KeyError
        c.mark_seen("codex")
        self.assertIn("codex", c.backends)

    def test_load_non_dict_json_is_none(self):
        for name, content in (("l1", "[1,2,3]"), ("l2", '"hi"'), ("l3", "42")):
            (self.dir / f"{name}.json").write_text(content, encoding="utf-8")
            self.assertIsNone(Conversation.load(self.dir, name))
        self.assertEqual(Conversation.list_all(self.dir), [])

    def test_load_reconciles_id_with_filename(self):
        c = Conversation.new(self.dir)
        c.add_user("珍貴內容")
        data = c.to_dict()
        data["id"] = "MISMATCH999"
        (self.dir / "REALNAME1234.json").write_text(json.dumps(data), encoding="utf-8")
        loaded = Conversation.load(self.dir, "REALNAME1234")
        self.assertEqual(loaded.id, "REALNAME1234")   # 以檔名為準，不分裂

    def test_new_avoids_id_collision(self):
        ids = set()
        for _ in range(50):
            c = Conversation.new(self.dir)
            c.save()
            self.assertNotIn(c.id, ids)
            ids.add(c.id)


class MarkersTest(unittest.TestCase):
    def test_roundtrip(self):
        d = Path(tempfile.mkdtemp())
        c = Conversation.new(d)
        c.add_user("舊"); c.add_assistant("claude", None, "舊回", True)
        prompt = c.build_prompt("codex", "真正的問題")
        self.assertEqual(extract_chat_user_text(prompt), "真正的問題")

    def test_plain_text_untouched(self):
        self.assertEqual(extract_chat_user_text("普通訊息"), "普通訊息")

    def test_marker_inside_user_text(self):
        """使用者訊息本身含結束標記：拆解結果仍應包含使用者原文的其餘部分。"""
        d = Path(tempfile.mkdtemp())
        c = Conversation.new(d)
        c.add_user("舊"); c.add_assistant("claude", None, "舊回", True)
        tricky = f"我在討論這個標記：{CHAT_END_MARKER} 之後的文字"
        prompt = c.build_prompt("codex", tricky)
        # split 於第一個標記（前言的），使用者原文完整保留
        self.assertEqual(extract_chat_user_text(prompt), tricky)


class UnbackedClaimInHistoryTest(unittest.TestCase):
    """歷史裡的謊會變成範本——重播時要把它中和掉（R-H26b）。

    實測：ccb 的真實提示詞＋11 個工具，歷史裡累積**三句**一模一樣的
    「改好了」之後，模型就不再呼叫工具，直接把那句話抄一遍。
    R-H26 的事實查核擋得住當下那一次，擋不住「上一輪的謊被當成範本」。
    """

    def _conv(self):
        import tempfile
        return Conversation.new(Path(tempfile.mkdtemp()))

    def test_a_claim_without_tool_activity_is_replaced(self):
        conv = self._conv()
        conv.add_user("讓他的手比出大拇指")
        conv.add_assistant("qwen", "Q", "改好了——右手現在是大拇指手勢", True)
        texts = [m["content"] for m in conv.build_messages("qwen")]
        self.assertFalse(any("改好了" in t for t in texts), texts)
        self.assertTrue(any("一次工具都沒有呼叫" in t for t in texts), texts)

    def test_a_claim_backed_by_real_work_is_kept(self):
        """判斷依據是存在對話裡的事實，不是語氣。"""
        conv = self._conv()
        conv.add_user("改圖")
        conv.add_assistant("qwen", "Q", "改好了", True,
                           activities=["generate_image 大拇指",
                                       "本回合共呼叫工具 1 次、模型 2 輪"])
        texts = [m["content"] for m in conv.build_messages("qwen")]
        self.assertTrue(any("改好了" in t for t in texts))

    def test_ordinary_replies_are_untouched(self):
        conv = self._conv()
        conv.add_user("這張圖裡有什麼")
        conv.add_assistant("qwen", "Q", "是一隻橘貓坐在窗台上", True)
        texts = [m["content"] for m in conv.build_messages("qwen")]
        self.assertTrue(any("橘貓" in t for t in texts))

    def test_user_messages_are_never_touched(self):
        conv = self._conv()
        conv.add_user("我已經改好了，你看一下")
        texts = [m["content"] for m in conv.build_messages("qwen")]
        self.assertTrue(any("我已經改好了" in t for t in texts))


if __name__ == "__main__":
    unittest.main()
