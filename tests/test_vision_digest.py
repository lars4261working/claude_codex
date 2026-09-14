"""看過的圖記成描述，追問時代替重附原圖（qwen-vision · Recorded vision digest）。

這是一個**有損投影**，所以測的重點不是「它能省多少」，而是那幾條硬規則有沒有守住：
產生它的那一回合不准用它、每次替換都要講、有疑慮就回去看真圖、關掉開關就完全
恢復原行為。

不呼叫任何模型：描述文字一律是測試自己給的字串。
"""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ccb.chat import vision_digest


class _Tmp(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="ccb-digest-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def image(self, name="a.png", body=b"payload") -> Path:
        path = self.root / name
        path.write_bytes(body)
        return path


# ================================================== 1. 記錄與定址

class RecordTest(_Tmp):
    def test_record_is_bounded_and_normalised(self):
        entry = vision_digest.record("  一段   很長的\n\n描述  " * 500,
                                     question="這是什麼", name="a.png")

        self.assertLessEqual(len(entry["text"]), vision_digest.MAX_DIGEST_CHARS)
        self.assertNotIn("\n", entry["text"])
        self.assertEqual(entry["name"], "a.png")
        self.assertLessEqual(len(entry["question"]), 300)

    def test_empty_description_records_nothing(self):
        for junk in ("", "   ", "\n\n", None):
            with self.subTest(junk=junk):
                self.assertEqual(vision_digest.record(junk), {})

    def test_key_is_content_addressed(self):
        img = self.image()
        first = vision_digest.image_key(img)

        img.write_bytes(b"different content entirely")
        self.assertNotEqual(vision_digest.image_key(img), first,
                            "改過的檔案不可以沿用舊描述")

    def test_missing_file_still_produces_a_key(self):
        self.assertTrue(vision_digest.image_key(self.root / "gone.png"))


# ================================================== 2. 有界的儲存

class MergeTest(_Tmp):
    def test_store_is_bounded_oldest_first(self):
        store = {}
        for i in range(vision_digest.MAX_DIGESTS + 8):
            entry = vision_digest.record(f"描述 {i}")
            entry["ts"] = float(i)
            store = vision_digest.merge(store, f"key{i}", entry)

        self.assertLessEqual(len(store), vision_digest.MAX_DIGESTS)
        self.assertIn(f"key{vision_digest.MAX_DIGESTS + 7}", store,
                      "最新的一定留得住")

    def test_merge_drops_malformed_entries(self):
        store = vision_digest.merge(
            {"good": {"text": "有效"}, "bad": {}, 7: {"text": "鍵不是字串"},
             "alsobad": "不是 dict"},
            "new", vision_digest.record("新的"))

        self.assertIn("good", store)
        self.assertIn("new", store)
        self.assertNotIn("bad", store)
        self.assertNotIn("alsobad", store)

    def test_merging_nothing_keeps_the_store(self):
        store = vision_digest.merge({"a": {"text": "x"}}, "b", {})
        self.assertEqual(set(store), {"a"})


# ================================================== 3. 查找：半套投影比沒有更危險

class LookupTest(_Tmp):
    def test_all_images_must_have_a_digest(self):
        a, b = self.image("a.png"), self.image("b.png", b"other")
        store = {vision_digest.image_key(a): vision_digest.record("A 的描述")}

        self.assertTrue(vision_digest.lookup(store, [a]))
        self.assertEqual(vision_digest.lookup(store, [a, b]), [],
                         "缺一張就不該用描述回答")

    def test_empty_store_finds_nothing(self):
        img = self.image()
        for store in (None, {}, "不是 dict", []):
            with self.subTest(store=store):
                self.assertEqual(vision_digest.lookup(store, [img]), [])

    def test_entry_without_text_is_not_usable(self):
        img = self.image()
        store = {vision_digest.image_key(img): {"ts": 1.0}}
        self.assertEqual(vision_digest.lookup(store, [img]), [])


# ================================================== 4. 什麼時候一定要看真圖

class NeedsRealImageTest(unittest.TestCase):
    def test_explicit_re_look_requests(self):
        for text in ("再看一次那張圖", "你重新看一下", "仔細看圖片右下角",
                     "放大看那個字", "我要看原圖"):
            with self.subTest(text=text):
                self.assertTrue(vision_digest.needs_real_image(text))

    def test_detail_questions_go_back_to_the_image(self):
        for text in ("左上角那個是什麼", "第幾行出錯", "顏色是什麼色碼",
                     "數一數有幾個按鈕", "look again at this"):
            with self.subTest(text=text):
                self.assertTrue(vision_digest.needs_real_image(text))

    def test_ordinary_follow_ups_can_use_the_digest(self):
        for text in ("那你剛剛的結論是什麼", "幫我把它寫成一段文字",
                     "所以該怎麼修", "總結一下", ""):
            with self.subTest(text=text):
                self.assertFalse(vision_digest.needs_real_image(text))


# ================================================== 5. 替換一定要看得見

class AnnouncementTest(_Tmp):
    def test_message_text_says_it_is_a_description_not_an_image(self):
        records = [vision_digest.record("一隻貓坐在鍵盤上", name="cat.png")]
        text = vision_digest.as_message_text(records)

        self.assertIn("記錄描述", text)
        self.assertIn("沒有重新附上原圖", text)
        self.assertIn("再看一次", text, "回頭看真圖的路要講出來")
        self.assertIn("一隻貓坐在鍵盤上", text)

    def test_activity_line_names_what_was_substituted(self):
        records = [vision_digest.record("內容", name="shot.png")]
        line = vision_digest.activity_line(records)

        self.assertIn("shot.png", line)
        self.assertIn("沒有重新送出原圖", line)

    def test_nothing_to_say_when_there_are_no_records(self):
        self.assertEqual(vision_digest.as_message_text([]), "")


# ================================================== 6. 產生時給模型的指示

class InstructionTest(unittest.TestCase):
    def test_instruction_covers_the_dimensions_the_spec_requires(self):
        text = vision_digest.instruction()
        for dimension in ("主體", "文字", "版面", "顏色"):
            self.assertIn(dimension, text)

    def test_the_original_question_is_carried_and_bounded(self):
        text = vision_digest.instruction("這張圖的錯誤訊息是什麼" * 100)
        self.assertIn("剛才使用者問的是", text)
        self.assertLess(len(text), 1_200)

    def test_no_question_leaves_the_instruction_generic(self):
        self.assertNotIn("剛才使用者問的是", vision_digest.instruction(""))


# ================================================== 7. 接線上的決策

class WiringDecisionTest(_Tmp):
    """驗 backends 那幾個分支的判斷條件本身（不啟動模型）。"""

    def _should_use_digest(self, cfg, prompt, images):
        from ccb.chat.backends import _cfg_bool
        if not _cfg_bool(cfg.get("qwen_vision_digest"), True):
            return []
        if vision_digest.needs_real_image(prompt):
            return []
        return vision_digest.lookup(cfg.get("vision_digests"), images)

    def test_digest_is_used_for_an_ordinary_follow_up(self):
        img = self.image()
        cfg = {"vision_digests": {
            vision_digest.image_key(img): vision_digest.record("描述")}}
        self.assertTrue(self._should_use_digest(cfg, "所以結論是什麼", [img]))

    def test_switch_off_restores_re_attachment(self):
        img = self.image()
        cfg = {"qwen_vision_digest": False,
               "vision_digests": {
                   vision_digest.image_key(img): vision_digest.record("描述")}}
        self.assertEqual(self._should_use_digest(cfg, "結論是什麼", [img]), [],
                         "關掉開關就要完全回到重附原圖")

    def test_detail_question_bypasses_the_digest(self):
        img = self.image()
        cfg = {"vision_digests": {
            vision_digest.image_key(img): vision_digest.record("描述")}}
        self.assertEqual(self._should_use_digest(cfg, "左上角寫什麼", [img]), [])

    def test_no_digest_yet_means_re_attachment(self):
        img = self.image()
        self.assertEqual(self._should_use_digest({}, "結論是什麼", [img]), [])


# ================================================== 8. 產生端

class _FakeStream:
    def __init__(self, text):
        self.text = text


class _FakeClient:
    """站在 MlxClient 的位置。記下被呼叫幾次，好驗證「不該叫就別叫」。"""

    def __init__(self, text="一張截圖，左側是檔案樹，右側是程式碼", error=None):
        self.text = text
        self.error = error
        self.calls = 0

    def stream(self, messages, **_kw):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return _FakeStream(self.text)


class ProductionTest(_Tmp):
    def _record(self, client, images, question="這張圖在說什麼", keys=None):
        from ccb.chat.backends import _record_vision_digest
        notes = []
        out = _record_vision_digest(client, images, question,
                                    activity=notes.append, key_source=keys)
        return out, notes

    def test_single_image_is_recorded_under_its_own_key(self):
        img = self.image()
        client = _FakeClient()
        out, notes = self._record(client, [img])

        self.assertEqual(client.calls, 1)
        self.assertEqual(set(out), {vision_digest.image_key(img)})
        entry = out[vision_digest.image_key(img)]
        self.assertIn("檔案樹", entry["text"])
        self.assertEqual(entry["name"], img.name)
        self.assertTrue(any("已記下" in n for n in notes), "記下來要講一聲")

    def test_recorded_digest_is_immediately_usable_by_lookup(self):
        """產生端與消費端要對得起來——鍵算錯的話這條會抓到。"""
        img = self.image()
        out, _ = self._record(_FakeClient(), [img])
        self.assertTrue(vision_digest.lookup(out, [img]))

    def test_key_follows_the_original_not_the_downscaled_copy(self):
        """回歸：大圖會先縮成副本再送，鍵必須跟著**原檔**走。

        追問時 `find_message_images` 從歷史文字撈到的是原始路徑；鍵若記成副本
        的，描述就記了卻永遠查不到——白付一次模型呼叫，而且完全沒有徵兆。
        """
        original = self.image("photo.png", b"the original bytes")
        downscaled = self.image("photo-9f2c-1536.png", b"smaller")
        client = _FakeClient()

        out, _ = self._record(client, [downscaled], keys=[original])

        self.assertEqual(set(out), {vision_digest.image_key(original)})
        self.assertNotIn(vision_digest.image_key(downscaled), out)
        self.assertTrue(vision_digest.lookup(out, [original]),
                        "用原檔路徑一定要查得到")
        self.assertEqual(out[vision_digest.image_key(original)]["name"],
                         "photo.png", "顯示名要是使用者認得的那個")

    def test_mismatched_key_count_records_nothing(self):
        a, b = self.image("a.png"), self.image("b.png", b"other")
        client = _FakeClient()
        out, _ = self._record(client, [a], keys=[a, b])

        self.assertEqual(out, {})
        self.assertEqual(client.calls, 0)

    def test_multiple_images_record_nothing_and_cost_nothing(self):
        """lookup 要求每張都有描述，只記第一張等於永遠用不上——別白叫模型。"""
        a, b = self.image("a.png"), self.image("b.png", b"other")
        client = _FakeClient()
        out, notes = self._record(client, [a, b])

        self.assertEqual(out, {})
        self.assertEqual(client.calls, 0, "多圖時不該呼叫模型")
        self.assertEqual(notes, [])

    def test_no_images_records_nothing(self):
        client = _FakeClient()
        out, _ = self._record(client, [])
        self.assertEqual(out, {})
        self.assertEqual(client.calls, 0)

    def test_model_failure_is_silent_and_harmless(self):
        """digest 只是最佳化，絕不能影響已經完成的回答。"""
        from ccb.agent.client import ClientError
        img = self.image()
        for error in (ClientError("服務不在"), OSError("連線斷了"),
                      ValueError("壞掉的回應")):
            with self.subTest(error=type(error).__name__):
                out, notes = self._record(_FakeClient(error=error), [img])
                self.assertEqual(out, {})
                self.assertEqual(notes, [])

    def test_empty_description_is_not_recorded(self):
        img = self.image()
        out, notes = self._record(_FakeClient(text="   "), [img])
        self.assertEqual(out, {})
        self.assertEqual(notes, [])

    def test_overlong_description_is_bounded(self):
        img = self.image()
        out, _ = self._record(_FakeClient(text="很長的描述" * 5_000), [img])
        entry = out[vision_digest.image_key(img)]
        self.assertLessEqual(len(entry["text"]), vision_digest.MAX_DIGEST_CHARS)

    def test_the_question_is_carried_into_the_record(self):
        img = self.image()
        out, _ = self._record(_FakeClient(), [img], question="錯誤訊息是什麼")
        self.assertEqual(out[vision_digest.image_key(img)]["question"],
                         "錯誤訊息是什麼")


if __name__ == "__main__":
    unittest.main()
