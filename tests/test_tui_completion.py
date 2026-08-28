"""TUI 檢視層的純邏輯（指令補全、貼上處理），不啟動 curses。

_View 的補全方法只碰 self.inp 與 self.ctl，所以可以用 __new__ 借出來單測——
比起用 pty 抓 curses 畫格穩定太多（畫格會因為最小重繪而抓不到變化）。
"""

import curses
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ccb.chat.controller import TuiController
from ccb.chat.inputbuffer import InputBuffer
from ccb.chat import tui as tui_mod
from ccb.chat.tui import (_DRAG, _MOUSE_IGNORE, _PRESS, _RELEASE, _WHEEL_DOWN,
                          _WHEEL_UP, _View, _common_prefix, _set_cursor_visible,
                          build_stats_line, build_turn_line)
from ccb.config import Project


def _make_view():
    root = Path(tempfile.mkdtemp(prefix="ccb-comp-"))
    (root / ".ai-shared").mkdir()
    view = _View.__new__(_View)          # 不跑 __init__，避開 curses
    view.ctl = TuiController(Project(root))
    view.inp = InputBuffer()
    return view


class CommonPrefixTest(unittest.TestCase):
    def test_common_prefix(self):
        self.assertEqual(_common_prefix(["/codex", "/compact", "/context"]), "/co")
        self.assertEqual(_common_prefix(["/qwen"]), "/qwen")
        self.assertEqual(_common_prefix(["/auto", "/copy"]), "/")
        self.assertEqual(_common_prefix([]), "")


class TerminalCompatibilityTest(unittest.TestCase):
    def test_unsupported_cursor_visibility_does_not_abort_startup(self):
        with mock.patch.object(curses, "curs_set",
                               side_effect=curses.error("capability missing")):
            _set_cursor_visible()       # 不應拋出

    def test_unrelated_cursor_error_is_not_hidden(self):
        with mock.patch.object(curses, "curs_set",
                               side_effect=RuntimeError("programming bug")):
            with self.assertRaises(RuntimeError):
                _set_cursor_visible()


class InterruptHandlingTest(unittest.TestCase):
    def test_ctrl_c_during_draw_uses_the_normal_exit_path(self):
        """Ctrl+C 落在重繪階段也不該把 KeyboardInterrupt traceback 洩出去。"""
        view = _View.__new__(_View)
        view.stdscr = mock.Mock()
        view.ctl = mock.Mock()
        view.ctl.should_quit = False
        view.ctl.busy = False
        view.ctl.take_view_requests.return_value = []
        view.dirty = threading.Event()
        view.dirty.set()
        view.draw = mock.Mock(side_effect=KeyboardInterrupt)

        def quit_normally():
            view.ctl.should_quit = True

        view._on_ctrl_c = mock.Mock(side_effect=quit_normally)
        view.loop()

        view._on_ctrl_c.assert_called_once_with()


class StatsLineTest(unittest.TestCase):
    def test_estimate_session_and_last_turn_have_distinct_labels(self):
        snap = {
            "mode": "qwen", "model": "Qwen3.8-27B", "elapsed": 70,
            "permission": "acceptEdits", "sandbox": "workspace-write",
            "context": {"used": 248, "window": 120000, "percent": 0,
                        "at": 0.75},
            "session": {"turns": 1, "input": 33800, "output": 1100,
                        "cost": 0.0, "last_input": 33800},
            "rate_limit": {},
        }
        line = build_stats_line(snap, now=0)
        self.assertIn("對話估算 248/120.0k (0%)", line)
        self.assertIn("累計 in 33.8k · out 1.1k", line)
        self.assertIn("上回合 in 33.8k", line)
        self.assertNotIn("🧮 ctx", line)

    def test_busy_progress_is_a_single_line_above_the_input(self):
        snap = {"busy": True, "status": "改圖 4/8 步", "turn_elapsed": 312,
                "progress_age": 12}
        line = build_turn_line(snap, frame=2)
        self.assertIn("改圖 4/8 步", line)
        self.assertIn("5m12s", line)
        self.assertIn("最後更新 12s前", line)
        self.assertIn("/stop", line)

    def test_multiline_activity_is_flattened_for_the_status_row(self):
        line = build_turn_line({
            "busy": True, "status": "run_bash 第一行\n第二行",
            "turn_elapsed": 3, "progress_age": 0,
        })
        self.assertNotIn("\n", line)
        self.assertIn("run_bash 第一行 第二行", line)

    def test_live_journal_projection_adds_bounded_semantic_counters(self):
        line = build_turn_line({
            "busy": True, "status": "research：模型 2 輪、工具 3 次",
            "turn_elapsed": 8, "progress_age": 0,
            "live_agent_status": {
                "counters": {"model_rounds": 2, "tool_calls": 3},
                "evidence": {"verified": 1},
                "pending": {"calls": ["a"], "workers": ["b", "c"]},
            },
        })
        self.assertIn("journal M2/T3", line)
        self.assertIn("驗證1", line)
        self.assertIn("待處理3", line)


