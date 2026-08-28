"""tuiview 純渲染輔助測試：CJK 寬度、換行不切半、build_lines 結構。"""

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ccb.chat import tuiview as tuiview_mod
from ccb.chat.tuiview import (IMAGE_HIT_PREFIX, activity_key, build_lines,
                             build_lines_with_hits, char_width, col_slice,
                             display_width, thinking_key, wrap_text,
                             WINDOW_HIT_PREFIX)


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

    def test_pending_preview_is_clickable_but_not_a_final_attachment(self):
        rel = "c/.previews/img-012345abcdef.png"
        pending = {"backend": "qwen", "model": "Q", "text": "",
                   "activities": [], "images": [], "parts": [],
                   "route": None,
                   "preview": {"image": rel, "seq": 4,
                               "step": 4, "total": 8}}
        snap = self._snap(pending=pending, mouse=True)
        lines, hits = build_lines_with_hits(snap, 100)
        match = [(text, hit) for (text, _style), hit in zip(lines, hits)
                 if "逐步預覽 4/8" in text]
        self.assertEqual(len(match), 1)
        self.assertEqual(match[0][1], IMAGE_HIT_PREFIX + rel)

    def test_direct_image_job_preview_is_visible_and_clickable(self):
        rel = "c/.previews/img-fedcba987654.png"
        snap = self._snap(
            mouse=True,
            image_preview={"image": rel, "seq": 2, "step": 2, "total": 20})
        lines, hits = build_lines_with_hits(snap, 100)
        match = [(text, hit) for (text, _style), hit in zip(lines, hits)
                 if "逐步預覽 2/20" in text]
        self.assertEqual(match, [(f"  🖼 逐步預覽 2/20：{rel}（點一下開啟）",
                                  IMAGE_HIT_PREFIX + rel)])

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


