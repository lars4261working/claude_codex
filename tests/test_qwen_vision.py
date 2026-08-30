"""Qwen 看圖：推論後端切換與圖片附加。不啟動任何模型。

權重本身是多模態的（`Qwen3_5ForConditionalGeneration`，帶 27 層 vision tower），
看不看得了圖取決於用哪個推論層跑：mlx_lm 載入時把視覺塔整個丟掉，mlx_vlm 不會。
"""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ccb.agent.client import content_text, to_vlm_sampling
from ccb.chat.backends import (_model_variant, _server_flavor,
                               build_user_message, find_message_images)


class ServerFlavorTest(unittest.TestCase):
    def test_project_default_is_the_vision_capable_one(self):
        """真權重驗過七項全通、記憶體還比較小，沒有理由預設用看不了圖的那個。"""
        from ccb.config import DEFAULTS
        self.assertEqual(DEFAULTS["qwen_server"], "mlx_vlm")
        self.assertEqual(DEFAULTS["qwen_model_variant"], "original")

    def test_missing_setting_falls_back_to_text_only(self):
        """沒設定時退回 mlx_lm——舊專案的 config.json 不會突然換一個推論層。"""
        self.assertEqual(_server_flavor({}), "mlx_lm")
        self.assertEqual(_server_flavor({"qwen_server": None}), "mlx_lm")

    def test_flavor_is_case_insensitive(self):
        self.assertEqual(_server_flavor({"qwen_server": "MLX_VLM"}), "mlx_vlm")
        self.assertEqual(_server_flavor({"qwen_server": " mlx_vlm "}), "mlx_vlm")

    def test_anything_unrecognised_falls_back(self):
        """設定寫錯不該讓工具層起不來，退回文字模式就好。"""
        self.assertEqual(_server_flavor({"qwen_server": "vllm"}), "mlx_lm")

    def test_mlx_variants_keep_the_configured_mlx_runtime(self):
        for variant in ("mlx_8bit", "mlx_6bit", "flash_next"):
            with self.subTest(variant=variant):
                cfg = {"qwen_model_variant": variant, "qwen_server": "mlx_vlm"}
                self.assertEqual(_model_variant(cfg), variant)
                self.assertEqual(_server_flavor(cfg), "mlx_vlm")

    def test_every_variant_resolves_to_its_own_path_key(self):
        """漏掉路徑對應會讓某個版本靜默指到別人的權重目錄。"""
        from ccb.chat.backends import MODEL_VARIANTS, _qwen_model_path
        from ccb.config import DEFAULTS
        seen = set()
        for variant, key in MODEL_VARIANTS.items():
            with self.subTest(variant=variant):
                self.assertIn(key, DEFAULTS, f"{key} 沒有預設值")
                self.assertNotIn(key, seen, f"{key} 被兩個版本共用")
                seen.add(key)
                cfg = {"qwen_model_variant": variant, key: "/tmp/w-" + variant}
                self.assertEqual(str(_qwen_model_path(cfg)), "/tmp/w-" + variant)

    def test_every_variant_has_its_own_display_name(self):
        """UI 顯示的名稱必須跟著版本走，否則切了版本畫面沒變＝看起來沒生效。"""
        from ccb.chat.backends import (MODEL_VARIANTS, VARIANT_DISPLAY,
                                       variant_model_name)
        self.assertEqual(set(VARIANT_DISPLAY), set(MODEL_VARIANTS),
                         "有版本沒有對應的顯示名稱")
        names = set()
        for variant in MODEL_VARIANTS:
            with self.subTest(variant=variant):
                name = variant_model_name({"qwen_model_variant": variant})
                self.assertNotIn(name, names, f"{variant} 的顯示名稱與別的版本重複")
                names.add(name)

    def test_flash_next_is_not_displayed_as_a_27b(self):
        """它是另一顆模型，被顯示成 27B 的某個量化會讓人完全誤解。"""
        from ccb.chat.backends import variant_display
        name, size = variant_display({"qwen_model_variant": "flash_next"})
        self.assertNotIn("27B", name)
        self.assertIn("Flash-Next", name)
        self.assertTrue(size, "沒有標示載入量")

    def test_unknown_variant_display_falls_back_to_original(self):
        from ccb.chat.backends import variant_model_name
        self.assertEqual(variant_model_name({"qwen_model_variant": "Q6_K_M"}),
                         variant_model_name({"qwen_model_variant": "original"}))

    def test_flash_next_carries_a_context_limit(self):
        """Flash-Next 載入就佔 96.2 GiB，沒有上限就會 Metal OOM（2026-08-29 實測）。"""
        from ccb.config import variant_limits
        limits = variant_limits("flash_next")
        self.assertEqual(limits["context_window_tokens"], 6000)
        self.assertEqual(limits["qwen_final_max_tokens"], 2048)

    # 會累積進「單次請求」的預算。漏掉任何一個，收緊就是假的——第一版只收了
    # context_window_tokens，agent 迴圈照樣吃 qwen_context_chars 的 80,000 字元
    # 與不限輪數，結果把使用者的機器 OOM 到重開機。
    _PER_REQUEST_BUDGETS = (
        "context_window_tokens", "qwen_context_chars",
        "qwen_tool_budget_chars", "qwen_tool_output_chars",
        "qwen_final_max_tokens", "qwen_max_iterations",
    )

    def test_every_variant_limit_covers_all_per_request_budgets(self):
        from ccb.config import VARIANT_LIMITS
        for variant, limits in VARIANT_LIMITS.items():
            for key in self._PER_REQUEST_BUDGETS:
                with self.subTest(variant=variant, key=key):
                    self.assertIn(key, limits, f"{variant} 漏收 {key}")
            self.assertNotEqual(limits["qwen_max_iterations"], 0,
                                f"{variant}：0 是「不限輪數」，等於沒有上限")

    # 生成長度不受「必須比預設小」這條線管，因為它**不累積**：一個回合只有一次
    # 生成，決定會不會 Metal OOM 的是「視窗＋一次生成」的總量，不是它跟全域預設
    # 誰大誰小。REAP-288 的 qwen_max_tokens 就是刻意比預設（2,048）大的——它的
    # 餘裕放得下 4,096，而壓在 1,024 的那次實測，開著思考的回合把配額全花在思考
    # 上、答案 0 字元、finish_reason=length，續寫只好接在空開頭後面硬掰。
    # 約束這兩個鍵的是下面那個 envelope 測項。
    _ENVELOPE_ONLY = ("qwen_final_max_tokens", "qwen_max_tokens")

    def test_every_variant_limit_is_actually_a_clamp(self):
        """累積型預算收緊的值必須真的比預設嚴格，否則寫了等於沒寫。"""
        from ccb.config import DEFAULTS, VARIANT_LIMITS
        for variant, limits in VARIANT_LIMITS.items():
            for key, value in limits.items():
                if key in self._ENVELOPE_ONLY:
                    continue
                with self.subTest(variant=variant, key=key):
                    default = DEFAULTS[key]
                    if isinstance(value, bool):
                        self.assertFalse(value, f"{variant}.{key} 只會是關閉")
                    else:
                        self.assertLess(value, default,
                                        f"{variant}.{key} 沒有比預設小")

    def test_every_variant_request_fits_its_measured_envelope(self):
        """「視窗＋一次生成」必須落在該版本實測可行的最壞情況之內。"""
        from ccb.config import VARIANT_LIMITS, VARIANT_PROFILES, variant_settings
        for variant in VARIANT_LIMITS:
            with self.subTest(variant=variant):
                ceiling = VARIANT_PROFILES[variant]["safe_request_tokens"]
                settings = variant_settings(variant)
                worst = settings["context_window_tokens"] + max(
                    settings["qwen_final_max_tokens"],
                    settings["qwen_max_tokens"])
                self.assertLessEqual(
                    worst, ceiling,
                    f"{variant}：最壞 {worst} tokens 超過實測安全點 {ceiling}")

    def test_every_limited_variant_has_a_memory_profile(self):
        """有上限就一定要有實測數字，否則切換時的告知會變成沒有數字的空話。"""
        from ccb.config import VARIANT_LIMITS, VARIANT_PROFILES
        self.assertEqual(set(VARIANT_LIMITS), set(VARIANT_PROFILES))

    def test_memory_profile_keys_never_reach_the_config_file(self):
        """PROFILES 是給人看的事實，混進 LIMITS 就會被寫成假的設定項。"""
        from ccb.config import DEFAULTS, VARIANT_LIMIT_KEYS, VARIANT_PROFILES
        for variant, profile in VARIANT_PROFILES.items():
            for key in profile:
                with self.subTest(variant=variant, key=key):
                    self.assertNotIn(key, VARIANT_LIMIT_KEYS)
                    self.assertNotIn(key, DEFAULTS)

    def test_variant_settings_covers_every_managed_key(self):
        """每個版本都要對整組受管轄的鍵表態，包含沒有自己上限的版本。"""
        from ccb.chat.backends import MODEL_VARIANTS
        from ccb.config import VARIANT_LIMIT_KEYS, variant_settings
        for variant in (*MODEL_VARIANTS, "Q6_K_M", "", None):
            with self.subTest(variant=variant):
                self.assertEqual(set(variant_settings(variant)),
                                 set(VARIANT_LIMIT_KEYS))

    def test_variant_settings_restores_defaults_for_undeclared_keys(self):
        """這就是那個 bug：REAP 沒宣告 qwen_max_tokens，就不該留著完整版的 1024。

        2026-08-30 使用者的設定檔實際長這樣——版本是 flash_next_reap、
        qwen_max_tokens 是 flash_next 的 1024，介面上完全看不出來。
        """
        from ccb.config import DEFAULTS, VARIANT_LIMIT_KEYS, variant_settings
        self.assertEqual(variant_settings("flash_next")["qwen_max_tokens"], 1024)
        self.assertEqual(variant_settings("flash_next_reap")["qwen_max_tokens"],
                         4096, "REAP 的單輪生成不該沿用完整版的值")
        for variant in ("original", "mlx_8bit", "mlx_6bit"):
            settings = variant_settings(variant)
            for key in VARIANT_LIMIT_KEYS:
                with self.subTest(variant=variant, key=key):
                    self.assertEqual(settings[key], DEFAULTS[key],
                                     "切回 27B 要拿回預設值，不是別人的上限")

    def test_change_notes_state_each_variants_own_numbers(self):
        """告知裡的每個數字都要屬於被選中的那個版本。"""
        from ccb.config import variant_change_notes
        full = "\n".join(variant_change_notes("flash_next"))
        reap = "\n".join(variant_change_notes("flash_next_reap"))
        self.assertIn("96.2", full)
        self.assertIn("11.3", full)
        self.assertIn("工具", full, "完整版關掉了工具，要講")
        self.assertIn("68.5", reap)
        self.assertIn("39.0", reap)
        self.assertNotIn("96.2", reap, "REAP 不該被告知完整版的常駐量")
        self.assertNotIn("關閉", reap, "REAP 的工具是開著的")
        for variant in ("flash_next", "flash_next_reap"):
            with self.subTest(variant=variant):
                notes = "\n".join(variant_change_notes(variant))
                self.assertIn("OOM", notes, "沒說明放寬的後果")

    def test_change_notes_for_an_unlimited_variant_say_defaults_are_back(self):
        """切回沒有上限的版本會改動預算，所以一定要講——沉默才是意外。"""
        from ccb.config import variant_change_notes
        notes = "\n".join(variant_change_notes("original"))
        self.assertIn("預設值", notes)
        self.assertNotIn("GiB", notes)

    def test_flash_next_turns_tools_off_but_reap_keeps_them(self):
        """完整版剩 11 GiB 放不下工具 schema；REAP 剩 39 GiB 放得下。"""
        from ccb.config import variant_limits
        self.assertIs(variant_limits("flash_next")["qwen_tools"], False)
        self.assertNotIn("qwen_tools", variant_limits("flash_next_reap"))

    def test_27b_variants_carry_no_limit(self):
        for variant in ("original", "mlx_8bit", "mlx_6bit", "", None):
            from ccb.config import variant_limits
            with self.subTest(variant=variant):
                self.assertEqual(variant_limits(variant), {})

    def test_invalid_variant_safely_uses_original_runtime(self):
        cfg = {"qwen_model_variant": "Q6_K_M", "qwen_server": "mlx_vlm"}
        self.assertEqual(_model_variant(cfg), "original")
        self.assertEqual(_server_flavor(cfg), "mlx_vlm")


