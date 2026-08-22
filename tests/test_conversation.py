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


if __name__ == "__main__":
    unittest.main()