class CompletionTest(unittest.TestCase):
    def setUp(self):
        self.view = _make_view()

    def _complete(self, text: str) -> str:
        self.view.inp.clear()
        for ch in text:
            self.view.inp.insert(ch)
        self.view._complete_command()
        return self.view.inp.text

    def test_unique_prefix_completes_fully(self):
        self.assertEqual(self._complete("/comp"), "/compact")
        self.assertEqual(self._complete("/qw"), "/qwen")
        self.assertEqual(self._complete("/mou"), "/mouse")

    def test_ambiguous_prefix_stops_at_common_prefix(self):
        """跟 shell 的 Tab 一樣：只補到共同前綴，候選由提示列顯示。"""
        self.assertEqual(self._complete("/co"), "/co")

    def test_non_command_input_is_left_alone(self):
        self.assertEqual(self._complete("hello"), "hello")
        self.assertEqual(self._complete("/xyz"), "/xyz")

    def test_command_with_argument_is_not_completed(self):
        """已經在打參數了就不該再動指令本身。"""
        self.assertEqual(self._complete("/copy 3"), "/copy 3")

    def test_command_prefix_detection(self):
        for text, expected in (("/comp", "/comp"), ("/", "/"),
                               ("/copy 3", None), ("hello", None)):
            self.view.inp.clear()
            for ch in text:
                self.view.inp.insert(ch)
            self.assertEqual(self.view._command_prefix(), expected, text)

    def test_alias_is_shown_as_typed(self):
        """打 /c 會命中 /new（別名 /clear）——提示列要顯示 /clear 才對得起來。"""
        suggestions = self.view.ctl.command_suggestions("/cl")
        names = [s.display for s in suggestions]
        self.assertIn("/clear", names)
        self.assertNotIn("/new", names)     # 不該顯示成使用者沒打的那個名字
        clear = next(s for s in suggestions if s.name == "/clear")
        self.assertIn("/new", clear.summary)   # 但要說明它等於哪個正式指令
        claude = next(s for s in suggestions if s.name == "/claude")
        self.assertNotIn("＝", claude.summary)  # 正式名稱不必加註等於誰


class PasteTest(unittest.TestCase):
    """貼上的多行文字裡，換行是「換行」不是「送出」。

    沒有 bracketed paste 時，貼一段程式碼進來會在每個換行處直接送出，
    被切成好幾則訊息——對聊天工具來說是很惱人的行為。
    """

    def setUp(self):
        self.view = _make_view()
        self.view.pasting = False
        self.submitted = []
        self.view._submit = lambda: self.submitted.append(self.view.inp.text)
        self.view.dirty = threading.Event()

    def test_enter_submits_when_not_pasting(self):
        for ch in "哈囉":
            self.view._handle_key(ch)
        self.view._handle_key("\r")
        self.assertEqual(self.submitted, ["哈囉"])

    def test_enter_inserts_newline_while_pasting(self):
        self.view.pasting = True
        for ch in "第一行":
            self.view._handle_key(ch)
        self.view._handle_key("\r")
        for ch in "第二行":
            self.view._handle_key(ch)
        self.view._handle_key("\r")
        for ch in "第三行":
            self.view._handle_key(ch)
        self.assertEqual(self.submitted, [], "貼上期間不該送出任何東西")
        self.assertEqual(self.view.inp.text, "第一行\n第二行\n第三行")

    def test_submit_works_again_after_paste_ends(self):
        self.view.pasting = True
        for ch in "貼上的":
            self.view._handle_key(ch)
        self.view._handle_key("\r")
        self.view.pasting = False
        self.view._handle_key("\r")
        self.assertEqual(self.submitted, ["貼上的\n"])


