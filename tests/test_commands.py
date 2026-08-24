"""commands.py（斜線指令）測試：註冊表、dispatch、以及這次修的「後端選擇會悄悄
退回 auto」bug（/qwen 之後重開 ccb 應該還是 Qwen，而不是使用者以為在跟 Qwen
講話結果其實是 Claude 在回）。

一律用 tests/fake_backend.py 的假後端，絕不啟動真的 claude/codex/qwen 行程；
/copy 一律 monkeypatch 掉剪貼簿指令，絕不觸碰使用者真實剪貼簿。
"""

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import ccb.chat.commands as commands_mod
import ccb.chat.engine as engine_mod
from ccb.chat.controller import TuiController
from ccb.config import Project
from tests.fake_backend import make_fake


def make_controller(backends=None, classify_result=None):
    """建一個指向全新暫存專案的 TuiController，backends 預設含三個後端的假實作。"""
    tmp = Path(tempfile.mkdtemp(prefix="ccb-cmd-"))
    (tmp / ".ai-shared").mkdir()
    if backends is None:
        backends = {"claude": make_fake(), "codex": make_fake(), "qwen": make_fake()}
    engine_mod.BACKEND_CLASSES = backends
    if classify_result is not None:
        engine_mod.classify = lambda project, text: classify_result
    return TuiController(Project(tmp))


def wait_idle(ctl, timeout=5):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not ctl.busy:
            return
        time.sleep(0.02)
    raise TimeoutError


# ------------------------------------------------------------------ 1. 註冊表

class CommandRegistryTest(unittest.TestCase):
    """help/補全/錯字建議三件事共用同一份 COMMANDS，這裡驗證那份真相是自洽的。"""

    def test_all_names_start_with_slash(self):
        for cmd in commands_mod.COMMANDS:
            self.assertTrue(cmd.name.startswith("/"), cmd.name)

    def test_aliases_do_not_collide_with_other_formal_names(self):
        """別名撞到別的指令的正式名稱會讓 dispatch 靜默改路由，必須擋在測試裡。"""
        formal_names = {cmd.name for cmd in commands_mod.COMMANDS}
        for cmd in commands_mod.COMMANDS:
            for alias in cmd.aliases:
                others = formal_names - {cmd.name}
                self.assertNotIn(alias, others,
                                 f"{alias} 是 {cmd.name} 的別名，卻與別的指令正式名稱撞了")

    def test_find_matches_formal_name_and_alias_case_insensitively(self):
        self.assertIs(commands_mod.find("/qwen"), commands_mod.find("/QWEN"))
        self.assertIsNotNone(commands_mod.find("/qwen"))
        # /retry 是 /again 的別名
        self.assertIs(commands_mod.find("/retry"), commands_mod.find("/again"))
        self.assertIs(commands_mod.find("/RETRY"), commands_mod.find("/again"))
        self.assertIsNone(commands_mod.find("/沒有這個指令"))

    def test_suggest_prefix_matches_by_name_or_alias_and_dedups(self):
        """suggest 回傳 Suggestion(name, command)：name 是實際比對到的字串（可能是
        別名，例如 /new 會因為別名 /clear 被 suggest("/c") 選中），所以「都以 /c
        開頭」要驗證的是 Suggestion.name，不是底下 command.name。"""
        results = commands_mod.suggest("/c")
        self.assertTrue(results)
        for sug in results:
            self.assertTrue(sug.name.startswith("/c"), sug.name)
        # 去重：同一個指令（以正式名稱識別）不應該出現兩次
        formal = [sug.command.name for sug in results]
        self.assertEqual(len(formal), len(set(formal)))

    def test_did_you_mean_typo_correction(self):
        self.assertEqual(commands_mod.did_you_mean("/compat"), "/compact")

    def test_did_you_mean_no_match_returns_empty(self):
        self.assertEqual(commands_mod.did_you_mean("/xyzxyzxyz完全不像"), "")

    def test_help_lines_cover_every_command(self):
        lines = "\n".join(commands_mod.help_lines())
        for cmd in commands_mod.COMMANDS:
            self.assertIn(cmd.name, lines, f"{cmd.name} 沒有出現在 /help 輸出裡")


# ------------------------------------------------------------------ 2. dispatch

