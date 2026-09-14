"""送圖之前的有界預處理（qwen-vision · Bounded image preprocessing）。

驗的是四件事：超過上限會縮、上限以內不付代價、原檔永遠不動、每一條失敗路徑都
退回原檔並講出來（回合不能因為縮圖失敗而失敗）。

不呼叫任何模型。圖片是測試自己用 stdlib 造的 PNG，不是真實照片。
"""

import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ccb import image_bounds


def make_png(path: Path, width: int, height: int) -> Path:
    """造一張純色 PNG，不依賴 Pillow。"""
    raw = b"".join(b"\x00" + b"\x80" * (width * 3) for _ in range(height))

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return (struct.pack(">I", len(data)) + body
                + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF))

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b""))
    return path


class _Tmp(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="ccb-imgbounds-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.cache = self.root / "cache"


# ================================================== 1. 量尺寸

class SizeTest(_Tmp):
    def test_png_header_is_read_without_any_tool(self):
        src = make_png(self.root / "a.png", 640, 480)
        self.assertEqual(image_bounds._png_size(src), (640, 480))

    def test_size_falls_back_to_header_when_sips_is_missing(self):
        src = make_png(self.root / "a.png", 800, 600)
        with mock.patch.object(image_bounds.shutil, "which", return_value=None):
            self.assertEqual(image_bounds.image_size(src), (800, 600))

    def test_unreadable_file_has_no_size(self):
        bad = self.root / "not-an-image.png"
        bad.write_text("這不是圖", encoding="utf-8")
        with mock.patch.object(image_bounds.shutil, "which", return_value=None):
            self.assertIsNone(image_bounds.image_size(bad))


# ================================================== 2. 上限以內不付代價

class PassThroughTest(_Tmp):
    def test_small_image_is_sent_untouched(self):
        src = make_png(self.root / "small.png", 1280, 800)
        out = image_bounds.bound_image(src, max_edge=1536, cache_dir=self.cache)

        self.assertEqual(out.send, src)
        self.assertFalse(out.resized)
        self.assertEqual((out.width, out.height), (1280, 800))
        self.assertFalse(self.cache.exists(), "上限以內不該產生任何快取檔")
        self.assertIn("原樣送出", out.describe)

    def test_image_exactly_at_the_ceiling_passes_through(self):
        src = make_png(self.root / "edge.png", 1536, 900)
        out = image_bounds.bound_image(src, max_edge=1536, cache_dir=self.cache)
        self.assertFalse(out.resized)
        self.assertEqual(out.send, src)


# ================================================== 3. 超過上限會縮

@unittest.skipUnless(image_bounds.shutil.which("sips"), "需要 macOS 的 sips")
class ResizeTest(_Tmp):
    def test_oversized_image_is_downscaled_and_original_untouched(self):
        src = make_png(self.root / "big.png", 2000, 1200)
        before = src.read_bytes()

        out = image_bounds.bound_image(src, max_edge=1536, cache_dir=self.cache)

        self.assertTrue(out.resized)
        self.assertNotEqual(out.send, src)
        self.assertLessEqual(max(out.width, out.height), 1536)
        self.assertEqual(src.read_bytes(), before, "原檔一個位元組都不能動")
        self.assertIn("原檔未更動", out.describe)

    def test_aspect_ratio_is_preserved(self):
        src = make_png(self.root / "wide.png", 2000, 1000)
        out = image_bounds.bound_image(src, max_edge=1000, cache_dir=self.cache)

        self.assertTrue(out.resized)
        self.assertEqual(out.width, 1000)
        self.assertAlmostEqual(out.height, 500, delta=2)

    def test_second_call_reuses_the_cached_copy(self):
        src = make_png(self.root / "big.png", 2000, 1200)
        first = image_bounds.bound_image(src, max_edge=1536, cache_dir=self.cache)

        # 第二次不應該再叫任何外部工具。
        with mock.patch.object(image_bounds, "_resize_via_sips") as resize:
            second = image_bounds.bound_image(src, max_edge=1536,
                                              cache_dir=self.cache)
        resize.assert_not_called()
        self.assertEqual(second.send, first.send)
        self.assertTrue(second.resized)

    def test_a_changed_source_does_not_hit_the_stale_cache(self):
        src = make_png(self.root / "big.png", 2000, 1200)
        first = image_bounds.bound_image(src, max_edge=1536, cache_dir=self.cache)

        make_png(src, 1800, 1000)          # 同名不同內容
        second = image_bounds.bound_image(src, max_edge=1536, cache_dir=self.cache)
        self.assertNotEqual(first.send, second.send)

    def test_a_different_ceiling_is_a_different_cache_entry(self):
        src = make_png(self.root / "big.png", 2000, 1200)
        a = image_bounds.bound_image(src, max_edge=1536, cache_dir=self.cache)
        b = image_bounds.bound_image(src, max_edge=1024, cache_dir=self.cache)
        self.assertNotEqual(a.send, b.send)


# ================================================== 4. 每條失敗路徑都退回原檔

class DegradeTest(_Tmp):
    def test_every_resize_path_failing_sends_the_original_and_says_so(self):
        src = make_png(self.root / "big.png", 2000, 1200)
        with mock.patch.object(image_bounds, "_resize_via_sips", return_value=False), \
             mock.patch.object(image_bounds, "_resize_via_pillow", return_value=False):
            out = image_bounds.bound_image(src, max_edge=1536, cache_dir=self.cache)

        self.assertEqual(out.send, src)
        self.assertFalse(out.resized)
        self.assertIn("縮圖工具都不可用", out.degraded)
        self.assertIn("以原尺寸", out.describe)

    def test_unmeasurable_image_is_sent_as_is(self):
        bad = self.root / "weird.tiff"
        bad.write_bytes(b"\x00\x01\x02\x03")
        with mock.patch.object(image_bounds, "image_size", return_value=None):
            out = image_bounds.bound_image(bad, max_edge=1536, cache_dir=self.cache)

        self.assertEqual(out.send, bad)
        self.assertIn("量不出尺寸", out.degraded)

    def test_unwritable_cache_directory_degrades(self):
        src = make_png(self.root / "big.png", 2000, 1200)
        with mock.patch.object(image_bounds.Path, "mkdir",
                               side_effect=OSError("read-only")):
            out = image_bounds.bound_image(src, max_edge=1536,
                                           cache_dir=self.cache)
        self.assertEqual(out.send, src)
        self.assertIn("快取目錄建不起來", out.degraded)

    def test_missing_cache_dir_argument_degrades_rather_than_crashing(self):
        src = make_png(self.root / "big.png", 2000, 1200)
        out = image_bounds.bound_image(src, max_edge=1536, cache_dir=None)
        self.assertEqual(out.send, src)
        self.assertIn("快取目錄", out.degraded)


# ================================================== 5. 使用者要原圖

class OriginalOverrideTest(_Tmp):
    def test_force_original_skips_the_ceiling(self):
        src = make_png(self.root / "big.png", 2000, 1200)
        out = image_bounds.bound_image(src, max_edge=512, cache_dir=self.cache,
                                       force_original=True)

        self.assertEqual(out.send, src)
        self.assertFalse(out.resized)
        self.assertIn("使用者要求原尺寸", out.degraded)

    def test_explicit_phrases_are_recognised(self):
        for text in ("我要看原圖", "用原始解析度看", "這張不要縮",
                     "send the original resolution please"):
            with self.subTest(text=text):
                self.assertTrue(image_bounds.wants_original(text))

    def test_ordinary_questions_do_not_trigger_the_override(self):
        for text in ("這張圖在說什麼", "幫我看看這個截圖", "圖上的字是什麼", ""):
            with self.subTest(text=text):
                self.assertFalse(image_bounds.wants_original(text))


# ================================================== 6. 設定值

class ClampTest(unittest.TestCase):
    def test_out_of_range_and_garbage_values_are_clamped(self):
        self.assertEqual(image_bounds.clamp_edge(10), image_bounds.MIN_MAX_EDGE)
        self.assertEqual(image_bounds.clamp_edge(99_999), image_bounds.MAX_MAX_EDGE)
        self.assertEqual(image_bounds.clamp_edge("不是數字"),
                         image_bounds.DEFAULT_MAX_EDGE)
        self.assertEqual(image_bounds.clamp_edge(None),
                         image_bounds.DEFAULT_MAX_EDGE)
        self.assertEqual(image_bounds.clamp_edge(1536), 1536)


# ================================================== 7. backend 接線

class BackendWiringTest(_Tmp):
    """設定驅動、活動列一定講話、覆寫會傳到底。"""

    def _run(self, paths, cfg_extra=None, force=False):
        from ccb.chat.backends import _bound_images
        notes = []
        cfg = {"images_dir": str(self.root / "conv"),
               "qwen_image_max_edge": 1536}
        cfg.update(cfg_extra or {})
        sent = _bound_images(cfg, paths, activity=notes.append,
                             force_original=force)
        return sent, notes

    def test_no_images_does_nothing(self):
        sent, notes = self._run([])
        self.assertEqual(sent, [])
        self.assertEqual(notes, [])

    def test_every_attached_image_gets_an_activity_line(self):
        a = make_png(self.root / "a.png", 800, 600)
        b = make_png(self.root / "b.png", 900, 700)
        sent, notes = self._run([a, b])

        self.assertEqual(sent, [a, b])
        self.assertEqual(len(notes), 2)
        self.assertTrue(all(n.startswith("圖片 ") for n in notes))

    @unittest.skipUnless(image_bounds.shutil.which("sips"), "需要 macOS 的 sips")
    def test_oversized_image_is_bounded_and_reported(self):
        src = make_png(self.root / "big.png", 2400, 1600)
        sent, notes = self._run([src])

        self.assertNotEqual(sent[0], src)
        self.assertIn("已縮到", notes[0])
        self.assertIn("原檔未更動", notes[0])
        self.assertTrue(src.is_file(), "原檔必須還在")

    @unittest.skipUnless(image_bounds.shutil.which("sips"), "需要 macOS 的 sips")
    def test_configured_ceiling_is_honoured(self):
        src = make_png(self.root / "big.png", 2400, 1600)
        sent, _ = self._run([src], {"qwen_image_max_edge": 800})
        self.assertLessEqual(max(image_bounds.image_size(sent[0])), 800)

    def test_force_original_reaches_the_helper(self):
        src = make_png(self.root / "big.png", 2400, 1600)
        sent, notes = self._run([src], force=True)

        self.assertEqual(sent[0], src)
        self.assertIn("使用者要求原尺寸", notes[0])

    def test_without_images_dir_it_degrades_instead_of_crashing(self):
        src = make_png(self.root / "big.png", 2400, 1600)
        sent, notes = self._run([src], {"images_dir": None})

        self.assertEqual(sent[0], src)
        self.assertIn("以原尺寸", notes[0])


# ================================================== 8. 圖片感知的對話預算

class ImageAwareBudgetTest(_Tmp):
    """spec qwen-token-accounting · Image-aware conversation budgeting。"""

    def _project(self):
        from ccb.config import Project
        (self.root / ".ai-shared").mkdir(parents=True, exist_ok=True)
        return Project(self.root)

    def _conv(self, with_image=False):
        from ccb.chat.conversation import Conversation
        chat = self.root / "chat"
        chat.mkdir(parents=True, exist_ok=True)
        conv = Conversation.new(chat)
        if with_image:
            shot = make_png(self.root / "shot.png", 400, 300)
            conv.add_user(f"這張圖在說什麼 {shot}")
        else:
            conv.add_user("純文字問題")
        conv.add_assistant("qwen", None, "回答", True)
        return conv

    # ---- 計數

    def test_conversation_images_counts_user_attachments(self):
        from ccb.chat.tokens import conversation_images
        shot = make_png(self.root / "a.png", 100, 100)
        messages = [{"role": "user", "text": f"看這張 {shot}"},
                    {"role": "assistant", "text": "好"}]
        self.assertEqual(conversation_images(messages), 1)

    def test_conversation_images_counts_generated_images(self):
        from ccb.chat.tokens import conversation_images
        messages = [{"role": "assistant", "text": "畫好了",
                     "images": ["a.png", "b.png"]}]
        self.assertEqual(conversation_images(messages), 2)

    def test_text_only_conversation_has_no_images(self):
        from ccb.chat.tokens import conversation_images
        self.assertEqual(conversation_images(
            [{"role": "user", "text": "沒有圖"}]), 0)

    def test_malformed_messages_do_not_crash_the_count(self):
        from ccb.chat.tokens import conversation_images
        self.assertEqual(conversation_images([None, 7, {}, {"role": "user"}]), 0)

    # ---- 標示

    def test_stats_report_the_image_count(self):
        from ccb.chat import compact as compact_mod
        conv = self._conv(with_image=True)
        stats = compact_mod.context_stats(conv, config={}, blocking=False)

        self.assertEqual(stats["image_count"], 1)
        self.assertFalse(stats["includes_images"],
                         "純文字計數不可以自稱含圖")

    def test_text_only_conversation_reports_zero_images(self):
        from ccb.chat import compact as compact_mod
        stats = compact_mod.context_stats(self._conv(), config={}, blocking=False)
        self.assertEqual(stats["image_count"], 0)

    # ---- 壓縮判斷

    def test_image_aware_observation_is_used_instead_of_text_recount(self):
        """spec：有含圖觀測值就用它 ＋ 之後新增的文字，而不是重算純文字。"""
        from ccb.chat import compact as compact_mod
        conv = self._conv(with_image=True)
        conv.ui["last_qwen_request_tokens"] = 40_000
        conv.ui["last_qwen_request_had_images"] = True
        conv.ui["last_qwen_request_upto"] = len(conv.messages)

        state = compact_mod.auto_compact_state(self._project(), conv,
                                               blocking=False)
        self.assertGreaterEqual(state["used"], 40_000)
        self.assertTrue(state["includes_images"])

    def test_text_added_after_the_observation_is_added_on_top(self):
        from ccb.chat import compact as compact_mod
        conv = self._conv(with_image=True)
        conv.ui["last_qwen_request_tokens"] = 40_000
        conv.ui["last_qwen_request_had_images"] = True
        conv.ui["last_qwen_request_upto"] = len(conv.messages)
        before = compact_mod.auto_compact_state(self._project(), conv,
                                                blocking=False)["used"]

        conv.add_user("後來又問了一個很長的問題" * 200)
        after = compact_mod.auto_compact_state(self._project(), conv,
                                               blocking=False)["used"]
        self.assertGreater(after, before)

    def test_observation_without_images_is_not_substituted(self):
        """那次請求沒附圖時，純文字計數本來就夠，不該拿觀測值蓋過去。"""
        from ccb.chat import compact as compact_mod
        conv = self._conv()
        conv.ui["last_qwen_request_tokens"] = 90_000
        conv.ui["last_qwen_request_had_images"] = False

        state = compact_mod.auto_compact_state(self._project(), conv,
                                               blocking=False)
        self.assertLess(state["used"], 90_000)
        self.assertFalse(state["includes_images"])

    def test_no_observation_falls_back_to_labelled_text_only(self):
        """spec：還沒有含圖觀測 → 數字明確標成純文字，不冒充完整請求量。"""
        from ccb.chat import compact as compact_mod
        conv = self._conv(with_image=True)

        state = compact_mod.auto_compact_state(self._project(), conv,
                                               blocking=False)
        self.assertFalse(state["includes_images"])
        self.assertEqual(state["image_count"], 1)

    def test_garbage_observation_does_not_break_the_decision(self):
        from ccb.chat import compact as compact_mod
        conv = self._conv(with_image=True)
        conv.ui["last_qwen_request_had_images"] = True
        for junk in ("不是數字", None, -1, {}):
            with self.subTest(junk=junk):
                conv.ui["last_qwen_request_tokens"] = junk
                state = compact_mod.auto_compact_state(self._project(), conv,
                                                       blocking=False)
                self.assertIsInstance(state["used"], int)


if __name__ == "__main__":
    unittest.main()