class StartupNavigationTest(unittest.TestCase):
    """從啟動畫面繞去子選單，關掉之後要**回啟動畫面**。

    原本的行為是：按「⚙ 調整設定…」→ 啟動畫面關掉 → 設定關掉之後就直接
    掉進「上次那個對話」。可是按設定不等於決定了要接續哪個對話，
    使用者只是想調個東西。這條測試把「繞路不算做決定」鎖住。
    """

    def setUp(self):
        self.view = _make_view()
        self.view.dirty = threading.Event()
        self.view.from_startup = False
        self.view.pasting = False
        self.view.scroll_off = 0
        self.view.overlay = None

    def _pick(self, keyword):
        """在目前的浮層裡選到含 keyword 的那一項並按 Enter。"""
        items = self.view.overlay["items"]
        index = next(i for i, it in enumerate(items)
                     if keyword in self.view._overlay_label(
                         self.view.overlay["kind"], it))
        self.view.overlay["sel"] = index
        self.view._overlay_select()

    def test_settings_from_startup_returns_to_startup(self):
        self.view.open_startup()
        self._pick("調整設定")
        self.assertEqual(self.view.overlay["kind"], "settings")
        self.assertTrue(self.view.from_startup)

        self.view._handle_overlay_key("\x1b")           # Esc
        self.assertIsNotNone(self.view.overlay)
        self.assertEqual(self.view.overlay["kind"], "startup",
                         "關掉設定應該回啟動畫面，不是掉進對話")
        self.assertFalse(self.view.from_startup)

        self.view._handle_overlay_key("\x1b")           # 再 Esc 才真的進對話
        self.assertIsNone(self.view.overlay)

    def test_switching_ai_from_startup_returns_to_startup(self):
        self.view.open_startup()
        self._pick("切換 AI")
        self.assertEqual(self.view.overlay["kind"], "model")
        self.view.overlay["sel"] = 1
        self.view._overlay_select()                     # 選一個模型
        self.assertEqual(self.view.overlay["kind"], "startup",
                         "換完 AI 還沒選對話，要回啟動畫面")

    def test_choosing_a_conversation_does_not_return(self):
        """真的挑好對話就該進去，不要再問一次。"""
        self.view.open_startup()
        before = len(self.view.overlay["items"])
        self.view.from_startup = True
        self.view._open_overlay("conv")
        self.view.overlay["sel"] = 0                    # ＋ 新對話
        self.view._overlay_select()
        self.assertIsNone(self.view.overlay)
        self.assertFalse(self.view.from_startup)
        self.assertGreater(before, 0)

    def test_deciding_actions_do_not_set_the_flag(self):
        for keyword in ("開一個新對話",):
            self.view.open_startup()
            self._pick(keyword)
            self.assertIsNone(self.view.overlay, keyword)
            self.assertFalse(self.view.from_startup, keyword)

    def test_settings_opened_by_command_just_closes(self):
        """用 /settings 開的（不是從啟動畫面），Esc 就該直接關掉。"""
        self.view.open_settings()
        self.assertFalse(self.view.from_startup)
        self.view._handle_overlay_key("\x1b")
        self.assertIsNone(self.view.overlay)