class DispatchTest(unittest.TestCase):
    def test_unknown_command_notifies_without_raising(self):
        ctl = make_controller()
        ctl.handle_input("/沒有這個指令")   # 不應該拋例外
        self.assertTrue(any("未知指令" in n for n in ctl.notices))

    def test_unknown_command_offers_did_you_mean_hint(self):
        ctl = make_controller()
        ctl.handle_input("/compat")
        joined = "\n".join(ctl.notices)
        self.assertIn("/compact", joined)

    def test_dispatch_with_arg_updates_conversation_title(self):
        ctl = make_controller()
        ctl.handle_input("/title 新標題")
        self.assertEqual(ctl.conv.title, "新標題")
        # 真的寫到磁碟，不是只改了記憶體
        data = json.loads((ctl.chat_dir / f"{ctl.conv.id}.json").read_text(encoding="utf-8"))
        self.assertEqual(data["title"], "新標題")


class ContinueTaskCommandTest(unittest.TestCase):
    @staticmethod
    def checkpoint():
        from ccb.agent.checkpoint import build_checkpoint
        from ccb.agent.completion import CompletionContract, ToolEvent
        return build_checkpoint(
            "請修正 secret-file.py", CompletionContract(
                require_mutation=True, require_tests=True),
            [ToolEvent(1, "edit_file", True,
                       path="/private/secret-file.py", changed=True)], [])

    def test_continue_without_checkpoint_reports_no_task(self):
        ctl = make_controller()
        ctl.handle_input("/continue")
        self.assertFalse(ctl.busy)
        self.assertTrue(any("沒有可續跑" in note for note in ctl.notices))

    def test_continue_switches_to_qwen_and_passes_checkpoint(self):
        qwen = make_fake(reply="繼續完成")
        ctl = make_controller({"claude": make_fake(), "codex": make_fake(),
                               "qwen": qwen})
        ctl.conv.set_qwen_checkpoint(self.checkpoint())
        ctl.conv.save()
        ctl.handle_input("/continue")
        wait_idle(ctl)
        self.assertEqual(ctl.mode, "qwen")
        cfg = qwen.last_call["options"]["qwen"]
        self.assertTrue(cfg["resume_requested"])
        self.assertEqual(cfg["resume_checkpoint"]["version"], 1)

    def test_status_shows_missing_effects_but_not_raw_paths(self):
        ctl = make_controller()
        ctl.conv.set_qwen_checkpoint(self.checkpoint())
        shown = "\n".join(ctl.status_lines())
        self.assertIn("/continue", shown)
        self.assertIn("測試", shown)
        self.assertNotIn("/private/secret-file.py", shown)


# ------------------------------------------------------------------ 3. 後端選擇持久化（本次的 bug）

class BackendPersistenceTest(unittest.TestCase):
    """這批是這次要修的 bug 的迴歸測試：舊行為是每次啟動 TuiController 都把
    mode 寫死成 "auto"，使用者切了 /qwen、重開 ccb 之後卻悄悄變回 Claude。"""

    def test_qwen_command_persists_ui_choice_to_disk(self):
        ctl = make_controller()
        ctl.handle_input("/qwen")
        self.assertEqual(ctl.conv.ui["mode"], "qwen")
        path = ctl.chat_dir / f"{ctl.conv.id}.json"
        self.assertTrue(path.is_file())
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(data["ui"]["mode"], "qwen")

    def test_restarting_controller_keeps_qwen_mode(self):
        """核心回歸測試：重新 new 一個 TuiController（模擬重開 ccb），
        mode 必須還是 qwen，不能悄悄退回 auto。"""
        tmp = Path(tempfile.mkdtemp(prefix="ccb-cmd-"))
        (tmp / ".ai-shared").mkdir()
        engine_mod.BACKEND_CLASSES = {"claude": make_fake(), "codex": make_fake(),
                                      "qwen": make_fake()}
        project = Project(tmp)

        ctl1 = TuiController(project)
        ctl1.handle_input("/qwen")
        self.assertEqual(ctl1.mode, "qwen")

        ctl2 = TuiController(Project(tmp))   # 全新的 controller，模擬重開程式
        self.assertEqual(ctl2.mode, "qwen")
        self.assertEqual(ctl2.conv.id, ctl1.conv.id)   # 接續同一個對話

    def test_new_conversation_keeps_current_backend_not_auto(self):
        ctl = make_controller()
        ctl.handle_input("/qwen")
        ctl.handle_input("/new")
        self.assertEqual(ctl.mode, "qwen")
        self.assertEqual(ctl.conv.ui.get("mode"), "qwen")   # 新對話也記住了

    def test_select_conversation_restores_that_conversations_own_backend(self):
        """每個對話各自記住自己的後端：切走再切回來，各自的選擇不能互相污染。"""
        ctl = make_controller()
        ctl.handle_input("/qwen")
        first_id = ctl.conv.id
        ctl.handle_input("/new")
        ctl.handle_input("/codex")
        second_id = ctl.conv.id
        self.assertNotEqual(first_id, second_id)

        self.assertTrue(ctl.select_conversation(first_id))
        self.assertEqual(ctl.mode, "qwen")
        self.assertTrue(ctl.select_conversation(second_id))
        self.assertEqual(ctl.mode, "codex")