class SamplingTranslationTest(unittest.TestCase):
    """思考開關的位置在兩個後端不一樣，而且送錯**不會報錯**。"""

    def test_thinking_moves_to_the_top_level(self):
        out = to_vlm_sampling({"max_tokens": 2048, "temperature": 0.7,
                               "chat_template_kwargs": {"enable_thinking": True,
                                                        "reasoning_effort": "low"}})
        self.assertEqual(out["enable_thinking"], True)
        self.assertEqual(out["reasoning_effort"], "low")
        self.assertNotIn("chat_template_kwargs", out,
                         "mlx_vlm 是 extra=allow，留著只會被安靜忽略")
        self.assertEqual(out["max_tokens"], 2048)
        self.assertEqual(out["temperature"], 0.7)

    def test_thinking_off_is_carried_over(self):
        """這條最要緊：翻譯漏掉的話會變成「關不掉的思考」，而且沒有錯誤訊息。"""
        out = to_vlm_sampling({"chat_template_kwargs": {"enable_thinking": False}})
        self.assertIs(out["enable_thinking"], False)

    def test_reasoning_effort_only_travels_when_set(self):
        out = to_vlm_sampling({"chat_template_kwargs": {"enable_thinking": False}})
        self.assertNotIn("reasoning_effort", out)

    def test_plain_sampling_is_untouched(self):
        self.assertEqual(to_vlm_sampling({"max_tokens": 8}), {"max_tokens": 8})