class HeaderLayoutTest(unittest.TestCase):
    """標題列的欄位重要性：用哪個 AI ＞ 在哪個資料夾 ＞ 一次性提示 ＞ 對話標題。

    資料夾要在標題列，因為使用者會在不同專案間切換（claude_codex、mlx-lm…），
    只顯示對話標題的話看不出自己現在在哪裡動手。
    """

    def _header(self, cols=100, tag="[Qwen 本機·Qwen3.8-27B]", folder="mlx-lm",
                title="（新對話）", trailer=""):
        # 直接用實作那支，不要在測試裡複製一份排版邏輯——
        # 複製的話實作改了測試也抓不到。
        from ccb.chat.tui import build_header
        return build_header(cols, tag, folder, title, trailer)

    def test_shows_folder_and_conversation(self):
        out = self._header()
        self.assertIn("📁 mlx-lm", out)
        self.assertIn("💬 （新對話）", out)

    def test_never_exceeds_the_terminal_width(self):
        from ccb.chat.tuiview import display_width
        cases = [
            (120, "mlx-lm", "（新對話）", "已開新對話（Qwen（本機））"),
            (100, "claude_codex", "查看這個專案的 codex 在哪裡實作", ""),
            (80, "claude_codex", "查看這個專案的 codex 在哪裡實作", "意圖分類器：qwen"),
            (60, "mlx-lm", "很長很長很長很長的對話標題", "設定已套用"),
            (40, "some-really-long-folder-name", "標題", "提示訊息很長很長"),
            (30, "x", "標題", "提示"),
        ]
        for cols, folder, title, trailer in cases:
            out = self._header(cols, folder=folder, title=title, trailer=trailer)
            self.assertLessEqual(display_width(out), cols,
                                 f"寬 {cols} 時超出：{out!r}")

    def test_folder_survives_when_space_is_tight(self):
        """空間不夠時先犧牲標題，資料夾要留著——那是「我在哪」的答案。"""
        out = self._header(70, title="很長很長很長很長很長的對話標題",
                           trailer="這是一段很長的提示訊息")
        self.assertIn("📁", out)

    def test_snapshot_carries_project_name(self):
        import tempfile
        from ccb.config import Project
        root = Path(tempfile.mkdtemp(prefix="ccb-hdr-"))
        (root / ".ai-shared").mkdir()
        project = Project(root)
        snap = TuiController(project).snapshot()
        # macOS 的 /var 實際是 /private/var，比對要跟 Project 解析後的一致
        self.assertEqual(snap["project"], project.root.name)
        self.assertEqual(snap["project_path"], str(project.root))


class ScrollKeysTest(unittest.TestCase):
    """↑↓ 在單行輸入時拿來捲動對話。

    滑鼠回報預設是關的（開了就不能框選複製），所以滾輪原本什麼都做不到，
    使用者「滾輪上下無法看到之前跑了什麼」。開 alternate scroll（?1007h）
    之後滾輪會送方向鍵，走的就是這條路。

    這是免費的：InputBuffer.up()/down() 只在**邏輯行之間**移動，
    沒有換行時它們本來就是無動作。
    """

    def setUp(self):
        self.view = _make_view()
        self.view.dirty = threading.Event()
        self.view.scroll_off = 0

    def test_arrows_scroll_when_input_has_no_newline(self):
        import curses
        self.view._handle_special(curses.KEY_UP)
        self.assertEqual(self.view.scroll_off, 3)
        self.view._handle_special(curses.KEY_UP)
        self.assertEqual(self.view.scroll_off, 6)
        self.view._handle_special(curses.KEY_DOWN)
        self.assertEqual(self.view.scroll_off, 3)

    def test_scroll_never_goes_negative(self):
        import curses
        for _ in range(5):
            self.view._handle_special(curses.KEY_DOWN)
        self.assertEqual(self.view.scroll_off, 0)

    def test_arrows_move_the_cursor_when_input_is_multiline(self):
        import curses
        for ch in "第一行":
            self.view.inp.insert(ch)
        self.view.inp.newline()
        for ch in "第二行":
            self.view.inp.insert(ch)
        before = self.view.scroll_off
        self.view._handle_special(curses.KEY_UP)
        self.assertEqual(self.view.scroll_off, before, "多行輸入時不該捲動")
        self.assertEqual(self.view.inp.text[:self.view.inp.cursor].count("\n"), 0,
                         "游標應該移到第一行")

    def test_typing_a_single_long_line_still_scrolls(self):
        """單行很長時 up()/down() 本來就無效，拿來捲動不損失任何功能。"""
        import curses
        for ch in "很長的一行輸入" * 5:
            self.view.inp.insert(ch)
        self.view._handle_special(curses.KEY_UP)
        self.assertEqual(self.view.scroll_off, 3)