# ------------------------------------------------------------------ 4. /rewind 與 /again

class RewindAgainTest(unittest.TestCase):
    def test_pop_last_exchange_removes_pair_and_returns_original_text(self):
        ctl = make_controller()
        ctl.conv.add_user("問題A")
        ctl.conv.add_assistant("claude", None, "回答A", True)
        text = ctl.pop_last_exchange()
        self.assertEqual(text, "問題A")
        self.assertEqual(ctl.conv.messages, [])

    def test_pop_last_exchange_clamps_watermark_to_new_message_count(self):
        """水位線超過新的訊息數會讓下一次交接算出負的缺口，必須夾住。"""
        ctl = make_controller()
        ctl.conv.add_user("問題A"); ctl.conv.add_assistant("claude", None, "回答A", True)
        ctl.conv.add_user("問題B"); ctl.conv.add_assistant("claude", None, "回答B", True)
        ctl.conv.backends["claude"]["seen"] = 4   # 全部看過
        ctl.pop_last_exchange()
        self.assertEqual(len(ctl.conv.messages), 2)
        self.assertEqual(ctl.conv.backends["claude"]["seen"], 2)   # 不超過新訊息數

    def test_pop_last_exchange_zero_watermark_stays_zero(self):
        ctl = make_controller()
        ctl.conv.add_user("問題A"); ctl.conv.add_assistant("claude", None, "回答A", True)
        ctl.conv.backends["codex"]["seen"] = 0
        ctl.pop_last_exchange()
        self.assertEqual(ctl.conv.backends["codex"]["seen"], 0)

    def test_pop_last_exchange_rejects_when_busy(self):
        ctl = make_controller({"claude": make_fake(reply="慢", delay=0.5),
                               "codex": make_fake(), "qwen": make_fake()})
        ctl.mode = "claude"
        ctl.submit("問題")
        self.assertIsNone(ctl.pop_last_exchange())
        wait_idle(ctl)

    def test_pop_last_exchange_returns_none_when_no_messages(self):
        ctl = make_controller()
        self.assertIsNone(ctl.pop_last_exchange())

    def test_rewind_command_requests_input_view_with_original_text(self):
        ctl = make_controller()
        ctl.conv.add_user("問題A")
        ctl.conv.add_assistant("claude", None, "回答A", True)
        ctl.handle_input("/rewind")
        self.assertIn(("input", "問題A"), ctl.take_view_requests())

    def test_again_command_switches_backend_and_resubmits(self):
        ctl = make_controller({"claude": make_fake(reply="C回覆"),
                               "codex": make_fake(reply="X回覆"), "qwen": make_fake()})
        ctl.mode = "claude"
        ctl.conv.add_user("問題A")
        ctl.conv.add_assistant("claude", None, "舊回答", True)
        ctl.handle_input("/again codex")
        wait_idle(ctl)
        self.assertEqual(ctl.mode, "codex")
        self.assertEqual(ctl.conv.messages[0]["text"], "問題A")   # 原問題重新送出
        self.assertEqual(ctl.conv.messages[-1]["backend"], "codex")


# ------------------------------------------------------------------ 5. /copy 與 message_text

class CopyExportBaseTest(unittest.TestCase):
    def setUp(self):
        self._orig_clipboard_command = commands_mod._clipboard_command
        self._orig_subprocess_run = commands_mod.subprocess.run

    def tearDown(self):
        commands_mod._clipboard_command = self._orig_clipboard_command
        commands_mod.subprocess.run = self._orig_subprocess_run


