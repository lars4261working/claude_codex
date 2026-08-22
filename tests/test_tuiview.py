"""tuiview 純渲染輔助測試：CJK 寬度、換行不切半、build_lines 結構。"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ccb.chat.tuiview import build_lines, char_width, display_width, wrap_text


class WidthTest(unittest.TestCase):
    def test_char_width(self):
        self.assertEqual(char_width("a"), 1)
        self.assertEqual(char_width("中"), 2)
        self.assertEqual(char_width("１"), 2)   # 全形
        self.assertEqual(char_width("😀"), 2)

    def test_display_width_mixed(self):
        self.assertEqual(display_width("ab中文"), 2 + 4)

    def test_zero_width_chars(self):
        for zw in ("​", "‌", "‍", "⁠", "﻿", "️"):
            self.assertEqual(char_width(zw), 0, repr(zw))


class WrapEdgeTest(unittest.TestCase):
    def test_no_leading_empty_line_when_first_glyph_too_wide(self):
        # width=1、首字元是寬字元：不該多出一條開頭空行
        self.assertEqual(wrap_text("中x", 1), ["中", "x"])
        self.assertEqual(wrap_text("中文", 1), ["中", "文"])


class WrapTest(unittest.TestCase):
    def test_ascii_wrap(self):
        self.assertEqual(wrap_text("abcdef", 3), ["abc", "def"])

    def test_cjk_not_split_across_boundary(self):
        # 寬度 3、每個中文佔 2：一行最多放 1 個（放第 2 個會超過）
        lines = wrap_text("中文字", 3)
        for ln in lines:
            self.assertLessEqual(display_width(ln), 3)
        self.assertEqual("".join(lines), "中文字")   # 不遺失、不切半

    def test_preserves_newlines(self):
        self.assertEqual(wrap_text("a\n\nb", 10), ["a", "", "b"])


class BuildLinesTest(unittest.TestCase):
    def _snap(self, **over):
        base = {"mode": "auto", "model": "", "busy": False, "status": "",
                "title": "t", "messages": [], "pending": None,
                "pending_user": None, "notices": []}
        base.update(over)
        return base

    def test_user_and_assistant(self):
        snap = self._snap(messages=[
            {"role": "user", "text": "你好"},
            {"role": "assistant", "backend": "codex", "model": "gpt-5",
             "text": "回覆", "activities": ["執行指令：ls"], "images": ["c/x.png"]},
        ])
        lines = build_lines(snap, 40)
        flat = "\n".join(t for t, _ in lines)
        self.assertIn("你：你好", flat)
        self.assertIn("Codex·gpt-5", flat)
        self.assertIn("⚙ 執行指令：ls", flat)
        self.assertIn("🖼 圖片：c/x.png", flat)
        # 樣式標記正確
        styles = {s for _, s in lines}
        self.assertTrue({"user", "codex", "meta", "img"} <= styles)

    def test_pending_streaming(self):
        snap = self._snap(pending={"backend": "claude", "model": "", "text": "串流中",
                                   "activities": [], "images": [],
                                   "route": "自動路由 → Claude"})
        lines = build_lines(snap, 40)
        flat = "\n".join(t for t, _ in lines)
        self.assertIn("回覆中…", flat)
        self.assertIn("🧭 自動路由 → Claude", flat)
        self.assertIn("串流中", flat)

    def test_qwen_message_has_own_label_and_style(self):
        snap = self._snap(messages=[
            {"role": "assistant", "backend": "qwen", "model": "Qwen3.8-27B",
             "text": "本機回覆"},
        ])
        lines = build_lines(snap, 60)
        self.assertIn("Qwen·Qwen3.8-27B：", [t for t, _ in lines])
        self.assertIn("qwen", {style for _, style in lines})

    def test_pending_user_echo(self):
        snap = self._snap(pending_user="剛送出的")
        flat = "\n".join(t for t, _ in build_lines(snap, 40))
        self.assertIn("你：剛送出的", flat)

    def test_long_header_is_wrapped(self):
        # 很長的模型名放窄寬度：表頭列也要被折行，不得超過寬度
        snap = self._snap(messages=[
            {"role": "assistant", "backend": "codex",
             "model": "gpt-5.6-very-long-model-name-xxxxxx", "text": "hi"}])
        for text, _ in build_lines(snap, 12):
            self.assertLessEqual(display_width(text), 12)


if __name__ == "__main__":
    unittest.main()