class ContentTextTest(unittest.TestCase):
    """看圖的訊息 content 是陣列，凡是拿它當字串用的地方都要先轉。"""

    def test_string_passes_through(self):
        self.assertEqual(content_text("你好"), "你好")

    def test_parts_are_joined(self):
        self.assertEqual(content_text([
            {"type": "text", "text": "這張"},
            {"type": "image_url", "image_url": {"url": "/a.png"}},
            {"type": "text", "text": "在說什麼"}]), "這張在說什麼")

    def test_junk_never_raises(self):
        for value in (None, 42, [], [None, "x"], {"a": 1}):
            self.assertIsInstance(content_text(value), str)


class FindImagesTest(unittest.TestCase):
    """把圖拖進終端機貼出來的是一個路徑——要撈得出來才有圖可看。"""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="ccb-img-"))
        for name in ("cat.png", "my pic.jpg", "貓咪.png"):
            (self.dir / name).write_bytes(b"x")

    def test_plain_absolute_path(self):
        found = find_message_images(f"這張圖在說什麼 {self.dir}/cat.png")
        self.assertEqual([p.name for p in found], ["cat.png"])

    def test_escaped_space_from_drag_and_drop(self):
        found = find_message_images(f"{self.dir}/my\\ pic.jpg 這張呢")
        self.assertEqual([p.name for p in found], ["my pic.jpg"])

    def test_chinese_punctuation_does_not_glue_onto_the_path(self):
        """中文沒有空白，切詞會整段黏在一起——所以是掃路徑不是切詞。"""
        found = find_message_images(f"看看'{self.dir}/cat.png'，還有別的")
        self.assertEqual([p.name for p in found], ["cat.png"])
        found = find_message_images(f"「{self.dir}/貓咪.png」這張")
        self.assertEqual([p.name for p in found], ["貓咪.png"])

    def test_several_images_in_one_message(self):
        found = find_message_images(
            f"比較 {self.dir}/cat.png 跟 {self.dir}/貓咪.png 有什麼不同？")
        self.assertEqual(len(found), 2)

    def test_missing_files_are_skipped(self):
        """不存在就不是要看的圖，送過去只會讓推論層拋例外。"""
        self.assertEqual(find_message_images(f"{self.dir}/nope.png"), [])

    def test_a_filename_mentioned_in_prose_is_not_an_image(self):
        self.assertEqual(find_message_images("logo.png 這個檔名只是在講事情"), [])

    def test_limit_is_respected(self):
        for i in range(6):
            (self.dir / f"x{i}.png").write_bytes(b"x")
        text = " ".join(f"{self.dir}/x{i}.png" for i in range(6))
        self.assertEqual(len(find_message_images(text, limit=3)), 3)