class InterleavedRenderTest(unittest.TestCase):
    """思考、工具、說明要照時間序交錯畫。

    原本是「活動全部在上、文字全部在下」，使用者完全對不起來哪段思考
    對應哪句話（實際回報：「我怎麼知道哪些思考對應哪些話」）。
    """

    MSG = {
        "role": "assistant", "backend": "qwen", "model": "Q", "ok": True,
        "text": "先看結構。\n找到了。",
        "activities": ["💭 先列目錄", "list_dir .", "💭 該讀 bin/ccb", "read_file bin/ccb"],
        "parts": [
            {"t": "act", "v": "💭 先列目錄"},
            {"t": "text", "v": "先看結構。"},
            {"t": "act", "v": "list_dir ."},
            {"t": "act", "v": "💭 該讀 bin/ccb"},
            {"t": "act", "v": "read_file bin/ccb"},
            {"t": "text", "v": "找到了。"},
        ],
    }

    def _lines(self, msg, expand=True):
        snap = {"messages": [msg], "expand_thinking": expand}
        return [(t.strip(), st) for t, st in build_lines(snap, 60) if t.strip()]

    def test_parts_are_rendered_in_order(self):
        texts = [t for t, _ in self._lines(self.MSG)]
        self.assertEqual(
            texts,
            ["Qwen·Q：", "◇ 舊記錄／未驗證 outcome",
             "💭 先列目錄", "先看結構。", "⚙ list_dir .",
             "💭 該讀 bin/ccb", "⚙ read_file bin/ccb", "找到了。"])

    def test_thinking_has_its_own_style_and_no_gear(self):
        """思考本身已經有 💭，再加 ⚙ 會變成「⚙ 💭 …」；而且兩者該分得開。"""
        pairs = dict(self._lines(self.MSG))
        self.assertEqual(pairs["💭 先列目錄"], "hint")
        self.assertEqual(pairs["⚙ list_dir ."], "meta")
        self.assertFalse(any(t.startswith("⚙ 💭") for t, _ in self._lines(self.MSG)))

    def test_old_messages_without_parts_still_render(self):
        old = {k: v for k, v in self.MSG.items() if k != "parts"}
        texts = [t for t, _ in self._lines(old)]
        self.assertIn("⚙ list_dir .", texts)
        self.assertIn("先看結構。", texts)
        # 舊格式就是活動在前、文字在後，不強求順序，但不能漏東西
        self.assertEqual(len([t for t in texts if t.startswith(("⚙", "💭"))]), 4)

    def test_thinking_is_collapsed_by_default(self):
        """Qwen 開了思考會吐幾十上百行，全部攤開會把前面的對話推出畫面。"""
        texts = [t for t, _ in self._lines(self.MSG, expand=False)]
        self.assertIn("💭 思考 1 段（/think 展開，/mouse 後可點）", texts)
        self.assertNotIn("💭 先列目錄", texts)
        # 工具與說明不受影響，照常交錯
        self.assertIn("⚙ list_dir .", texts)
        self.assertIn("先看結構。", texts)

    def test_consecutive_thoughts_collapse_into_one_line(self):
        msg = dict(self.MSG, parts=[{"t": "act", "v": f"💭 想法{i}"} for i in range(5)]
                   + [{"t": "text", "v": "結論"}])
        texts = [t for t, _ in self._lines(msg, expand=False)]
        self.assertIn("💭 思考 5 段（/think 展開，/mouse 後可點）", texts)
        self.assertEqual(len([t for t in texts if t.startswith("💭")]), 1)

    def test_live_message_shows_the_latest_thought(self):
        """進行中要看得出它還在想，不然跟卡住沒兩樣。"""
        msg = dict(self.MSG, parts=[{"t": "act", "v": f"💭 想法{i}"} for i in range(5)])
        lines = [t.strip() for t, _ in
                 build_lines({"messages": [], "pending": msg,
                              "expand_thinking": False}, 60) if t.strip()]
        self.assertTrue(any("💭 思考 5 段" in t for t in lines))
        self.assertTrue(any("… 想法4" in t for t in lines), lines)

    def test_pending_message_also_interleaves(self):
        pending = dict(self.MSG)
        lines = [(t.strip(), st) for t, st in
                 build_lines({"messages": [], "pending": pending,
                              "expand_thinking": True}, 60) if t.strip()]
        texts = [t for t, _ in lines]
        self.assertIn("Qwen·Q（回覆中…）：", texts)
        self.assertLess(texts.index("💭 先列目錄"), texts.index("⚙ list_dir ."))
        self.assertLess(texts.index("先看結構。"), texts.index("⚙ list_dir ."))


