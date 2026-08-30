"""思考強度（claude / codex / qwen）：白名單、指令組裝、三邊介面。

不呼叫任何真實 CLI 或模型——claude/codex 一律換成 stub。
"""

import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import ccb.chat.backends as backends
import ccb.chat.server as server_mod
from ccb import config
from ccb.chat.commands import dispatch
from ccb.config import Project
import ccb.chat.engine as engine_mod
import ccb.launcher as launcher
from tests.fake_backend import make_fake
from tests.fake_cli import make_cli, read_argv
from tests.test_backends import claude_events, codex_events
from tests.test_controller import make_controller, wait_idle


class EffortValueTest(unittest.TestCase):
    def test_defaults_mean_do_not_interfere(self):
        self.assertEqual(config.DEFAULTS["claude_effort"], "")
        self.assertEqual(config.DEFAULTS["codex_effort"], "")
        self.assertEqual(config.effort_options({}),
                         {"claude_effort": "", "codex_effort": ""})

    def test_unknown_value_falls_back_to_backend_default(self):
        # 設定檔被手改成模型不認得的值時，退回預設而不是把它塞進 argv
        cfg = {"claude_effort": "ultra", "codex_effort": "MAX",
               "qwen_reasoning_effort": "high"}
        self.assertEqual(config.effort_value(cfg, "claude"), "")
        self.assertEqual(config.effort_value(cfg, "codex"), "")
        self.assertEqual(config.effort_value(cfg, "qwen"), "low")

    def test_case_and_whitespace_are_normalised(self):
        self.assertEqual(
            config.effort_value({"claude_effort": " High "}, "claude"), "high")

    def test_empty_is_first_so_cycling_returns_to_it(self):
        # 設定浮層是「循環到下一個」，空字串不在清單裡就再也回不到「不指定」
        self.assertEqual(config.CLAUDE_EFFORTS[0], "")
        self.assertEqual(config.CODEX_EFFORTS[0], "")
        self.assertNotIn("", config.QWEN_EFFORTS)   # 模板沒有「不指定」

    def test_qwen_levels_match_the_chat_template(self):
        # 模板只認這三個，其他值會 raise_exception
        self.assertEqual(set(config.QWEN_EFFORTS), {"low", "medium", "xhigh"})


class EffortArgvTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ccb-eff-"))
        self._orig = (backends.find_claude, backends.find_codex)

    def tearDown(self):
        backends.find_claude, backends.find_codex = self._orig

    def _claude_argv(self, options):
        cli = make_cli(self.tmp, claude_events("嗨"))
        backends.find_claude = lambda: str(cli)
        backends.ClaudeBackend().run("問", None, None, ".", options,
                                     lambda *_: None)
        return read_argv(cli)

    def _codex_argv(self, options, session_id=None):
        cli = make_cli(self.tmp, codex_events("嗨"))
        backends.find_codex = lambda: str(cli)
        backends.CodexBackend().run("問", None, session_id, ".", options,
                                    lambda *_: None)
        return read_argv(cli)

    def test_claude_effort_flag(self):
        argv = self._claude_argv({"claude_effort": "high"})
        self.assertEqual(argv[argv.index("--effort") + 1], "high")

    def test_claude_without_effort_keeps_old_command(self):
        self.assertNotIn("--effort", self._claude_argv({}))
        self.assertNotIn("--effort", self._claude_argv({"claude_effort": ""}))

    def test_claude_rejects_value_outside_the_list(self):
        self.assertNotIn("--effort", self._claude_argv({"claude_effort": "ultra"}))

    def test_codex_effort_override(self):
        argv = self._codex_argv({"codex_effort": "xhigh"})
        self.assertEqual(argv[argv.index("-c") + 1],
                         'model_reasoning_effort="xhigh"')

    def test_codex_effort_precedes_resume_subcommand(self):
        # clap 的父層旗標規則：全域選項放在 resume 之後會被當成子指令的參數
        argv = self._codex_argv({"codex_effort": "low"}, session_id="tid-1")
        self.assertLess(argv.index("-c"), argv.index("resume"))

    def test_codex_without_effort_keeps_old_command(self):
        self.assertNotIn("-c", self._codex_argv({}))

    def test_each_backend_reads_only_its_own_key(self):
        self.assertNotIn("--effort", self._claude_argv({"codex_effort": "high"}))
        self.assertNotIn("-c", self._codex_argv({"claude_effort": "high"}))