class MessageTextTest(CopyExportBaseTest):
    def test_message_text_none_gets_last_non_user_message(self):
        ctl = make_controller()
        ctl.conv.add_user("Q1")
        ctl.conv.add_assistant("claude", None, "A1", True)
        ctl.conv.add_user("Q2")   # 最後一則是使用者訊息，應該被跳過
        self.assertEqual(ctl.message_text(None), "A1")

    def test_message_text_by_index(self):
        ctl = make_controller()
        ctl.conv.add_user("Q1")
        ctl.conv.add_assistant("claude", None, "A1", True)
        self.assertEqual(ctl.message_text(0), "Q1")
        self.assertEqual(ctl.message_text(1), "A1")

    def test_message_text_out_of_range_notifies_and_returns_none(self):
        ctl = make_controller()
        ctl.conv.add_user("Q1")
        result = ctl.message_text(5)
        self.assertIsNone(result)
        self.assertTrue(any("沒有第 5 則訊息" in n for n in ctl.notices))

    def test_message_text_empty_conversation_returns_none(self):
        ctl = make_controller()
        self.assertIsNone(ctl.message_text(None))


class CopyCommandTest(CopyExportBaseTest):
    """絕不能真的呼叫 pbcopy：一律 monkeypatch _clipboard_command / subprocess.run。"""

    def test_copy_notifies_when_no_clipboard_tool_found(self):
        ctl = make_controller()
        ctl.conv.add_user("Q1")
        ctl.conv.add_assistant("claude", None, "回覆內容", True)
        commands_mod._clipboard_command = lambda: None   # 模擬找不到 pbcopy/wl-copy/xclip
        ctl.handle_input("/copy")
        self.assertTrue(any("找不到剪貼簿指令" in n for n in ctl.notices))

    def test_copy_success_path_uses_fake_subprocess(self):
        ctl = make_controller()
        ctl.conv.add_user("Q1")
        ctl.conv.add_assistant("claude", None, "回覆內容", True)
        calls = []
        commands_mod._clipboard_command = lambda: ["fake-clip-tool"]
        commands_mod.subprocess.run = lambda *a, **k: calls.append((a, k))
        ctl.handle_input("/copy")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0][0], ["fake-clip-tool"])
        self.assertTrue(any("已複製" in n for n in ctl.notices))

    def test_copy_invalid_index_shows_usage(self):
        ctl = make_controller()
        ctl.handle_input("/copy 不是數字")
        self.assertTrue(any("用法：/copy" in n for n in ctl.notices))


# ------------------------------------------------------------------ 6. /export

class ExportMarkdownTest(unittest.TestCase):
    def test_export_contains_user_and_assistant_and_backend_name(self):
        ctl = make_controller()
        ctl.conv.add_user("你好")
        ctl.conv.add_assistant("claude", "opus", "哈囉", True)
        outdir = Path(tempfile.mkdtemp(prefix="ccb-export-"))
        path = ctl.export_markdown(str(outdir))
        self.assertIsNotNone(path)
        content = Path(path).read_text(encoding="utf-8")
        self.assertIn("你好", content)
        self.assertIn("哈囉", content)
        self.assertIn("Claude", content)

    def test_export_renders_summary_role_as_heading(self):
        ctl = make_controller()
        ctl.conv.messages.append({"role": "summary", "text": "摘要正文",
                                  "covers": 7, "ts": time.time()})
        outdir = Path(tempfile.mkdtemp(prefix="ccb-export-"))
        path = ctl.export_markdown(str(outdir))
        content = Path(path).read_text(encoding="utf-8")
        self.assertIn("先前 7 則對話的摘要", content)
        self.assertIn("摘要正文", content)

    def test_export_writes_to_given_path(self):
        ctl = make_controller()
        ctl.conv.add_user("內容")
        target_dir = Path(tempfile.mkdtemp(prefix="ccb-export-"))
        target = target_dir / "out.md"
        path = ctl.export_markdown(str(target))
        self.assertEqual(Path(path), target)
        self.assertTrue(target.is_file())


# ------------------------------------------------------------------ 7. /mouse 與 /qperm