class BuildUserMessageTest(unittest.TestCase):
    def test_without_images_it_stays_a_plain_string(self):
        """沒有圖就不要動訊息形狀——所有既有的路徑都預期它是字串。"""
        self.assertEqual(build_user_message("你好", []),
                         {"role": "user", "content": "你好"})

    def test_with_images_it_becomes_parts(self):
        msg = build_user_message("這張在說什麼", [Path("/tmp/a.png")])
        self.assertEqual(msg["content"][0], {"type": "text",
                                             "text": "這張在說什麼"})
        self.assertEqual(msg["content"][1],
                         {"type": "image_url",
                          "image_url": {"url": "/tmp/a.png"}})

    def test_paths_are_sent_as_paths_not_base64(self):
        """server 跟 ccb 在同一台機器，沒必要把幾 MB 的 base64 塞進每次請求。"""
        msg = build_user_message("看", [Path("/tmp/a.png")])
        self.assertNotIn("base64", str(msg))


class ModelFieldTest(unittest.TestCase):
    """`model` 欄位在兩個後端的意思不一樣，送錯直接 400。"""

    def test_mlx_lm_keeps_the_sentinel(self):
        from ccb.agent.client import MlxClient
        c = MlxClient("http://127.0.0.1:8766", flavor="mlx_lm")
        self.assertEqual(c.model, "default_model")

    def test_mlx_vlm_needs_a_real_path(self):
        """實測：送 default_model 會得到
        「Repository Not Found for url: …/models/default_model」。"""
        from ccb.agent.client import MlxClient
        c = MlxClient("http://127.0.0.1:8766", flavor="mlx_vlm",
                      model="/x/Qwen3.8-27B")
        self.assertEqual(c.model, "/x/Qwen3.8-27B")

    def test_empty_model_never_becomes_blank(self):
        from ccb.agent.client import MlxClient
        self.assertEqual(MlxClient("http://127.0.0.1:8766", model="").model,
                         "default_model")