class TerminalModeTest(unittest.TestCase):
    def test_alt_scroll_sequences(self):
        """?1007h 讓滾輪在替代畫面送方向鍵——不必開滑鼠回報就能捲動。"""
        import io
        from contextlib import redirect_stdout
        from ccb.chat.tui import set_alt_scroll
        for enabled, expected in ((True, "\x1b[?1007h"), (False, "\x1b[?1007l")):
            buf = io.StringIO()
            with redirect_stdout(buf):
                set_alt_scroll(enabled)
            self.assertEqual(buf.getvalue(), expected)


class MouseEventTest(unittest.TestCase):
    """SGR 滑鼠序列 → 內部事件。滾輪早就在用了，這裡多認一個左鍵點擊。

    序列長這樣：`ESC [ < Cb ; Cx ; Cy M`（按下）或 `… m`（放開），座標 1 起算。
    """

    def test_wheel_still_works(self):
        self.assertEqual(_View._mouse_event("64;10;5M"), _WHEEL_UP)
        self.assertEqual(_View._mouse_event("65;10;5M"), _WHEEL_DOWN)

    def test_left_button_has_three_states(self):
        """按下→放開＝點擊；按下→移動→放開＝框選。三個都要分得出來。"""
        self.assertEqual(_View._mouse_event("0;13;7M"), (_PRESS, 12, 6))
        self.assertEqual(_View._mouse_event("32;13;9M"), (_DRAG, 12, 8))
        self.assertEqual(_View._mouse_event("0;13;9m"), (_RELEASE, 12, 8))

    def test_other_buttons_are_ignored(self):
        self.assertEqual(_View._mouse_event("2;13;7M"), _MOUSE_IGNORE)   # 右鍵
        self.assertEqual(_View._mouse_event("1;13;7M"), _MOUSE_IGNORE)   # 中鍵

    def test_modifier_keys_still_count_as_the_left_button(self):
        """Shift/Alt/Ctrl 只是加修飾位（4/8/16），按的還是左鍵。"""
        self.assertEqual(_View._mouse_event("16;3;4M"), (_PRESS, 2, 3))

    def test_malformed_sequences_never_raise(self):
        for bad in ("", "abc", "0;M", "0;x;y M"):
            self.assertEqual(_View._mouse_event(bad), _MOUSE_IGNORE, bad)

    def test_prefixed_form_is_parsed_too(self):
        """自行組裝跳脫序列時拿到的是含 `[<` 前綴的整串。"""
        self.assertEqual(_View._sgr_mouse("[<0;3;9M"), (_PRESS, 2, 8))