class EffortSurfacesTest(unittest.TestCase):
    def setUp(self):
        self.ctl = make_controller({})

    def _row(self, key):
        return next(i for i in self.ctl.settings_items() if i["key"] == key)

    def test_all_three_rows_are_in_the_settings_overlay(self):
        keys = [i["key"] for i in self.ctl.settings_items()]
        for key in ("claude_effort", "codex_effort", "qwen_reasoning_effort"):
            self.assertIn(key, keys)
        # 三列並排時不寫後端名稱就看不出是誰的
        self.assertTrue(self._row("qwen_reasoning_effort")["label"]
                        .startswith("Qwen"))

    def test_cycling_a_full_round_returns_to_unspecified(self):
        row = self._row("claude_effort")
        for _ in range(len(row["options"])):
            self.ctl.cycle_setting("claude_effort")
        self.assertEqual(self.ctl.project.config.get("claude_effort"), "")

    def test_cycle_persists_and_is_announced(self):
        self.ctl.cycle_setting("codex_effort")
        self.assertEqual(self.ctl.project.config.get("codex_effort"), "minimal")
        self.assertTrue(any("Codex 思考強度" in n for n in self.ctl.notices))

    def test_effort_command_without_argument_opens_the_info_overlay(self):
        # 提示列一次只看得到最後一行，這份清單有十幾行
        dispatch(self.ctl, "/effort")
        kinds = self.ctl.take_view_requests()
        self.assertEqual([k for k, _ in kinds], ["info"])
        text = "\n".join(kinds[0][1])
        for backend in ("claude", "codex", "qwen"):
            self.assertIn(backend, text)
        self.assertEqual(self.ctl.project.config.get("claude_effort"), "")

    def test_effort_listing_states_value_dispatch_and_choices(self):
        # 只寫「high」的話，看不出它到底會不會被送出去
        self.ctl.project.update_config({"claude_effort": "high",
                                        "codex_effort": "low"})
        text = "\n".join(self.ctl.effort_lines())
        self.assertIn("目前：high", text)
        self.assertIn("claude --effort high", text)
        self.assertIn('model_reasoning_effort="low"', text)
        self.assertIn("可填：", text)

    def test_effort_listing_spells_out_what_unset_means(self):
        text = "\n".join(self.ctl.effort_lines())
        self.assertIn("不帶 --effort", text)
        self.assertIn("~/.codex/config.toml", text)

    def test_effort_listing_warns_when_qwen_thinking_is_off(self):
        self.ctl.project.update_config({"qwen_enable_thinking": False})
        self.assertIn("不會送出", "\n".join(self.ctl.effort_lines()))
        self.ctl.project.update_config({"qwen_enable_thinking": True})
        self.assertNotIn("不會送出", "\n".join(self.ctl.effort_lines()))

    def test_settings_row_states_what_gets_sent(self):
        self.ctl.project.update_config({"codex_effort": "high"})
        row = self._row("codex_effort")
        self.assertIn("model_reasoning_effort=high", row["shown"])

    def test_effort_command_applies_to_the_current_backend(self):
        self.ctl.mode = "claude"
        dispatch(self.ctl, "/effort high")
        self.assertEqual(self.ctl.project.config.get("claude_effort"), "high")

    def test_effort_command_with_explicit_backend(self):
        self.ctl.mode = "claude"
        dispatch(self.ctl, "/effort qwen xhigh")
        self.assertEqual(self.ctl.project.config.get("qwen_reasoning_effort"),
                         "xhigh")
        self.assertEqual(self.ctl.project.config.get("claude_effort"), "")

    def test_effort_command_needs_a_backend_in_auto_mode(self):
        self.ctl.mode = "auto"
        dispatch(self.ctl, "/effort high")
        self.assertEqual(self.ctl.project.config.get("claude_effort"), "")
        self.assertTrue(any("指定後端" in n for n in self.ctl.notices))

    def test_effort_command_rejects_unknown_level(self):
        self.ctl.mode = "codex"
        dispatch(self.ctl, "/effort ultra")
        self.assertEqual(self.ctl.project.config.get("codex_effort"), "")
        self.assertTrue(any("只能是" in n for n in self.ctl.notices))

    def test_effort_command_can_clear_back_to_cli_default(self):
        self.ctl.mode = "claude"
        dispatch(self.ctl, "/effort high")
        dispatch(self.ctl, "/effort default")
        self.assertEqual(self.ctl.project.config.get("claude_effort"), "")

    def test_status_bar_always_states_the_current_level(self):
        # 「現在是多少」跟「有沒有設」一樣重要；空著會讓人以為沒有這個旋鈕
        self.ctl.mode = "claude"
        self.assertEqual(self.ctl.status_effort(), "預設")
        self.ctl.project.update_config({"claude_effort": "low"})
        self.assertEqual(self.ctl.status_effort(), "low")
        self.assertEqual(self.ctl.snapshot()["effort"], "low")

    def test_status_bar_marks_qwen_level_as_not_sent_while_thinking_is_off(self):
        # 沒開思考模式時那個值不會送給模型，只寫 low 會讓人以為調了有生效
        self.ctl.mode = "qwen"
        self.ctl.project.update_config({"qwen_enable_thinking": False})
        self.assertEqual(self.ctl.status_effort(), "low·未開思考")
        self.ctl.project.update_config({"qwen_enable_thinking": True})
        self.assertEqual(self.ctl.status_effort(), "low")

    def test_status_bar_lists_all_three_in_auto_mode(self):
        # auto 還不知道會走哪個後端，寫一個就是猜
        self.ctl.mode = "auto"
        shown = self.ctl.status_effort()
        for backend in ("claude", "codex", "qwen"):
            self.assertIn(backend, shown)

    def test_stats_line_renders_the_brain_tag(self):
        from ccb.chat.tui import build_stats_line
        self.ctl.mode = "claude"
        self.ctl.project.update_config({"claude_effort": "max"})
        self.assertIn("🧠 max", build_stats_line(self.ctl.snapshot()))

    def test_status_command_lists_all_three(self):
        line = next(x for x in self.ctl.status_lines() if x.startswith("思考強度"))
        for backend in ("claude", "codex", "qwen"):
            self.assertIn(backend, line)

    def test_startup_line_shows_the_current_level(self):
        self.ctl.mode = "codex"
        self.ctl.project.update_config({"codex_effort": "high"})
        self.assertTrue(any("強度" in line for line in self.ctl.startup_info()))