class ToggleCommandsTest(unittest.TestCase):
    def test_mouse_is_on_by_default(self):
        """點一下就能展開思考，不該還要先想到去打 /mouse。"""
        self.assertTrue(make_controller().mouse_enabled)

    def test_mouse_toggle_flips_state_and_emits_view_request(self):
        ctl = make_controller()
        self.assertTrue(ctl.mouse_enabled)
        ctl.handle_input("/mouse")
        self.assertFalse(ctl.mouse_enabled)
        self.assertIn(("mouse", False), ctl.take_view_requests())
        ctl.handle_input("/mouse")
        self.assertTrue(ctl.mouse_enabled)
        self.assertIn(("mouse", True), ctl.take_view_requests())

    def test_qwen_permission_cycles_through_three_states(self):
        """循環順序刻意從預設值開始先往「更安全」的 read-only 走，
        而不是一按就跳到 full-access（見 controller.py 的 _QWEN_PERMISSIONS 註解）。"""
        ctl = make_controller()
        self.assertEqual(ctl.qwen_permission, "workspace-write")   # 專案預設值
        ctl.handle_input("/qperm")
        self.assertEqual(ctl.qwen_permission, "read-only")
        ctl.handle_input("/qperm")
        self.assertEqual(ctl.qwen_permission, "full-access")
        ctl.handle_input("/qperm")
        self.assertEqual(ctl.qwen_permission, "workspace-write")   # 繞回起點


# ------------------------------------------------------------------ 8. /context 與 /route

class ContextRouteTest(unittest.TestCase):
    def test_context_command_does_not_raise_and_notifies(self):
        ctl = make_controller()
        ctl.conv.add_user("一些內容")
        ctl.handle_input("/context")
        self.assertTrue(ctl.notices)

    def test_route_warns_only_when_no_category_reaches_qwen(self):
        """使用者踩過的坑：路由表若沒有任何類別會選到 Qwen，
        auto 模式下手動切了也白切——/route 必須把這件事講清楚。

        預設值現在含 local→qwen，所以預設**不該**警告；
        把 routes 換成沒有 qwen 的版本才該警告。
        """
        import json
        ctl = make_controller()
        ctl.handle_input("/route")
        self.assertNotIn("沒有任何類別會路由到 Qwen", "\n".join(ctl.notices))

        ctl.notices.clear()
        (ctl.project.shared_dir / "config.json").write_text(json.dumps(
            {"routes": {"general": {"backend": "claude", "model": ""}}},
            ensure_ascii=False), encoding="utf-8")
        ctl.handle_input("/route")
        self.assertIn("沒有任何類別會路由到 Qwen", "\n".join(ctl.notices))


class SlashPathTest(unittest.TestCase):
    """開頭是 / 不代表是指令——macOS 的絕對路徑也是。

    實際回報：「我不能丟圖片上去給他分析了，不論是 claude codex 還是 qwen
    他都不會理我」。把圖片拖進終端機貼進來的是 `/Users/lars/…/圖.png`，
    舊版當成指令送去 dispatch，回一句「未知指令」就結束——訊息連後端都沒到。
    """

    def setUp(self):
        self.ctl = make_controller()
        self.sent = []
        self.ctl.submit = lambda text: self.sent.append(text) or True

    def test_absolute_path_is_sent_as_a_message(self):
        self.ctl.handle_input("/Users/lars/Desktop/圖.png 這張在說什麼？")
        self.assertEqual(self.sent, ["/Users/lars/Desktop/圖.png 這張在說什麼？"])
        self.assertEqual(self.ctl.notices, [], "不可以回未知指令")

    def test_dragged_path_with_escaped_space_is_a_message(self):
        self.ctl.handle_input("/Users/lars/my\\ 圖.png")
        self.assertEqual(len(self.sent), 1)

    def test_real_commands_still_dispatch(self):
        self.ctl.handle_input("/think")
        self.assertEqual(self.sent, [])
        self.assertTrue(self.ctl.expand_thinking)

    def test_existing_top_level_path_is_a_message_not_an_unknown_command(self):
        """`/tmp` 長得像指令名，但它是一個真的存在的路徑。"""
        self.ctl.handle_input("/tmp")
        self.assertEqual(self.sent, ["/tmp"])

    def test_genuine_typo_still_gets_a_suggestion(self):
        """修正不能把「打錯指令」也一起吞掉。"""
        self.ctl.handle_input("/thnk")
        self.assertEqual(self.sent, [])
        self.assertTrue(any("未知指令" in n for n in self.ctl.notices))

    def test_non_ascii_slash_input_is_still_an_unknown_command(self):
        """沒有斜線也沒有點、也不是存在的路徑 → 就是打錯的指令。"""
        self.ctl.handle_input("/沒有這個指令")
        self.assertEqual(self.sent, [])
        self.assertTrue(any("未知指令" in n for n in self.ctl.notices))

    def test_relative_path_with_a_dot_is_a_message(self):
        self.ctl.handle_input("/圖.png")
        self.assertEqual(self.sent, ["/圖.png"])


if __name__ == "__main__":
    unittest.main()
