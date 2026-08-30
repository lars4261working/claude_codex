"""提示詞設定檔（取向）與設定驅動的自動路由。

這兩件事的共同重點是：**行為由設定決定，程式碼裡不寫死**。
所以測試也集中在「設定寫什麼，就會發生什麼」，以及「設定寫壞時不會炸」。
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import ccb.chat.engine as engine_mod
from ccb import prompts
from ccb.chat.conversation import Conversation
from ccb.chat.controller import TuiController
from ccb.chat.engine import TurnControl, run_turn
from ccb.chat.router import (apply_bias, build_prompt, classify,
                             classify_by_keyword)
from ccb.config import DEFAULTS, Project
from ccb.initproj import apply_prompt_profile
from tests.fake_backend import make_fake


def _project() -> Project:
    root = Path(tempfile.mkdtemp(prefix="ccb-prompt-"))
    (root / ".ai-shared").mkdir()
    return Project(root)


# ------------------------------------------------------------ 儲存層

class ProfileStoreTest(unittest.TestCase):
    def setUp(self):
        self.project = _project()

    def test_write_read_roundtrip(self):
        prompts.write_profile(self.project, "我的取向", "- 講重點")
        self.assertEqual(prompts.read_profile(self.project, "我的取向"), "- 講重點")

    def test_name_rejects_path_traversal(self):
        """名稱會變成檔名，讓 ../ 進去等於可以寫到專案外。"""
        for bad in ("../evil", "a/b", "..", "a\\b"):
            with self.assertRaises(prompts.PromptError, msg=bad):
                prompts.normalise_name(bad)

    def test_name_rejects_empty_and_illegal(self):
        for bad in ("", "   ", "!!!", "a" * 80):
            with self.assertRaises(prompts.PromptError, msg=repr(bad)):
                prompts.normalise_name(bad)

    def test_name_strips_md_suffix(self):
        self.assertEqual(prompts.normalise_name("簡潔.md"), "簡潔")

    def test_size_cap_is_enforced(self):
        """提示詞太長會稀釋重點，對本機小模型尤其明顯。"""
        with self.assertRaises(prompts.PromptError) as ctx:
            prompts.write_profile(self.project, "太長", "x" * (prompts.MAX_PROFILE_CHARS + 1))
        self.assertIn("超過上限", str(ctx.exception))

    def test_overwrite_needs_force(self):
        prompts.write_profile(self.project, "a", "1")
        with self.assertRaises(prompts.PromptError):
            prompts.write_profile(self.project, "a", "2")
        prompts.write_profile(self.project, "a", "2", overwrite=True)
        self.assertEqual(prompts.read_profile(self.project, "a"), "2")

    def test_import_from_file(self):
        src = Path(tempfile.mkdtemp()) / "來源.md"
        src.write_text("# 來源\n- 規矩", encoding="utf-8")
        path = prompts.import_profile(self.project, src)
        self.assertEqual(path.stem, "來源")
        self.assertIn("規矩", prompts.read_profile(self.project, "來源"))

    def test_import_rejects_missing_and_empty(self):
        with self.assertRaises(prompts.PromptError):
            prompts.import_profile(self.project, "/definitely/not/here.md")
        empty = Path(tempfile.mkdtemp()) / "空.md"
        empty.write_text("   \n", encoding="utf-8")
        with self.assertRaises(prompts.PromptError):
            prompts.import_profile(self.project, empty)

    def test_builtins_are_usable_without_importing(self):
        """內建範例可以直接用，不必先匯入——降低第一次嘗試的門檻。"""
        names = [b["name"] for b in prompts.list_builtins()]
        self.assertIn("簡潔", names)
        self.assertTrue(prompts.read_profile(self.project, "簡潔").strip())

    def test_set_active_preserves_other_config_keys(self):
        self.project.update_config({"qwen_max_tokens": 999, "手改的": "要保留"})
        prompts.write_profile(self.project, "x", "內容")
        prompts.set_active(self.project, "x")
        data = json.loads(self.project.config_file.read_text(encoding="utf-8"))
        self.assertEqual(data["prompt_profile"], "x")
        self.assertEqual(data["qwen_max_tokens"], 999)
        self.assertEqual(data["手改的"], "要保留")

    def test_set_active_rejects_unknown_profile(self):
        with self.assertRaises(prompts.PromptError):
            prompts.set_active(self.project, "不存在的取向")

    def test_active_text_is_empty_when_profile_vanishes(self):
        """設定檔被手動刪掉時只能沒有取向，絕不能讓送訊息掛掉。"""
        prompts.write_profile(self.project, "會消失", "內容")
        prompts.set_active(self.project, "會消失")
        prompts.delete_profile(self.project, "會消失")
        self.assertEqual(prompts.active_text(self.project), "")


# ------------------------------------------------------------ 套用到記憶檔

class MemoryFileInjectionTest(unittest.TestCase):
    def setUp(self):
        self.project = _project()

    def test_block_written_and_updated_idempotently(self):
        prompts.write_profile(self.project, "甲", "第一版")
        prompts.set_active(self.project, "甲")
        self.assertEqual(apply_prompt_profile(self.project, quiet=True), 2)
        claude = (self.project.root / "CLAUDE.md").read_text(encoding="utf-8")
        self.assertIn("<!-- ccb:prompt:begin -->", claude)
        self.assertIn("第一版", claude)

        prompts.write_profile(self.project, "甲", "第二版", overwrite=True)
        apply_prompt_profile(self.project, quiet=True)
        claude = (self.project.root / "CLAUDE.md").read_text(encoding="utf-8")
        self.assertIn("第二版", claude)
        self.assertNotIn("第一版", claude)
        self.assertEqual(claude.count("<!-- ccb:prompt:begin -->"), 1,
                         "重複套用不該長出第二個區塊")

    def test_turning_off_removes_a_file_ccb_created(self):
        """檔案本來就只有 ccb 的區塊 → 清空後整個刪掉，不要留空殼在專案裡。"""
        prompts.write_profile(self.project, "乙", "取向內容")
        prompts.set_active(self.project, "乙")
        apply_prompt_profile(self.project, quiet=True)
        target = self.project.root / "CLAUDE.md"
        self.assertTrue(target.is_file())

        prompts.set_active(self.project, None)
        apply_prompt_profile(self.project, quiet=True)
        self.assertFalse(target.exists(),
                         "只有 ccb 區塊的檔案清空後應該被刪掉，不留 1 byte 空檔")

    def test_turning_off_keeps_files_with_other_content(self):
        """使用者自己寫的內容絕不能因為清取向而消失。"""
        target = self.project.root / "CLAUDE.md"
        target.write_text("# 我自己寫的專案說明\n\n請照這個做。\n", encoding="utf-8")
        prompts.write_profile(self.project, "丁", "取向內容")
        prompts.set_active(self.project, "丁")
        apply_prompt_profile(self.project, quiet=True)
        prompts.set_active(self.project, None)
        apply_prompt_profile(self.project, quiet=True)

        self.assertTrue(target.is_file(), "有使用者內容的檔案不可被刪")
        content = target.read_text(encoding="utf-8")
        self.assertIn("我自己寫的專案說明", content)
        self.assertNotIn("取向內容", content)
        self.assertNotIn("ccb:prompt", content)

    def test_clearing_does_not_create_files(self):
        """沒有取向、也沒有記憶檔時，不該為了清空而生出空檔案。"""
        apply_prompt_profile(self.project, quiet=True)
        self.assertFalse((self.project.root / "CLAUDE.md").exists())

    def test_handoff_block_is_untouched(self):
        """兩個受管區塊必須各自獨立——換取向不該動到交接指示。"""
        target = self.project.root / "CLAUDE.md"
        target.write_text("<!-- ccb:begin -->\n交接指示\n<!-- ccb:end -->\n",
                          encoding="utf-8")
        prompts.write_profile(self.project, "丙", "取向")
        prompts.set_active(self.project, "丙")
        apply_prompt_profile(self.project, quiet=True)
        content = target.read_text(encoding="utf-8")
        self.assertIn("交接指示", content)
        self.assertIn("取向", content)


# ------------------------------------------------------------ 套用到 Qwen

class QwenProfileWiringTest(unittest.TestCase):
    def test_profile_reaches_qwen_system_prompt(self):
        project = _project()
        prompts.write_profile(project, "取向", "- 一律用條列")
        prompts.set_active(project, "取向")
        project.update_config({"qwen_system_prompt": "專案自訂補充"})

        conv = Conversation.new(project.shared_dir / "chat")
        fake = make_fake(reply="ok", session_id=None)
        original = engine_mod.BACKEND_CLASSES
        engine_mod.BACKEND_CLASSES = {"qwen": fake}
        try:
            run_turn(project, conv, project.shared_dir / "chat" / "images",
                     "qwen", "", "問題", {}, lambda ev: None, TurnControl())
        finally:
            engine_mod.BACKEND_CLASSES = original
        sent = fake.last_call["options"]["qwen"]["qwen_system_prompt"]
        self.assertIn("一律用條列", sent)
        self.assertIn("專案自訂補充", sent, "設定檔與 config 的自訂字串應該併存")
        self.assertLess(sent.index("一律用條列"), sent.index("專案自訂補充"),
                        "設定檔在前、config 補充在後")


# ------------------------------------------------------------ 路由：設定驅動

class RouterConfigTest(unittest.TestCase):
    def setUp(self):
        self.project = _project()
        self.project.update_config({"router_backend": "keyword"})

    def test_classifier_prompt_is_built_from_descriptions(self):
        """改 description 就能改分類取向——這是它存在的理由。"""
        routes = {"甲": {"backend": "claude", "model": "", "keywords": [],
                        "description": "只處理甲類的事"},
                  "乙": {"backend": "codex", "model": "", "keywords": [],
                        "description": "只處理乙類的事"}}
        text = build_prompt(routes, "測試訊息")
        self.assertIn("- 甲：只處理甲類的事", text)
        self.assertIn("- 乙：只處理乙類的事", text)
        self.assertIn("甲 / 乙", text)
        self.assertIn("測試訊息", text)

    def test_new_category_needs_no_code_change(self):
        self.project.update_config({"routes": {
            "翻譯": {"backend": "qwen", "model": "", "description": "翻譯",
                    "keywords": ["翻譯", "translate"]},
            "general": {"backend": "claude", "model": "", "description": "其他",
                        "keywords": []},
        }})
        result = classify(self.project, "幫我翻譯這段")
        self.assertEqual(result["category"], "翻譯")
        self.assertEqual(result["backend"], "qwen")

    def test_keyword_order_follows_config_order(self):
        routes = DEFAULTS["routes"]
        self.assertEqual(classify_by_keyword(routes, "畫一張貓咪海報"), "image")
        self.assertEqual(classify_by_keyword(routes, "用本機模型看一下"), "local")
        self.assertEqual(classify_by_keyword(routes, "今天禮拜幾"), "general")

    def test_keyword_backend_never_calls_a_model(self):
        """router_backend=keyword 要完全離線；呼叫到 claude 就是 bug。"""
        import ccb.chat.router as router_mod
        called = []
        original = router_mod._classify_by_claude
        router_mod._classify_by_claude = lambda *a: called.append(1)
        try:
            classify(self.project, "隨便問")
        finally:
            router_mod._classify_by_claude = original
        self.assertEqual(called, [])

    def test_malformed_routes_do_not_crash(self):
        for bad in ({"general": "不是物件"}, {}, {"x": {"backend": "不存在的後端"}}):
            self.project.update_config({"routes": bad})
            result = classify(self.project, "問題")
            self.assertIn(result["backend"], ("claude", "codex", "qwen"))


class RouteBiasTest(unittest.TestCase):
    def setUp(self):
        self.project = _project()
        self.project.update_config({"router_backend": "keyword"})

    def test_local_bias_sends_everything_to_qwen_including_images(self):
        self.project.update_config({"route_bias": "local"})
        self.assertEqual(classify(self.project, "重構這個函式")["backend"], "qwen")
        # 有了本機 Qwen-Image，生圖也不必離開這台電腦
        self.assertEqual(classify(self.project, "畫一張海報")["backend"], "qwen")

    def test_quality_and_fast_swap_models_not_backends(self):
        self.project.update_config({"route_bias": "quality"})
        r = classify(self.project, "今天禮拜幾")
        self.assertEqual((r["backend"], r["model"]), ("claude", "opus"))
        self.project.update_config({"route_bias": "fast"})
        r = classify(self.project, "今天禮拜幾")
        self.assertEqual((r["backend"], r["model"]), ("claude", "haiku"))

    def test_bias_reason_is_visible_to_the_user(self):
        self.project.update_config({"route_bias": "local"})
        self.assertIn("取向 local", classify(self.project, "重構函式")["reason"])

    def test_unknown_bias_is_ignored(self):
        self.project.update_config({"route_bias": "亂寫"})
        backend, model, note = apply_bias(self.project, "claude", "sonnet", "find_files")
        self.assertEqual((backend, model, note), ("claude", "sonnet", ""))


# ------------------------------------------------------------ TUI 指令

class PromptCommandTest(unittest.TestCase):
    def setUp(self):
        root = Path(tempfile.mkdtemp(prefix="ccb-prompt-cmd-"))
        (root / ".ai-shared").mkdir()
        self.ctl = TuiController(Project(root))

    def notices(self):
        return "\n".join(self.ctl.take_notices())

    def test_prompt_lists_builtins_when_empty(self):
        self.ctl.handle_input("/prompt")
        out = self.notices()
        self.assertIn("目前取向", out)
        self.assertIn("簡潔", out)

    def test_prompt_switch_and_off(self):
        self.ctl.handle_input("/prompt 嚴謹")
        self.assertIn("取向已切到「嚴謹」", self.notices())
        self.assertEqual(prompts.active_name(self.ctl.project), "嚴謹")
        self.ctl.handle_input("/prompt off")
        self.assertIn("已停用", self.notices())
        self.assertEqual(prompts.active_name(self.ctl.project), "")

    def test_prompt_unknown_name_reports_cleanly(self):
        self.ctl.handle_input("/prompt 不存在的")
        self.assertIn("找不到", self.notices())

    def test_bias_command(self):
        self.ctl.handle_input("/bias")
        self.assertIn("balanced", self.notices())
        self.ctl.handle_input("/bias local")
        self.assertIn("local", self.notices())
        self.assertEqual(self.ctl.project.config["route_bias"], "local")
        self.ctl.handle_input("/bias 亂寫")
        self.assertIn("取向只能是", self.notices())

    def test_route_shows_classifier_and_bias(self):
        self.ctl.handle_input("/route")
        out = self.notices()
        self.assertIn("分類器", out)
        self.assertIn("整體取向", out)


class RouteResetTest(unittest.TestCase):
    """舊版寫下的 config.json 只有 backend/model，沒有 description/keywords。

    那會讓分類器的提示詞變成「（未描述）」、關鍵字 fallback 全空——分類品質
    直接掉下來，而且使用者完全不會發現（實際在使用者的專案裡遇到）。
    """

    def setUp(self):
        self.project = _project()
        self.project.update_config({"routes": {
            "find_files": {"backend": "claude", "model": "sonnet"},
            "general": {"backend": "claude", "model": ""},
        }})

    def test_stale_routes_lose_descriptions_and_keywords(self):
        from ccb.chat.router import _routes, build_prompt
        routes = _routes(self.project)
        self.assertEqual(routes["find_files"]["description"], "")
        self.assertEqual(routes["find_files"]["keywords"], [])
        self.assertIn("（未描述）", build_prompt(routes, "訊息"))

    def test_reset_restores_defaults(self):
        import argparse
        from ccb.cli import _cmd_route
        args = argparse.Namespace(action="reset", value="")
        self.assertEqual(_cmd_route(self.project, args), 0)
        routes = self.project.config["routes"]
        self.assertIn("local", routes, "還原後要有 local → Qwen")
        self.assertEqual(routes["local"]["backend"], "qwen")
        self.assertTrue(routes["find_files"]["description"])
        self.assertTrue(routes["find_files"]["keywords"])
        self.assertIn("bias_models", self.project.config)

    def test_reset_keeps_other_settings(self):
        import argparse
        from ccb.cli import _cmd_route
        self.project.update_config({"qwen_max_tokens": 999})
        _cmd_route(self.project, argparse.Namespace(action="reset", value=""))
        self.assertEqual(self.project.config["qwen_max_tokens"], 999)


class StaleBuildWarningTest(unittest.TestCase):
    """Python 只在啟動時讀一次 .py。跑到一半改原始碼對這個行程毫無影響，
    但使用者看不出來，會以為「你說修好的東西沒生效」——實際發生過兩次。
    """

    def test_no_warning_when_source_is_untouched(self):
        root = Path(tempfile.mkdtemp(prefix="ccb-stale-"))
        (root / ".ai-shared").mkdir()
        ctl = TuiController(Project(root))
        self.assertFalse([l for l in ctl.startup_info() if "重開 ccb" in l])

    def test_warns_when_a_source_file_is_newer_than_the_process(self):
        import os
        import time as _time
        from ccb import util
        root = Path(tempfile.mkdtemp(prefix="ccb-stale2-"))
        (root / ".ai-shared").mkdir()
        ctl = TuiController(Project(root))
        target = Path(util.__file__)
        original = target.stat().st_mtime
        future = _time.time() + 120
        os.utime(target, (future, future))
        try:
            warned = [l for l in ctl.startup_info() if "重開 ccb" in l]
            self.assertTrue(warned, "原始碼比行程新時要提醒重開")
        finally:
            os.utime(target, (original, original))


class SettingsOverlayTest(unittest.TestCase):
    """TUI 的設定浮層：沒有滑鼠可點的按鈕，這就是「設定」的入口。"""

    def setUp(self):
        root = Path(tempfile.mkdtemp(prefix="ccb-setovl-"))
        (root / ".ai-shared").mkdir()
        self.ctl = TuiController(Project(root))

    def test_items_cover_every_adjustable_setting(self):
        keys = [i["key"] for i in self.ctl.settings_items()]
        for expected in ("prompt_profile", "route_bias", "router_backend",
                         "qwen_model_variant",
                         "qwen_tools", "qwen_writable_workers",
                         "qwen_mcp_enabled",
                         "qwen_permission", "qwen_web_access",
                         "qwen_allow_network",
                         "claude_permission", "codex_sandbox", "tui_mouse"):
            self.assertIn(expected, keys)

    def test_values_are_human_readable(self):
        shown = {i["key"]: i["shown"] for i in self.ctl.settings_items()}
        self.assertEqual(shown["prompt_profile"], "（無）")
        self.assertIn("照路由表", shown["route_bias"])
        self.assertIn("原始 BF16", shown["qwen_model_variant"])
        self.assertIn("最多 2 個", shown["qwen_writable_workers"])
        self.assertIn("預設", shown["qwen_mcp_enabled"])
        self.assertIn("點開思考", shown["tui_mouse"])

    def test_cycle_advances_and_persists(self):
        self.ctl.cycle_setting("route_bias")
        self.assertEqual(self.ctl.project.config["route_bias"], "local")
        self.ctl.cycle_setting("route_bias")
        self.assertEqual(self.ctl.project.config["route_bias"], "quality")

    def test_cycle_wraps_around(self):
        for _ in range(4):
            self.ctl.cycle_setting("route_bias")
        self.assertEqual(self.ctl.project.config["route_bias"], "balanced")

    def test_cycle_writable_workers_persists_feature_gate(self):
        self.assertTrue(self.ctl.project.config["qwen_writable_workers"])
        self.ctl.cycle_setting("qwen_writable_workers")
        self.assertFalse(self.ctl.project.config["qwen_writable_workers"])

    def test_cycle_model_variant_uses_mlx_bit_names(self):
        # 路徑一律指向暫存目錄：這個測項驗證的是「找不到就標註」的邏輯，
        # 不該因為這台機器剛好轉出了某個權重就時綠時紅。
        missing = Path(self.ctl.project.root) / "no-such-weights"
        self.ctl.project.update_config({"qwen_mlx_8bit_path": str(missing)})
        self.assertEqual(self.ctl.project.config["qwen_model_variant"], "original")
        self.ctl.cycle_setting("qwen_model_variant")
        self.assertEqual(self.ctl.project.config["qwen_model_variant"], "mlx_8bit")
        shown = {item["key"]: item["shown"] for item in self.ctl.settings_items()}
        self.assertIn("尚未找到模型目錄", shown["qwen_model_variant"])
        self.ctl.cycle_setting("qwen_model_variant")
        self.assertEqual(self.ctl.project.config["qwen_model_variant"], "mlx_6bit")

    def test_present_weight_directory_is_not_flagged_as_missing(self):
        """目錄真的在的時候不能還標「尚未找到」——這是使用者最容易誤判的一格。"""
        present = Path(self.ctl.project.root) / "weights-here"
        present.mkdir()
        self.ctl.project.update_config({"qwen_model_variant": "mlx_6bit",
                                        "qwen_mlx_6bit_path": str(present)})
        shown = {item["key"]: item["shown"] for item in self.ctl.settings_items()}
        self.assertNotIn("尚未找到模型目錄", shown["qwen_model_variant"])

    def test_cycle_to_flash_next_tightens_context_budget(self):
        """切到 Flash-Next 一定要一併收緊每一項預算，否則會 Metal OOM 到重開機。"""
        from ccb.config import variant_settings
        for _ in range(3):
            self.ctl.cycle_setting("qwen_model_variant")
        cfg = self.ctl.project.config
        self.assertEqual(cfg["qwen_model_variant"], "flash_next")
        for key, expected in variant_settings("flash_next").items():
            with self.subTest(key=key):
                self.assertEqual(cfg[key], expected)
        notices = "\n".join(self.ctl.notices)
        self.assertIn("預算", notices, f"沒告知預算被改：{self.ctl.notices}")
        self.assertIn("工具", notices, f"沒告知工具被關：{self.ctl.notices}")
        self.assertIn("OOM", notices, f"沒說明後果：{self.ctl.notices}")

    def test_switching_between_two_limited_variants_leaves_nothing_stale(self):
        """換版本要換掉**整組**預算，不是只蓋掉新版本剛好也宣告的那幾個。

        2026-08-30 的真實災情：使用者從 flash_next 切到 flash_next_reap，
        flash_next 的 qwen_max_tokens=1024 原封不動留著（REAP 沒宣告這個鍵）。
        設定面板顯示 REAP 的預算，送出去的卻是完整版的生成上限；開著思考的回合
        1,024 tokens 全花在思考上、答案 0 字元，續寫接在空開頭後面自我矛盾。
        """
        from ccb.config import variant_settings
        self.ctl.apply_choice("qwen", "flash_next")
        self.assertEqual(self.ctl.project.config["qwen_max_tokens"], 1024)

        self.ctl.apply_choice("qwen", "flash_next_reap")
        cfg = self.ctl.project.config
        self.assertEqual(cfg["qwen_model_variant"], "flash_next_reap")
        self.assertNotEqual(cfg["qwen_max_tokens"], 1024,
                            "上一個版本的單輪生成上限還留在設定裡")
        for key, expected in variant_settings("flash_next_reap").items():
            with self.subTest(key=key):
                self.assertEqual(cfg[key], expected)

    def test_switching_back_to_27b_restores_default_budgets(self):
        """切回沒有上限的版本要拿回預設值，不是留著上一顆的枷鎖。"""
        from ccb.config import DEFAULTS, VARIANT_LIMIT_KEYS
        self.ctl.apply_choice("qwen", "flash_next")
        self.assertEqual(self.ctl.project.config["context_window_tokens"], 6000)

        self.ctl.apply_choice("qwen", "original")
        cfg = self.ctl.project.config
        for key in VARIANT_LIMIT_KEYS:
            with self.subTest(key=key):
                self.assertEqual(cfg[key], DEFAULTS[key])
        self.assertIn("預設值", "\n".join(self.ctl.notices),
                      f"還原了卻沒講：{self.ctl.notices}")

    def test_switch_notice_numbers_follow_the_selected_variant(self):
        """告知的數字必須屬於剛選的那顆，不能是寫死的另一顆的數字。"""
        self.ctl.apply_choice("qwen", "flash_next_reap")
        notices = "\n".join(self.ctl.notices)
        self.assertIn("68.5", notices, f"沒講 REAP 自己的常駐量：{notices}")
        # 比對 "96.2" 而不是 "96"：後者會被 "4,096" 這種生成上限誤中。
        self.assertNotIn("96.2", notices, f"講的是完整版的數字：{notices}")
        self.assertNotIn("工具與可寫 worker 關閉", notices,
                         f"REAP 的工具是開著的：{notices}")

    def test_non_variant_setting_does_not_touch_budgets(self):
        """只有換版本才動預算——別的設定順手重設預算會靜默毀掉使用者的調整。"""
        self.ctl.apply_choice("qwen", "flash_next")
        before = dict(self.ctl.project.config)
        self.ctl.cycle_setting("qwen_permission")
        after = self.ctl.project.config
        from ccb.config import VARIANT_LIMIT_KEYS
        for key in VARIANT_LIMIT_KEYS:
            with self.subTest(key=key):
                self.assertEqual(after[key], before[key])

    def test_model_menu_lists_every_variant(self):
        """Ctrl+P 要能選到每一個權重版本——只顯示目前這個等於把選單變成唯讀。"""
        from ccb.chat.backends import MODEL_VARIANTS
        picks = [c["model"] for c in self.ctl.model_choices()
                 if c["mode"] == "qwen"]
        self.assertEqual(set(picks), set(MODEL_VARIANTS), picks)

    def test_model_menu_marks_exactly_the_current_variant(self):
        self.ctl.project.update_config({"qwen_model_variant": "mlx_6bit"})
        marked = [c["label"] for c in self.ctl.model_choices()
                  if c["mode"] == "qwen" and c["label"].startswith("●")]
        self.assertEqual(len(marked), 1, marked)
        self.assertIn("6-bit", marked[0])

    def test_menu_flags_a_variant_whose_weights_are_missing(self):
        """選了才發現起不來很難查，清單上就要標。"""
        missing = Path(self.ctl.project.root) / "not-downloaded"
        self.ctl.project.update_config({"qwen_flash_next_path": str(missing)})
        label = next(c["label"] for c in self.ctl.model_choices()
                     if c["model"] == "flash_next")
        self.assertIn("尚未下載", label)

    def test_choosing_a_variant_from_the_menu_switches_weights(self):
        """從 Ctrl+P 選版本要跟設定浮層走同一條路，含上下文上限。"""
        self.ctl.project.update_config({"context_window_tokens": 120000})
        self.ctl.apply_choice("qwen", "flash_next")
        cfg = self.ctl.project.config
        self.assertEqual(cfg["qwen_model_variant"], "flash_next")
        self.assertEqual(cfg["context_window_tokens"], 6000)
        self.assertEqual(cfg["qwen_final_max_tokens"], 2048)
        self.assertEqual(self.ctl.mode, "qwen")
        self.assertEqual(self.ctl.model, "",
                         "權重版本不該被當成模型名稱塞進 self.model")

    def test_choosing_a_cloud_model_still_sets_model_name(self):
        """qwen 的特例不能影響 Claude／Codex 原本的行為。"""
        self.ctl.apply_choice("codex", "gpt-5")
        self.assertEqual((self.ctl.mode, self.ctl.model), ("codex", "gpt-5"))

    def test_cycling_back_to_27b_leaves_budget_alone(self):
        """只有會撞牆的版本才動預算；切回 27B 不能偷偷改使用者的設定。"""
        self.ctl.project.update_config({"context_window_tokens": 120000})
        self.ctl.cycle_setting("qwen_model_variant")       # → mlx_8bit
        self.assertEqual(self.ctl.project.config["context_window_tokens"], 120000)

    def test_cycle_updates_live_controller_state_too(self):
        """權限/沙箱/滑鼠是 controller 的即時狀態，不能只寫設定檔。"""
        self.ctl.cycle_setting("qwen_permission")
        self.assertEqual(self.ctl.qwen_permission,
                         self.ctl.project.config["qwen_permission"])
        before = self.ctl.mouse_enabled
        self.ctl.cycle_setting("tui_mouse")
        self.assertNotEqual(self.ctl.mouse_enabled, before)
        self.assertIn("mouse", [k for k, _ in self.ctl.take_view_requests()],
                      "切換滑鼠要通知檢視層去改終端機設定")

    def test_cycle_prompt_profile_goes_through_builtins(self):
        self.ctl.cycle_setting("prompt_profile")
        self.assertTrue(prompts.active_name(self.ctl.project),
                        "從「無」切下去應該選到第一個可用的取向")

    def test_unknown_key_is_ignored(self):
        self.ctl.cycle_setting("不存在的設定")   # 不得拋例外
        self.assertEqual(self.ctl.take_notices(), [])

    def test_settings_command_opens_overlay(self):
        for alias in ("/settings", "/set", "/config"):
            self.ctl.handle_input(alias)
            kinds = [(k, v) for k, v in self.ctl.take_view_requests()]
            self.assertIn(("overlay", "settings"), kinds, alias)

    def test_startup_screen_offers_settings(self):
        labels = [c["label"] for c in self.ctl.startup_choices()]
        self.assertTrue(any("調整設定" in l for l in labels),
                        "啟動畫面要有進入設定的入口")


if __name__ == "__main__":
    unittest.main()