class EffortReachesTheTurnTest(unittest.TestCase):
    """設定改了、指令也組得出來，但中間那段沒接上的話一樣沒生效。"""

    def test_controller_puts_both_levels_into_turn_options(self):
        fake = make_fake("嗨")
        ctl = make_controller({"claude": fake, "codex": fake, "qwen": fake})
        ctl.project.update_config({"claude_effort": "max",
                                   "codex_effort": "minimal"})
        ctl.mode = "claude"
        ctl.submit("你好")
        wait_idle(ctl)
        options = fake.last_call["options"]
        self.assertEqual(options["claude_effort"], "max")
        self.assertEqual(options["codex_effort"], "minimal")

    def test_web_send_uses_server_side_config_not_the_browser(self):
        tmp = Path(tempfile.mkdtemp(prefix="ccb-eff-send-"))
        (tmp / ".ai-shared").mkdir()
        fake = make_fake("嗨")
        engine_mod.BACKEND_CLASSES = {"claude": fake, "codex": fake,
                                      "qwen": fake}
        hub = server_mod.ChatServer(Project(tmp))
        hub.update_settings({"claude_effort": "high"})
        hub.send("你好", "claude", "", {"permission": "default"})
        deadline = time.time() + 5
        while hub.busy and time.time() < deadline:
            time.sleep(0.02)
        self.assertEqual(fake.last_call["options"]["claude_effort"], "high")