class ConversationImagePathTest(unittest.TestCase):
    """ccb 自己印的 `🖼 圖片：<對話 id>/<檔名>` 使用者會直接複製到下一則訊息。"""

    def setUp(self):
        self.images_dir = Path(tempfile.mkdtemp(prefix="ccb-conv-"))
        self.cid = "01c6a4df15fe"
        (self.images_dir / self.cid).mkdir()
        (self.images_dir / self.cid / "ccb-20260823_175609.png").write_bytes(b"x")
        self.text = ("可以幫我加上字樣在："
                     f"{self.cid}/ccb-20260823_175609.png 這張照片上嗎")

    def test_resolved_against_the_images_dir(self):
        found = find_message_images(self.text, images_dir=self.images_dir)
        self.assertEqual([p.name for p in found], ["ccb-20260823_175609.png"])

    def test_without_the_images_dir_it_is_not_a_path(self):
        """沒有基準目錄時它就只是一段字，不能亂猜。"""
        self.assertEqual(find_message_images(self.text), [])

    def test_a_random_word_with_a_slash_is_not_an_image(self):
        self.assertEqual(
            find_message_images("看看 docs/測試清單.png 這個",
                                images_dir=self.images_dir), [])


class HealthCheckTest(unittest.TestCase):
    """兩個後端的健康回應不一樣，寫死一家的字串會讓另一家永遠啟動不了。"""

    def test_both_status_words_count_as_healthy(self):
        from ccb.chat.backends import _HEALTHY
        self.assertIn("ok", _HEALTHY)        # mlx_lm
        self.assertIn("healthy", _HEALTHY)   # mlx_vlm


if __name__ == "__main__":
    unittest.main()