class ThinkingClickTest(unittest.TestCase):
    """收合起來的思考要能用滑鼠點開，不必用 /think 把整場對話全攤開。

    curses 沒有元件樹，點擊只有 (x, y)，所以攤平的同時要記下每一行屬於誰。
    """

    def _msg(self, ts=1000.5, n=3):
        return {"role": "assistant", "backend": "qwen", "model": "Q", "ts": ts,
                "text": "結論", "ok": True,
                "parts": [{"t": "act", "v": f"💭 想法{i}"} for i in range(n)]
                         + [{"t": "text", "v": "結論"}]}

    def _snap(self, **over):
        snap = {"messages": [self._msg()], "expand_thinking": False}
        snap.update(over)
        return snap

    def _find(self, snap, needle):
        lines, hits = build_lines_with_hits(snap, 60)
        for (text, _), hit in zip(lines, hits):
            if needle in text:
                return text.strip(), hit
        return None, None

    def test_hits_line_up_with_lines(self):
        lines, hits = build_lines_with_hits(self._snap(), 60)
        self.assertEqual(len(lines), len(hits))

    def test_summary_line_carries_the_block_key(self):
        text, hit = self._find(self._snap(), "思考 3 段")
        self.assertEqual(hit, thinking_key(self._msg(), 0))
        self.assertIn("/think 展開", text, "滑鼠沒開時不能叫人去點")

    def test_label_says_click_once_mouse_is_on(self):
        text, hit = self._find(self._snap(mouse=True), "思考 3 段")
        self.assertEqual(text, "💭 思考 3 段（點一下展開）")
        self.assertIsNotNone(hit)

    def test_clicked_block_expands_and_keeps_a_header_to_click_back(self):
        key = thinking_key(self._msg(), 0)
        snap = self._snap(mouse=True, expanded_thinking={key})
        texts = [t.strip() for t, _ in build_lines(snap, 60)]
        self.assertIn("💭 思考 3 段（點一下收合）", texts,
                      "展開後沒有標頭就沒東西可以點回去")
        self.assertIn("💭 想法0", texts)
        self.assertIn("💭 想法2", texts)

    def test_other_blocks_stay_collapsed(self):
        """點開一段不該把整場對話的思考都攤開——那是 /think 的事。"""
        other = dict(self._msg(ts=2000.5), parts=[{"t": "act", "v": "💭 另一段"}])
        snap = {"messages": [self._msg(), other], "expand_thinking": False,
                "mouse": True, "expanded_thinking": {thinking_key(self._msg(), 0)}}
        texts = [t.strip() for t, _ in build_lines(snap, 60)]
        self.assertIn("💭 想法0", texts)
        self.assertNotIn("💭 另一段", texts)

    def test_think_toggle_still_wins_and_draws_no_header(self):
        """/think 全開時維持舊行為：全部攤開、不畫摘要行。"""
        texts = [t.strip() for t, _ in
                 build_lines(self._snap(expand_thinking=True, mouse=True), 60)]
        self.assertIn("💭 想法0", texts)
        self.assertFalse([t for t in texts if "思考 3 段" in t])

    def test_key_follows_the_message_not_its_position(self):
        """/compact、/rewind 會讓索引整批位移，用索引當鍵會對到別段。"""
        msg = self._msg(ts=1234.5)
        self.assertEqual(thinking_key(msg, 0), thinking_key(dict(msg), 0))
        self.assertNotEqual(thinking_key(msg, 0), thinking_key(self._msg(ts=9.5), 0))
        self.assertNotEqual(thinking_key(msg, 0), thinking_key(msg, 1))

    def test_live_message_gets_a_placeholder_key(self):
        """進行中的回覆還沒有 ts；鍵先用 p 佔位，寫進對話後再接過去。"""
        pending = {"backend": "qwen", "model": "", "text": "",
                   "parts": [{"t": "act", "v": "💭 想法0"}], "activities": [],
                   "images": []}
        _, hit = self._find({"messages": [], "pending": pending,
                             "expand_thinking": False, "mouse": True}, "思考 1 段")
        self.assertEqual(hit, "p#0")


class ColSliceTest(unittest.TestCase):
    """框選是用螢幕欄位講話的，字串是用字元存的——CJK 一個字佔兩欄。"""

    def test_ascii_is_one_to_one(self):
        self.assertEqual(col_slice("abcdef", 1, 4), ("bcd", 1))

    def test_wide_chars_count_as_two_columns(self):
        self.assertEqual(col_slice("第一行文字", 0, 6), ("第一行", 0))
        self.assertEqual(col_slice("第一行文字", 4, 10), ("行文字", 4))

    def test_a_wide_char_straddling_the_edge_is_kept_whole(self):
        """切一半會變成亂碼；整個算進來，並回報它真正的起始欄。"""
        self.assertEqual(col_slice("第一行", 1, 4), ("第一", 0))

    def test_mixed_width(self):
        self.assertEqual(col_slice("ab中cd", 2, 4), ("中", 2))

    def test_out_of_range_gives_empty(self):
        self.assertEqual(col_slice("abc", 10, 20)[0], "")
        self.assertEqual(col_slice("", 0, 5)[0], "")