class ClickAndSelectTest(unittest.TestCase):
    """同一組左鍵事件的兩種結局：原地放開＝點擊，拖過一段＝框選複製。

    ccb 自己做框選是因為開了滑鼠回報之後，終端機自己的框選就沒了——
    而點擊展開思考跟框選複製是同一個開關的兩面，不能只要一個
    （實際回報：「我怎麼線怎不能複製了 滑鼠拖動文字」）。
    """

    def setUp(self):
        self.view = _make_view()
        self.view.overlay = None
        self.view.dirty = threading.Event()
        self.view._hits = {7: "1000.500000#0"}
        self.view._rows = {5: "第一行文字", 6: "  中間這行", 7: "💭 思考 3 段"}
        self.view._press = None
        self.view._sel = None
        self.view._dragging = False
        self.copied = []
        self._real = tui_mod.commands_mod.copy_to_clipboard
        tui_mod.commands_mod.copy_to_clipboard = lambda t: self.copied.append(t)

    def tearDown(self):
        tui_mod.commands_mod.copy_to_clipboard = self._real

    def _press_release(self, x, y):
        self.view._on_mouse(_PRESS, x, y)
        self.view._on_mouse(_RELEASE, x, y)

    # ---------------------------------------------------- 點擊
    def test_press_and_release_in_place_toggles_that_block(self):
        self._press_release(4, 7)
        self.assertEqual(self.view.ctl.expanded_thinking, {"1000.500000#0"})
        self._press_release(4, 7)
        self.assertEqual(self.view.ctl.expanded_thinking, set())
        self.assertEqual(self.copied, [], "沒有拖曳就不該複製")

    def test_clicking_empty_space_does_nothing(self):
        self._press_release(4, 3)
        self.assertEqual(self.view.ctl.expanded_thinking, set())

    def test_mouse_is_ignored_while_an_overlay_is_open(self):
        """浮層蓋在對話上，底下那些列的座標已經不代表原來的東西了。"""
        self.view.overlay = {"kind": "info", "items": [], "sel": 0, "scroll": 0}
        self._press_release(4, 7)
        self.assertEqual(self.view.ctl.expanded_thinking, set())
        self.assertIsNone(self.view._sel)

    # ---------------------------------------------------- 框選
    def test_dragging_selects_and_copies_on_release(self):
        self.view._on_mouse(_PRESS, 0, 5)
        self.view._on_mouse(_DRAG, 5, 5)
        self.view._on_mouse(_RELEASE, 5, 5)
        self.assertEqual(self.copied, ["第一行文字"[:3]])
        self.assertEqual(self.view.ctl.expanded_thinking, set(),
                         "拖曳過就不該再被當成點擊")

    def test_drag_does_not_fire_a_click_even_on_a_summary_line(self):
        self.view._on_mouse(_PRESS, 0, 7)
        self.view._on_mouse(_DRAG, 6, 7)
        self.view._on_mouse(_RELEASE, 6, 7)
        self.assertEqual(self.view.ctl.expanded_thinking, set())
        self.assertEqual(len(self.copied), 1)

    def test_selection_spans_multiple_rows(self):
        self.view._on_mouse(_PRESS, 2, 5)
        self.view._on_mouse(_DRAG, 3, 6)
        self.view._on_mouse(_RELEASE, 3, 6)
        self.assertEqual(self.copied, ["一行文字\n  中"])

    def test_dragging_backwards_gives_the_same_text(self):
        self.view._on_mouse(_PRESS, 5, 5)
        self.view._on_mouse(_DRAG, 0, 5)
        self.view._on_mouse(_RELEASE, 0, 5)
        self.assertEqual(self.copied, ["第一行文字"[:3]])

    def test_a_drag_that_never_leaves_the_cell_is_still_a_click(self):
        """手抖一下不該讓「點一下展開」失效。"""
        self.view._on_mouse(_PRESS, 4, 7)
        self.view._on_mouse(_DRAG, 4, 7)
        self.view._on_mouse(_RELEASE, 4, 7)
        self.assertEqual(self.view.ctl.expanded_thinking, {"1000.500000#0"})
        self.assertEqual(self.copied, [])

    def test_release_without_press_is_harmless(self):
        self.view._on_mouse(_RELEASE, 4, 7)
        self.assertEqual(self.view.ctl.expanded_thinking, set())
        self.assertEqual(self.copied, [])

    # ---------------------------------------------------- 座標計算
    def test_bounds_are_normalised_and_include_the_cursor_cell(self):
        self.view._sel = ((6, 4), (5, 1))
        self.assertEqual(self.view._sel_bounds(), ((5, 1), (6, 5)))

    def test_row_span_covers_first_middle_and_last_rows(self):
        bounds = ((5, 2), (7, 4))
        self.assertEqual(_View._row_span(4, bounds, 40), (None, None))
        self.assertEqual(_View._row_span(5, bounds, 40), (2, 40))
        self.assertEqual(_View._row_span(6, bounds, 40), (0, 40))
        self.assertEqual(_View._row_span(7, bounds, 40), (0, 4))
        self.assertEqual(_View._row_span(8, bounds, 40), (None, None))