class EffortNativeLaunchTest(unittest.TestCase):
    """`ccb claude` / `ccb codex` 這條原生切換流用的是同一份設定。"""

    def setUp(self):
        tmp = Path(tempfile.mkdtemp(prefix="ccb-eff-launch-"))
        (tmp / ".ai-shared").mkdir()
        self.project = Project(tmp)
        self.calls = []
        self._orig = (launcher.find_claude, launcher.find_codex,
                      launcher.subprocess.call, launcher.run_sync,
                      launcher._inside_ai_cli)
        launcher.find_claude = lambda: "/bin/true"
        launcher.find_codex = lambda: "/bin/true"
        launcher.run_sync = lambda *a, **k: {}
        launcher._inside_ai_cli = lambda: None
        launcher.subprocess.call = lambda cmd, cwd=None: self.calls.append(cmd) or 0

    def tearDown(self):
        (launcher.find_claude, launcher.find_codex, launcher.subprocess.call,
         launcher.run_sync, launcher._inside_ai_cli) = self._orig

    def test_claude_launch_carries_the_level(self):
        self.project.update_config({"claude_effort": "xhigh"})
        launcher.launch(self.project, "claude", None, [])
        self.assertIn("--effort", self.calls[0])
        self.assertEqual(self.calls[0][self.calls[0].index("--effort") + 1],
                         "xhigh")

    def test_codex_launch_carries_the_level(self):
        self.project.update_config({"codex_effort": "medium"})
        launcher.launch(self.project, "codex", None, [])
        self.assertIn('model_reasoning_effort="medium"', self.calls[0])

    def test_unset_level_keeps_the_bare_command(self):
        launcher.launch(self.project, "claude", None, [])
        self.assertEqual(self.calls[0], ["/bin/true"])


class EffortWebSettingsTest(unittest.TestCase):
    def setUp(self):
        tmp = Path(tempfile.mkdtemp(prefix="ccb-eff-web-"))
        (tmp / ".ai-shared").mkdir()
        self.hub = server_mod.ChatServer(Project(tmp))

    def test_accepts_a_valid_level(self):
        ok, _ = self.hub.update_settings({"claude_effort": "xhigh"})
        self.assertTrue(ok)
        self.assertEqual(self.hub.settings()["claude_effort"], "xhigh")

    def test_accepts_clearing_the_level(self):
        self.hub.update_settings({"codex_effort": "high"})
        ok, _ = self.hub.update_settings({"codex_effort": ""})
        self.assertTrue(ok)
        self.assertEqual(self.hub.settings()["codex_effort"], "")

    def test_state_exposes_current_levels_for_the_composer(self):
        # 輸入列的 🧠 要在開頁時就顯示目前值，所以 /api/state 得帶著它
        self.hub.update_settings({"claude_effort": "high"})
        state = self.hub.state()
        self.assertEqual(state["default_effort"]["claude"], "high")
        self.assertEqual(state["default_effort"]["qwen"], "low")
        self.assertIn("qwen_thinking", state)

    def test_rejects_an_unknown_level(self):
        ok, message = self.hub.update_settings({"claude_effort": "ultra"})
        self.assertFalse(ok)
        self.assertIn("不指定", message)
        self.assertEqual(self.hub.settings()["claude_effort"], "")


if __name__ == "__main__":
    unittest.main()