class ImageLineTest(unittest.TestCase):
    """終端機嵌不了圖，那一行是使用者唯一的入口——一定要講清楚怎麼打開。

    實際回報：「他圖片放在哪裡 我要怎麼看」。
    """

    def _snap(self, mouse):
        return {"messages": [{"role": "assistant", "backend": "qwen", "ts": 5.0,
                              "text": "畫好了", "images": ["abc/cat.png"]}],
                "expand_thinking": False, "mouse": mouse}

    def _line(self, mouse):
        lines, hits = build_lines_with_hits(self._snap(mouse), 80)
        for (text, _), hit in zip(lines, hits):
            if "🖼" in text:
                return text.strip(), hit
        return None, None

    def test_image_line_is_clickable(self):
        text, hit = self._line(True)
        self.assertEqual(hit, IMAGE_HIT_PREFIX + "abc/cat.png")
        self.assertIn("點一下開啟", text)

    def test_without_mouse_it_points_at_ctrl_o(self):
        """提示永遠要是當下真的做得到的那一個。"""
        text, _ = self._line(False)
        self.assertIn("Ctrl+O", text)
        self.assertNotIn("點一下", text)

    def test_parts_format_is_clickable_too(self):
        snap = {"messages": [{"role": "assistant", "backend": "qwen", "ts": 5.0,
                              "parts": [{"t": "img", "v": "abc/cat.png"}]}],
                "expand_thinking": False, "mouse": True}
        lines, hits = build_lines_with_hits(snap, 80)
        found = [h for (t, _), h in zip(lines, hits) if "🖼" in t]
        self.assertEqual(found, [IMAGE_HIT_PREFIX + "abc/cat.png"])