class ImageOpenTest(unittest.TestCase):
    """Ctrl+O 與點擊圖片列都走同一個開圖路徑。"""

    def setUp(self):
        self.view = _make_view()
        self.view.overlay = None
        self.view.dirty = threading.Event()
        self.view._hits = {4: "img:abc/cat.png", 5: "5.000000#0"}
        self.view._press = None
        self.view._sel = None
        self.view._dragging = False
        self.opened = []
        self.view._open_image = self.opened.append

    def test_clicking_an_image_line_opens_it(self):
        self.view._on_mouse(_PRESS, 2, 4)
        self.view._on_mouse(_RELEASE, 2, 4)
        self.assertEqual(self.opened, ["abc/cat.png"])
        self.assertEqual(self.view.ctl.expanded_thinking, set(),
                         "圖片列不該被當成思考區塊")

    def test_clicking_a_thinking_line_still_toggles(self):
        self.view._on_mouse(_PRESS, 2, 5)
        self.view._on_mouse(_RELEASE, 2, 5)
        self.assertEqual(self.opened, [])
        self.assertEqual(self.view.ctl.expanded_thinking, {"5.000000#0"})

    def test_opener_is_picked_per_platform(self):
        """原本寫死 xdg-open——macOS 上根本不存在，Ctrl+O 一路都是失敗的。"""
        real_system, real_which = tui_mod.platform.system, tui_mod.shutil.which
        try:
            tui_mod.platform.system = lambda: "Darwin"
            tui_mod.shutil.which = lambda name: f"/usr/bin/{name}"
            self.assertEqual(tui_mod.image_opener(), ["open"])
            tui_mod.platform.system = lambda: "Linux"
            self.assertEqual(tui_mod.image_opener(), ["xdg-open"])
            tui_mod.shutil.which = lambda name: None
            self.assertIsNone(tui_mod.image_opener())
        finally:
            tui_mod.platform.system, tui_mod.shutil.which = real_system, real_which


class AskOverlayTest(unittest.TestCase):
    """提問卡片是**選項的快捷方式**，不是模態視窗（R-H25）。

    第一版把它做成一般浮層，結果 `_handle_overlay_key` 只認 ↑↓/Enter/Esc，
    其他按鍵全被吃掉——使用者回報「我打字會一直被截斷」。
    """

    def setUp(self):
        self.view = _make_view()
        self.view.dirty = threading.Event()
        self.view.inp = InputBuffer()
        self.view.pasting = False
        self.view.from_startup = False
        self.view.overlay = {"kind": "ask", "sel": 0, "scroll": 0,
                             "question": "要改成哪個字？",
                             "items": ["Studio", "Channel", "（自己打字回答）"]}
        self.answers = []
        self.view.ctl.answer_question = lambda t: self.answers.append(t) or True

    def test_typing_goes_into_the_input_box(self):
        for ch in "自己的答案":
            self.view._handle_overlay_key(ch)
        self.assertEqual(self.view.inp.text, "自己的答案")
        self.assertIsNotNone(self.view.overlay, "打字不該把卡片關掉")

    def test_arrows_move_the_selection(self):
        self.view._handle_overlay_key(curses.KEY_DOWN)
        self.assertEqual(self.view.overlay["sel"], 1)
        self.view._handle_overlay_key(curses.KEY_UP)
        self.assertEqual(self.view.overlay["sel"], 0)

    def test_enter_with_an_empty_box_picks_the_highlighted_option(self):
        self.view._handle_overlay_key(curses.KEY_DOWN)
        self.view._handle_overlay_key("\r")
        self.assertEqual(self.answers, ["Channel"])
        self.assertIsNone(self.view.overlay)

    def test_enter_with_typed_text_sends_that_text(self):
        """打了字就送那段字，不要突然變成「選了游標上那一項」。"""
        self.view.inp.set("我要別的")
        self.view._handle_overlay_key("\r")
        self.assertEqual(self.answers, ["我要別的"])

    def test_the_last_option_just_closes_the_card(self):
        self.view.overlay["sel"] = 2
        self.view._handle_overlay_key("\r")
        self.assertEqual(self.answers, [], "「自己打字」不是一個答案")
        self.assertIsNone(self.view.overlay)

    def test_escape_hides_the_card_without_answering(self):
        self.view._handle_overlay_key("\x1b")
        self.assertIsNone(self.view.overlay)
        self.assertEqual(self.answers, [])
        self.assertTrue(any("打字" in n for n in self.view.ctl.notices))


class AskDeliveryTest(unittest.TestCase):
    """卡片要自己冒出來，而且打字要送得出去（R-H25）。

    第一版兩件都壞：檢視請求只在 `_submit()` 之後消化，所以背景執行緒排的
    提問卡片要等使用者先送出點什麼才會出現；而 `_submit()` 又會因為
    「回覆進行中」把一般訊息擋下來——等於用打字回答這條路根本走不通。
    """

    def setUp(self):
        self.view = _make_view()
        self.view.dirty = threading.Event()
        self.view.inp = InputBuffer()
        self.view.overlay = None
        self.view.pasting = False
        self.view.from_startup = False
        self.view.scroll_off = 0

    def test_a_queued_question_opens_the_card(self):
        self.view.ctl.request_view("ask", {"question": "要哪一個？",
                                           "options": ["甲", "乙"]})
        self.view._apply_view_requests()
        self.assertIsNotNone(self.view.overlay, "卡片要自己冒出來")
        self.assertEqual(self.view.overlay["kind"], "ask")
        self.assertEqual(self.view.overlay["question"], "要哪一個？")
        self.assertEqual(self.view.overlay["items"][-1], "（自己打字回答）")

    def test_ask_done_closes_the_card(self):
        self.view.ctl.request_view("ask", {"question": "q", "options": []})
        self.view._apply_view_requests()
        self.view.ctl.request_view("ask_done", None)
        self.view._apply_view_requests()
        self.assertIsNone(self.view.overlay)

    def test_typing_an_answer_is_not_blocked_by_busy(self):
        sent = []
        self.view.ctl.busy = True
        self.view.ctl.handle_input = sent.append
        self.view.ctl._ask = {"question": "q", "options": [],
                              "event": threading.Event(), "answer": None}
        self.view.inp.set("我的答案")
        self.view._submit()
        self.assertEqual(sent, ["我的答案"])

    def test_a_normal_message_is_still_blocked_while_busy(self):
        sent = []
        self.view.ctl.busy = True
        self.view.ctl.handle_input = sent.append
        self.view.inp.set("一般訊息")
        self.view._submit()
        self.assertEqual(sent, [], "沒有人在等答案時，回覆進行中照樣擋下來")
        self.assertEqual(self.view.inp.text, "一般訊息", "輸入要保留")

    def test_busy_input_keeps_the_normal_typing_prompt(self):
        self.view.stdscr = object()
        self.view.inp.set("先打好下一句")
        with mock.patch.object(tui_mod, "_addstr") as draw:
            self.view._draw_input(
                {"busy": True}, 3, ["先打好下一句"], 0, 1, 80)
        self.assertTrue(draw.called)
        self.assertTrue(draw.call_args_list[0].args[3].startswith("❯ "))
        self.assertIn("先打好下一句", draw.call_args_list[0].args[3])

    def test_command_notice_temporarily_overrides_busy_progress(self):
        self.view.stdscr = object()
        self.view.frame = 0
        self.view.ctl.busy = True
        self.view.ctl.notify("已加入唯讀範圍（可讀不可寫）")
        with mock.patch.object(tui_mod, "_addstr") as draw:
            self.view._draw_turn_status(
                {"busy": True, "status": "改圖 4/8 步",
                 "turn_elapsed": 312, "progress_age": 1}, 2, 100)
        shown = draw.call_args.args[3]
        self.assertIn("已加入唯讀範圍", shown)
        self.assertNotIn("改圖 4/8 步", shown)


if __name__ == "__main__":
    unittest.main()