class LongActivityTest(unittest.TestCase):
    """`run_bash` 的整段 heredoc 要看得到全文，但不能一攤開就把對話推出畫面。

    實際要求：「要讓我能點開看內容」。截斷是顯示層的事——工具層送全文，
    渲染層收合成一行、點一下展開。
    """

    LONG = "run_bash " + "python3 -c \"很長的指令\" " * 8

    def _msg(self, *acts):
        return {"role": "assistant", "backend": "qwen", "ts": 5.0, "text": "好",
                "parts": [{"t": "act", "v": a} for a in acts]}

    def _lines(self, msg, expanded=(), mouse=True):
        snap = {"messages": [msg], "expand_thinking": False, "mouse": mouse,
                "expanded_thinking": set(expanded)}
        return build_lines_with_hits(snap, 60)

    def test_long_activity_collapses_to_one_clickable_line(self):
        msg = self._msg(self.LONG)
        lines, hits = self._lines(msg)
        rows = [(t, h) for (t, _), h in zip(lines, hits) if "run_bash" in t]
        self.assertEqual(len(rows), 1, "收合後只能佔一行")
        self.assertIn("點一下展開", rows[0][0])
        self.assertEqual(rows[0][1], activity_key(msg, 0))

    def test_collapsing_only_scans_the_visible_prefix(self):
        """百萬字工具輸出不能讓每次重繪都重新走訪百萬個字元。"""
        msg = self._msg("run_bash " + "x" * 1_000_000)
        original = tuiview_mod.char_width
        with mock.patch.object(tuiview_mod, "char_width", wraps=original) as measured:
            lines, hits = self._lines(msg)
        rows = [(t, h) for (t, _), h in zip(lines, hits) if "run_bash" in t]
        self.assertEqual(len(rows), 1)
        self.assertLess(measured.call_count, 1_000)

    def test_short_activity_is_not_clickable(self):
        """沒有東西可展開就不該看起來可點。"""
        lines, hits = self._lines(self._msg("list_dir ."))
        rows = [h for (t, _), h in zip(lines, hits) if "list_dir" in t]
        self.assertEqual(rows, [None])

    def test_expanding_shows_every_character(self):
        msg = self._msg(self.LONG)
        lines, hits = self._lines(msg, expanded={activity_key(msg, 0)})
        joined = "".join(t.strip() for (t, _), h in zip(lines, hits)
                         if h == activity_key(msg, 0))
        self.assertNotIn("點一下展開", joined)
        self.assertEqual(joined.count("很長的指令"), 8)

    def test_expanded_lines_stay_clickable_to_collapse(self):
        msg = self._msg(self.LONG)
        lines, hits = self._lines(msg, expanded={activity_key(msg, 0)})
        marked = [h for (t, _), h in zip(lines, hits) if "指令" in t]
        self.assertTrue(marked and all(h == activity_key(msg, 0) for h in marked))

    def test_without_a_mouse_it_just_says_truncated(self):
        """提示永遠要是當下真的做得到的那一個。"""
        lines, _ = self._lines(self._msg(self.LONG), mouse=False)
        row = next(t for t, _ in lines if "run_bash" in t)
        self.assertNotIn("點一下", row)
        self.assertIn("…", row)

    def test_activity_keys_never_collide_with_thinking_keys(self):
        msg = self._msg("a")
        self.assertNotEqual(activity_key(msg, 0), thinking_key(msg, 0))

    def test_live_message_gets_a_placeholder_key(self):
        self.assertEqual(activity_key({"backend": "qwen"}, 2), "p#a2")

    def test_million_character_expansion_is_windowed_and_navigable(self):
        msg = self._msg("run_bash " + "中​" * 500_000)
        key = activity_key(msg, 0)
        original = tuiview_mod.char_width
        with mock.patch.object(tuiview_mod, "char_width", wraps=original) as measured:
            lines, hits = self._lines(msg, expanded={key})
        activity_rows = [text for (text, _), hit in zip(lines, hits)
                         if hit == key]
        next_hits = [hit for hit in hits
                     if isinstance(hit, str) and hit.startswith(WINDOW_HIT_PREFIX)]
        self.assertLessEqual(len(activity_rows), 200)
        self.assertTrue(next_hits)
        self.assertLess(measured.call_count, 100_000,
                        "expanded rendering must not scan the million-char tail")

        offset = int(next_hits[0].split(":", 2)[1])
        snap = {"messages": [msg], "expand_thinking": False, "mouse": True,
                "expanded_thinking": {key}, "activity_windows": {key: offset}}
        page_lines, page_hits = build_lines_with_hits(snap, 60)
        self.assertTrue(any("上一頁" in text for text, _ in page_lines))
        self.assertTrue(any(isinstance(hit, str)
                            and hit.startswith(WINDOW_HIT_PREFIX)
                            for hit in page_hits))

    def test_non_string_legacy_activity_and_zero_width_content_do_not_crash(self):
        msg = {"role": "assistant", "backend": "qwen", "ts": 7.0,
               "text": 123,
               "parts": [{"t": "act", "v": {"legacy": [1, 2]}},
                         {"t": "text", "v": "中​‍文"}, 42]}
        lines, hits = self._lines(msg)
        rendered = "\n".join(text for text, _ in lines)
        self.assertIn("legacy", rendered)
        self.assertIn("中​‍文", rendered)
        self.assertEqual(len(lines), len(hits))


class OutcomeRenderTest(unittest.TestCase):
    def test_all_semantic_outcomes_are_visibly_distinct(self):
        messages = []
        for index, outcome in enumerate(
                ("complete", "partial", "stopped", "blocked", "failed")):
            messages.append({
                "role": "assistant", "backend": "qwen", "ts": index + 1.0,
                "text": outcome, "outcome": outcome,
                "trace_id": f"trace-{index}", "turn_id": f"turn-{index}",
                "evidence": [{"verified": True}],
                "pending_work": [] if outcome == "complete" else ["next"],
            })
        rendered = "\n".join(
            text for text, _ in build_lines(
                {"messages": messages, "expand_thinking": False}, 100))
        for label in ("完成", "部分完成", "已停止", "受阻", "失敗"):
            self.assertIn(f"◇ {label} ·", rendered)


if __name__ == "__main__":
    unittest.main()
