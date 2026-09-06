"""全螢幕終端聊天介面（curses 檢視層）。

跟 `ccb chat`（網頁）共用 engine.run_turn，行為一致，只是留在終端機。

功能：自動路由 / 手動選後端與模型（Ctrl+P 彈出選單）、各後端內建 skill
（Ctrl+K）、對話清單切換（Ctrl+L）、多行輸入與游標編輯、本機／Codex 生圖顯示路徑
（Ctrl+O 開圖）、權限/沙箱切換（/perm、/sandbox）。

設計：單執行緒事件迴圈（畫面→有 timeout 讀鍵→依 dirty 重繪）；後端串流在背景
執行緒，透過 controller.on_update 觸發重繪；換行寬度用 CJK-aware 的 tuiview。
"""

from __future__ import annotations

import curses
import locale
import platform
import shutil
import subprocess
import threading
import time

from ..config import Project
from . import commands as commands_mod
from .controller import TuiController
from .inputbuffer import InputBuffer
from .tuiview import (IMAGE_HIT_PREFIX, build_lines_with_hits, col_slice,
                      display_width, wrap_text)

_STYLE_ATTR = {}

# 滑鼠滾輪的內部標記（不會與真實按鍵字元相撞）
_WHEEL_UP = "\x00wheel_up"
_WHEEL_DOWN = "\x00wheel_down"
_MOUSE_IGNORE = "\x00mouse_ignore"
# 左鍵三態：以 (種類, x, y) 傳出去（0 起算的螢幕座標）。
# 點擊與框選是同一組事件的兩種結局：按下→放開＝點擊，按下→移動→放開＝框選。
_PRESS = "\x00press"
_DRAG = "\x00drag"
_RELEASE = "\x00release"
_MOUSE_KINDS = (_PRESS, _DRAG, _RELEASE)


def _fmt_n(n: int) -> str:
    """314700 → 314.7k、1_500_000 → 1.5M。"""
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}k"
    return str(n)


def _fmt_dur(sec: int) -> str:
    h, rem = divmod(max(0, sec), 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}h{m}m"
    if m:
        return f"{m}m{s}s"
    return f"{s}s"


def build_stats_line(snap: dict, *, now: float | None = None) -> str:
    """組底部統計列；保持純函式，讓不同數字的語意可以被單元測試鎖住。"""
    mode = {"auto": "自動路由", "claude": "Claude", "codex": "Codex",
            "qwen": "Qwen 本機"}[snap["mode"]]
    model = snap["model"] or ("" if snap["mode"] == "auto" else "預設")
    label = f"[{mode}{'·' + model if model else ''}]"
    session = snap["session"]
    parts = [label, f"⏱ {_fmt_dur(snap['elapsed'])}"]
    ctx = snap.get("context") or {}
    if ctx.get("used"):
        # This is stored-conversation context, not aggregate input across agent rounds.
        accuracy = "精確" if ctx.get("exact") else "估算"
        tag = (f"🧮 對話{accuracy} {_fmt_n(ctx['used'])}/{_fmt_n(ctx['window'])} "
               f"({ctx['percent']}%)")
        if ctx["percent"] >= int(ctx["at"] * 100):
            tag += " ⚠"
        parts.append(tag)
    if snap["mode"] == "claude":
        parts.append(f"🔑 {snap['permission']}")
    elif snap["mode"] == "codex":
        parts.append(f"📦 {snap['sandbox']}")
    if snap.get("effort"):
        parts.append(f"🧠 {snap['effort']}")
    if session["turns"]:
        parts.append(f"🪙 累計 in {_fmt_n(session['input'])} · out "
                     f"{_fmt_n(session['output'])}")
        if session["last_input"]:
            # Qwen 的 outcome 會加總同一回合所有模型輪，不能叫「目前 context」。
            parts.append(f"↻ 上回合 in {_fmt_n(session['last_input'])}")
        if session["cost"] > 0:
            parts.append(f"💰 ~${session['cost']:.2f}")
        parts.append(f"回合 {session['turns']}")
    rate_limit = snap.get("rate_limit") or {}
    if rate_limit.get("resetsAt"):
        current = time.time() if now is None else now
        remaining = int(rate_limit["resetsAt"] - current)
        tag = "📊 5h 剩 " + (_fmt_dur(remaining) if remaining > 0 else "即將重置")
        if rate_limit.get("status") and rate_limit["status"] != "allowed":
            tag += f" ⚠{rate_limit['status']}"
        parts.append(tag)
    return "  " + " · ".join(parts)


_BUSY_SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"


def build_turn_line(snap: dict, *, frame: int = 0) -> str:
    """建立輸入框上方的單行工作狀態。

    這一行是暫態儀表，不是對話紀錄；每次重繪原地覆寫，所以長圖片任務
    不會每 15 秒往上洗一行。
    """
    if not snap.get("busy"):
        return ""
    spinner = _BUSY_SPINNER[frame % len(_BUSY_SPINNER)]
    # 工具 activity 可能含 shell 換行；狀態列必須永遠只佔一個實體 row。
    status = " ".join(str(snap.get("status") or "處理中…").split())
    parts = [f"{spinner} {status}",
             _fmt_dur(int(snap.get("turn_elapsed") or 0))]
    live = snap.get("live_agent_status")
    if isinstance(live, dict) and live:
        counters = live.get("counters") if isinstance(live.get("counters"), dict) else {}
        evidence = live.get("evidence") if isinstance(live.get("evidence"), dict) else {}
        pending = live.get("pending") if isinstance(live.get("pending"), dict) else {}
        parts.append(
            "journal "
            f"M{int(counters.get('model_rounds') or 0)}/"
            f"T{int(counters.get('tool_calls') or 0)} · "
            f"驗證{int(evidence.get('verified') or 0)} · "
            f"待處理{len(pending.get('calls') or []) + len(pending.get('workers') or [])}")
    age = int(snap.get("progress_age") or 0)
    if age >= 10:
        parts.append(f"最後更新 {_fmt_dur(age)}前")
    parts.append("/stop 停止")
    return " · ".join(parts)


def _set_cursor_visible() -> None:
    """部分最小 TERM 沒有游標能力；這不該阻止整個 TUI 啟動。"""
    try:
        curses.curs_set(1)
    except curses.error:
        pass


def run_tui(project: Project, splash: bool | None = None) -> None:
    locale.setlocale(locale.LC_ALL, "")
    curses.wrapper(_main, project, splash)


# 貼上開始／結束的標記（bracketed paste，DEC 2004）
PASTE_START = "\x1b[200~"
PASTE_END = "\x1b[201~"


def _write_term(seq: str) -> None:
    try:
        import sys as _sys
        _sys.stdout.write(seq)
        _sys.stdout.flush()
    except (OSError, ValueError):
        pass


def set_alt_scroll(enabled: bool) -> None:
    """開/關 alternate scroll mode（DECSET 1007）。

    開啟後，在替代畫面（curses 用的那個）裡滾動滾輪，終端機會送出**方向鍵**
    而不是滑鼠事件。這正是我們要的：不必開滑鼠回報（那會讓左鍵被程式吃掉、
    無法框選複製），滾輪照樣能捲動。不支援的終端機會忽略這個序列。
    """
    _write_term("\x1b[?1007h" if enabled else "\x1b[?1007l")


def set_bracketed_paste(enabled: bool) -> None:
    """開/關 bracketed paste。

    不開的話，貼上多行文字時每個換行都會被當成「按了 Enter」——
    貼一段程式碼進來會被切成好幾則訊息分別送出去。開了之後終端機會用
    `\x1b[200~` / `\x1b[201~` 把貼上的內容包起來，我們就能把中間的換行
    當成真正的換行。
    """
    _write_term("\x1b[?2004h" if enabled else "\x1b[?2004l")


def image_opener() -> list[str] | None:
    """開圖用的系統指令；找不到就回 None。

    原本這裡寫死 `xdg-open`——那是 Linux 的東西，**macOS 上根本不存在**，
    所以 Ctrl+O 一路都是失敗的。而且 `FileNotFoundError` 是 `OSError` 的子類，
    被同一個 except 吞掉，畫面上只剩一句「無法開啟」，看不出是指令不對。
    """
    if platform.system() == "Darwin" and shutil.which("open"):
        return ["open"]
    for cmd in (["xdg-open"], ["gio", "open"]):
        if shutil.which(cmd[0]):
            return cmd
    return None


def set_mouse_reporting(enabled: bool) -> None:
    """開/關終端機的滑鼠回報。

    開啟時滾輪可捲動、可以點開收合的思考、可以拖曳框選（框選由 ccb 自己做，
    見 `_View._on_release`）。終端機自己的框選會失效——左鍵事件被程式收走了，
    這是同一件事的兩面：要收得到點擊，就收得走框選。

    `?1002h`（button-event tracking）是框選需要的：沒有它只收得到按下與放開，
    收不到中間的移動，就分不出「點一下」和「拖一段」。
    多數終端機可按住修飾鍵繞過：iTerm2 是 Option、macOS 內建終端機是 Fn、
    多數 Linux 終端機是 Shift。
    """
    _write_term("\x1b[?1000h\x1b[?1002h\x1b[?1006h" if enabled
                else "\x1b[?1006l\x1b[?1002l\x1b[?1000l")


# 內部訊號：不是真的按鍵，用獨立物件避免跟任何字元/鍵碼撞號
_PASTE_BEGIN = object()
_PASTE_FINISH = object()


def build_header(cols: int, tag: str, folder: str, title: str,
                 trailer: str = "") -> str:
    """組標題列。欄位重要性由高到低：

        用哪個 AI（tag） ＞ 在哪個資料夾 ＞ 一次性的提示 ＞ 對話標題

    資料夾要在標題列，因為使用者會在不同專案間切換（claude_codex、mlx-lm…），
    只顯示對話標題的話看不出自己現在在哪裡動手。
    提示排在標題前面，是因為提示只出現一次、標題隨時看得到。

    版面預算：head ＋（" · 💬 " 6 欄 ＋ 標題）＋（"   " 3 欄 ＋ 提示）
    """
    title_sep, trailer_gap = 6, 3
    base = f" ccb tui · {tag}"
    # 資料夾名稱本身可能很長，不裁的話光是 head 就會超出畫面
    available = cols - display_width(base)
    if folder and available > 12:
        head = base + f" · 📁 {_clip_display(folder, max(6, available // 2))}"
    else:
        head = base

    def room_for(trail: str) -> int:
        used = display_width(head) + title_sep
        if trail:
            used += trailer_gap + display_width(trail)
        return cols - used

    room = room_for(trailer)
    if trailer and room < 6:
        budget = cols - display_width(head) - trailer_gap - title_sep - 6
        trailer = _clip_display(trailer, max(8, budget)) if budget >= 8 else ""
        room = room_for(trailer)
    shown = _clip_display(title, room) if room >= 4 else ""
    out = head + (f" · 💬 {shown}" if shown else "") + (f"   {trailer}" if trailer else "")
    # 最後一道保險：極窄畫面下前面的預算都不夠用時，直接硬裁
    return out if display_width(out) <= cols else _clip_display(out, cols)


def _clip_display(text: str, columns: int) -> str:
    """依顯示寬度截字串（CJK 佔兩欄），截到就補省略號。"""
    if columns <= 0:
        return ""
    if display_width(text) <= columns:
        return text
    out, width = "", 0
    for ch in text:
        w = display_width(ch)
        if width + w > columns - 1:
            break
        out += ch
        width += w
    return out + "…"


def _common_prefix(names: list[str]) -> str:
    if not names:
        return ""
    first, last = min(names), max(names)
    for i, ch in enumerate(first):
        if i >= len(last) or last[i] != ch:
            return first[:i]
    return first


def _init_colors() -> None:
    names = ("user", "claude", "codex", "qwen", "meta", "err", "img", "text", "hint", "sel")
    if not curses.has_colors():
        for n in names:
            _STYLE_ATTR[n] = curses.A_NORMAL
        _STYLE_ATTR["user"] = curses.A_BOLD
        _STYLE_ATTR["sel"] = curses.A_REVERSE
        return
    curses.start_color()
    curses.use_default_colors()
    pairs = {"user": curses.COLOR_CYAN, "claude": curses.COLOR_YELLOW,
             "codex": curses.COLOR_GREEN, "meta": curses.COLOR_BLUE,
             "qwen": curses.COLOR_MAGENTA,
             "err": curses.COLOR_RED, "img": curses.COLOR_MAGENTA,
             "hint": curses.COLOR_BLUE}
    idx = 1
    for name, color in pairs.items():
        curses.init_pair(idx, color, -1)
        _STYLE_ATTR[name] = curses.color_pair(idx)
        idx += 1
    _STYLE_ATTR["user"] |= curses.A_BOLD
    _STYLE_ATTR["text"] = curses.A_NORMAL
    _STYLE_ATTR["sel"] = curses.A_REVERSE


def _addstr(win, y, x, text, attr, max_w) -> None:
    if max_w <= 0:
        return
    out, w = "", 0
    cut = False
    for ch in text:
        cw = display_width(ch)
        if w + cw > max_w:
            cut = True
            break
        out += ch
        w += cw
    # 截掉了就補一個省略號，否則使用者無從得知後面還有內容
    if cut and max_w >= 2:
        while out and w + 1 > max_w:
            w -= display_width(out[-1])
            out = out[:-1]
        out += "…"
    try:
        win.addstr(y, x, out, attr)
    except curses.error:
        pass


class _View:
    def __init__(self, stdscr, ctl: TuiController):
        self.stdscr = stdscr
        self.ctl = ctl
        self.inp = InputBuffer()
        self.scroll_off = 0
        self.frame = 0
        self.overlay = None          # {"kind","items","sel","scroll"}
        self._hits: dict[int, str] = {}   # 螢幕列 → 點下去要切換的思考區塊鍵
        self._rows: dict[int, str] = {}   # 螢幕列 → 那一列畫了什麼（框選要取字）
        self._press = None                # 左鍵按下的位置，還沒放開
        self._sel = None                  # ((列,欄), (列,欄))：選取的兩端
        self._dragging = False
        self.pasting = False         # 正在接收貼上的內容（換行不可當送出）
        # 目前的浮層是不是從啟動畫面進來的。是的話關掉它要**回啟動畫面**，
        # 而不是掉進對話裡——按「調整設定」不等於「決定接續上次對話」。
        self.from_startup = False
        self.dirty = threading.Event()
        self.dirty.set()
        ctl.on_update = self.dirty.set

    # ============================================================ 繪製
    def draw(self) -> None:
        stdscr = self.stdscr
        rows, cols = stdscr.getmaxyx()
        if rows < 8 or cols < 24:      # 版面固定佔約 6 行，太小就不畫
            return
        stdscr.erase()
        snap = self.ctl.snapshot()
        # 由下往上算版面：提示列(常駐) / 狀態列 / 分隔線 / 輸入 / 分隔線 / 對話 / 表頭
        input_rows, cur_row, cur_col = self.inp.layout(cols - 3)
        input_h = min(max(1, len(input_rows)), 6)
        hint_y = rows - 1
        stat_y = rows - 2
        sep2_y = rows - 3
        in_y0 = rows - 3 - input_h
        sep1_y = in_y0 - 1
        self._draw_header(snap, cols)
        self._hits, self._rows = {}, {}
        # 啟動畫面與設定面板要獨佔版面：這兩個都是整頁的東西，讓對話從浮層
        # 兩側露出來會糊成一片（實際回報過「看不出改了什麼」）。
        # 模型/skill/對話清單那種小選單則維持疊在對話上，看得到脈絡比較好選。
        if not (self.overlay and self.overlay["kind"] in ("startup", "settings")):
            self._draw_conversation(snap, 1, sep1_y - 1, cols)
        self._draw_turn_status(snap, sep1_y, cols)
        in_start = self._draw_input(snap, in_y0, input_rows, cur_row, input_h, cols)
        _addstr(self.stdscr, sep2_y, 0, "─" * cols, curses.A_DIM, cols)
        self._draw_stats(snap, stat_y, cols)
        self._draw_hint(snap, hint_y, cols)
        if self.overlay:
            self._draw_overlay(rows, cols)
        # 提問浮層可以邊看邊打字，所以游標要留在輸入框（其他浮層是模態的）
        if not self.overlay or self.overlay.get("kind") == "ask":
            try:
                stdscr.move(in_y0 + (cur_row - in_start), 2 + cur_col)
            except curses.error:
                pass
        stdscr.refresh()

    def _draw_header(self, snap, cols) -> None:
        # 目前是哪個 AI 一定要放在最顯眼的地方。原本這個值算了卻沒用（死碼），
        # 後端只出現在底部統計列——實際發生過「以為在跟 Qwen 講話、其實是
        # Claude 在回」而沒有及時發現的情況。
        mode = {"auto": "自動", "claude": "Claude", "codex": "Codex",
                "qwen": "Qwen 本機"}[snap["mode"]]
        model = snap["model"] or ""
        tag = f"[{mode}{'·' + model if model else ''}]"
        # 欄位重要性由高到低：用哪個 AI ＞ 在哪個資料夾 ＞ 對話標題。
        # 資料夾要在標題列，因為使用者會在不同專案間切換（claude_codex、mlx-lm…），
        # 只顯示對話標題的話看不出自己現在在哪裡動手。
        h = build_header(cols, tag, snap.get("project") or "", snap["title"])
        _addstr(self.stdscr, 0, 0, h.ljust(cols), curses.A_REVERSE, cols)

    def _draw_turn_status(self, snap, y: int, cols: int) -> None:
        """忙碌進度與指令回饋都在輸入框正上方，不擠標題列。"""
        # 即使模型還在跑，/scope、/stop 等指令也要立即有視覺回饋；提示顯示
        # 幾秒後自動讓位給 live progress。空閒時畫面不會自動重繪，所以提示
        # 仍會停在原處，直到下一個鍵盤／狀態事件。
        toast = self._toast()
        label = toast or build_turn_line(snap, frame=self.frame)
        label = " ".join(str(label or "").split())
        if label:
            shown = f"─ {label} "
            shown += "─" * max(0, cols - display_width(shown))
        else:
            shown = "─" * cols
        _addstr(self.stdscr, y, 0, shown, curses.A_DIM, cols)

    def _toast(self):
        notices = self.ctl.take_notices()
        if notices:
            self._last_notice = notices[-1]
            self._last_notice_at = time.monotonic()
        value = getattr(self, "_last_notice", None)
        if not value:
            return None
        if self.ctl.busy and time.monotonic() - getattr(
                self, "_last_notice_at", 0.0) > 4.0:
            return None
        return value

    def _draw_conversation(self, snap, top, bottom, cols) -> None:
        view_h = bottom - top + 1
        if view_h < 1:
            return
        lines, hits = build_lines_with_hits(snap, cols - 1)
        total = len(lines)
        max_off = max(0, total - view_h)
        self.scroll_off = min(self.scroll_off, max_off)
        start = max(0, total - view_h - self.scroll_off)
        bounds = self._sel_bounds()
        for i, (text, style) in enumerate(lines[start:start + view_h]):
            row = top + i
            attr = _STYLE_ATTR.get(style, curses.A_NORMAL)
            _addstr(self.stdscr, row, 0, text, attr, cols - 1)
            # 捲動之後同一行會落在不同的螢幕列，所以對應表每次重畫都要重建
            self._rows[row] = text
            if hits[start + i]:
                self._hits[row] = hits[start + i]
            if bounds:
                lo, hi = self._row_span(row, bounds, cols - 1)
                if lo is not None:
                    # 反白是「重畫一次選到的那一段」，不是另一層——這樣寬字元的
                    # 起始欄由 col_slice 算，不必自己維護第二套座標。
                    sub_text, at = col_slice(text, lo, hi)
                    if sub_text:
                        _addstr(self.stdscr, row, at, sub_text,
                                attr | curses.A_REVERSE, cols - 1 - at)

    def _draw_stats(self, snap, y, cols) -> None:
        _addstr(self.stdscr, y, 0, build_stats_line(snap).ljust(cols),
                _STYLE_ATTR.get("meta"), cols)

    def _draw_hint(self, snap, y, cols) -> None:
        prefix = self._command_prefix()
        if prefix:
            matches = self.ctl.command_suggestions(prefix)
            if matches:
                shown = "  ".join(m.display for m in matches[:5])
                more = f" …+{len(matches) - 5}" if len(matches) > 5 else ""
                tip = "Tab 補全" if len(matches) > 1 else matches[0].summary
                _addstr(self.stdscr, y, 0, f"  {shown}{more}　（{tip}）".ljust(cols),
                        _STYLE_ATTR.get("hint"), cols)
                return
            _addstr(self.stdscr, y, 0,
                    f"  沒有以 {prefix} 開頭的指令（/help 看全部）".ljust(cols),
                    _STYLE_ATTR.get("err"), cols)
            return
        if snap.get("asking"):
            # 等答案是「現在輪到你」的狀態，提示列要蓋掉平常那串快捷鍵，
            # 不然使用者根本看不出來系統在等他（實際回報：「提示太不明顯了啦」）
            _addstr(self.stdscr, y, 0,
                    "  ▶ 模型在等你回答：↑↓ 選項 · Enter 送出 · 直接打字也可以"
                    .ljust(cols), _STYLE_ATTR.get("user") or curses.A_BOLD, cols)
            return
        if snap.get("busy"):
            _addstr(self.stdscr, y, 0,
                    "  回覆中仍可先輸入草稿（會保留） · Enter 暫不送出 · /stop 停止"
                    .ljust(cols), _STYLE_ATTR.get("hint"), cols)
            return
        hint = ("Enter送出 · Tab補全 · ↑↓/PgUp/PgDn捲動 · "
                "Ctrl+P模型 · Ctrl+L對話 · /help")
        # 滾輪關著時要讓人知道「可以框選」也知道「滾輪去哪了」——
        # 否則習慣用滾輪的人會以為壞掉。
        hint += (" · 終端機框選（滾輪/點開思考:/mouse）"
                 if not snap.get("mouse", False)
                 else " · 拖曳選取即複製 · 點一下展開思考")
        if self.scroll_off > 0:
            hint = f"[↑{self.scroll_off}行 PgDn回底] " + hint
        _addstr(self.stdscr, y, 0, ("  " + hint).ljust(cols),
                _STYLE_ATTR.get("hint"), cols)

    def _draw_input(self, snap, y0, input_rows, cur_row, input_h, cols) -> int:
        """畫輸入區，回傳可視起始行（供游標定位）。"""
        start = max(0, min(cur_row, len(input_rows) - input_h)) if \
            len(input_rows) > input_h else 0
        if cur_row >= start + input_h:
            start = cur_row - input_h + 1
        # 忙碌時仍是可編輯的輸入框。沙漏放在這裡會讓人以為鍵盤被鎖住；
        # 工作進度已改放在上方單行狀態。
        prompt = "❯ "
        for i in range(input_h):
            ri = start + i
            line = input_rows[ri] if ri < len(input_rows) else ""
            pfx = prompt if i == 0 else "  "
            _addstr(self.stdscr, y0 + i, 0, pfx + line, curses.A_NORMAL, cols)
        return start

    def _draw_overlay(self, rows, cols) -> None:
        ov = self.overlay
        titles = {"model": "選擇後端 / 模型（↑↓ 選，Enter 確定，Esc 取消）",
                  "skills": "選擇 skill（↑↓，Enter 套用，Esc 取消）",
                  "conv": "對話（↑↓，Enter 開啟，d 刪除，Esc 取消）",
                  "info": "說明（任意鍵關閉）",
                  "startup": "ccb tui（↑↓ 選，Enter 確定，Esc 直接開始）",
                  "ask": "模型想問你（↑↓ 選 · Enter 確定 · 或直接打字回答）",
                  "settings": ("設定（↑↓ 選，Enter 切換下一個值，Esc "
                               + ("回上一頁）" if self.from_startup else "關閉）"))}
        items = ov["items"]
        head = ov.get("head") or []          # 選項上方的環境摘要（啟動畫面用）
        box_w = min(cols - 4, 78)
        if ov["kind"] == "ask":
            # 問題本文放在選項上方，寬度要等到這裡才知道，所以在畫的時候才折行
            head = wrap_text(str(ov.get("question") or ""), box_w - 2)[:6]
        box_h = min(rows - 4, max(3, len(items) + len(head) + (3 if head else 2)))
        y0 = (rows - box_h) // 2
        x0 = (cols - box_w) // 2
        for r in range(box_h):
            _addstr(self.stdscr, y0 + r, x0, " " * box_w, curses.A_REVERSE, box_w)
        _addstr(self.stdscr, y0, x0 + 1, titles.get(ov["kind"], ""),
                curses.A_REVERSE | curses.A_BOLD, box_w - 2)
        top = y0 + 1
        if head:
            for line in head:
                _addstr(self.stdscr, top, x0 + 1, line, curses.A_REVERSE, box_w - 2)
                top += 1
            _addstr(self.stdscr, top, x0 + 1, "─" * (box_w - 2),
                    curses.A_REVERSE | curses.A_DIM, box_w - 2)
            top += 1
        view = box_h - (top - y0) - 1
        ov["scroll"] = max(0, min(ov.get("scroll", 0), max(0, len(items) - view)))
        if ov["sel"] < ov["scroll"]:
            ov["scroll"] = ov["sel"]
        elif ov["sel"] >= ov["scroll"] + view:
            ov["scroll"] = ov["sel"] - view + 1
        for i in range(view):
            ii = ov["scroll"] + i
            if ii >= len(items):
                break
            if ov["kind"] == "info":       # 純顯示，無選取游標
                _addstr(self.stdscr, top + i, x0 + 1, str(items[ii]),
                        curses.A_REVERSE, box_w - 2)
                continue
            label = self._overlay_label(ov["kind"], items[ii])
            attr = _STYLE_ATTR["sel"] if ii == ov["sel"] else curses.A_REVERSE
            marker = "▶ " if ii == ov["sel"] else "  "
            _addstr(self.stdscr, top + i, x0 + 1, marker + label, attr, box_w - 2)

    @staticmethod
    def _overlay_label(kind, item) -> str:
        if kind == "model":
            return item["label"]
        if kind == "skills":
            d = f" — {item['description']}" if item.get("description") else ""
            return f"{item['name']}{d}"
        if kind == "startup":
            return item["label"]
        if kind == "settings":
            return f"{item['label']}　{item['shown']}"
        if kind == "conv":
            if item.get("__new__"):
                return "＋ 新對話"
            return f"{item.get('title', '(空白)')}  ({item.get('count', 0)} 則)"
        return str(item)

    # ============================================================ 事件迴圈
    _ESC_MAP = {
        "[A": curses.KEY_UP, "OA": curses.KEY_UP,
        "[B": curses.KEY_DOWN, "OB": curses.KEY_DOWN,
        "[C": curses.KEY_RIGHT, "OC": curses.KEY_RIGHT,
        "[D": curses.KEY_LEFT, "OD": curses.KEY_LEFT,
        "[H": curses.KEY_HOME, "OH": curses.KEY_HOME, "[1~": curses.KEY_HOME,
        "[F": curses.KEY_END, "OF": curses.KEY_END, "[4~": curses.KEY_END,
        "[5~": curses.KEY_PPAGE, "[6~": curses.KEY_NPAGE, "[3~": curses.KEY_DC,
    }

    def _next_key(self):
        """讀一個鍵；自行組裝跳脫序列（防止分片的 [A 等漏成文字，SSH 下更穩）。"""
        key = self.stdscr.get_wch()          # 可能 raise curses.error（timeout）
        if key == curses.KEY_MOUSE:
            # 未用 mousemask：ncurses 把 CSI< 前綴回成 KEY_MOUSE，參數（64;10;5M）
            # 以逐字元漏出，這裡自己收齊參數再判滾輪（連 button5 向下也吃得到）。
            return self._read_mouse_params()
        if key != "\x1b":
            return key
        seq = ""
        self.stdscr.nodelay(True)
        try:
            for _ in range(16):
                try:
                    k = self.stdscr.get_wch()
                except curses.error:
                    break
                if isinstance(k, int):
                    break
                seq += k
                # SGR 滑鼠序列以 M/m 結尾（[<Cb;Cx;Cy M）；一般鍵序列以字母/~ 結尾
                if k in "Mm" and seq.startswith("[<"):
                    break
                if (k.isalpha() or k == "~") and not seq.startswith("[<"):
                    break
        finally:
            self.stdscr.timeout(60)          # 還原有 timeout 的阻塞
        if seq.startswith("[<") and seq[-1:] in "Mm":   # SGR 滑鼠（含滾輪）
            return self._sgr_mouse(seq)
        if seq == "[200~":
            return _PASTE_BEGIN
        if seq == "[201~":
            return _PASTE_FINISH
        return self._ESC_MAP.get(seq, "\x1b")   # 未知序列 → 當作 Esc

    def _read_mouse_params(self):
        """KEY_MOUSE 之後，收齊漏出的 SGR 參數（如 64;10;5M）再判是什麼事件。"""
        seq = ""
        self.stdscr.nodelay(True)
        try:
            for _ in range(24):
                try:
                    k = self.stdscr.get_wch()
                except curses.error:
                    break
                if isinstance(k, int):
                    break
                seq += k
                if k in "Mm":
                    break
        finally:
            self.stdscr.timeout(60)
        return self._mouse_event(seq)

    @staticmethod
    def _sgr_mouse(seq: str):
        return _View._mouse_event(seq[2:])

    @staticmethod
    def _mouse_event(params: str):
        """SGR 滑鼠參數 `Cb;Cx;Cy` 加結尾 M(按下)/m(放開) → 內部事件。

        座標是 1 起算，轉成 curses 的 0 起算再往外傳。
        """
        final = params[-1:]
        bits = (params[:-1] if final in "Mm" else params).split(";")
        try:
            cb = int(bits[0])
        except (ValueError, IndexError):
            return _MOUSE_IGNORE
        # 滾輪：bit6(64) 標示滾輪；最低位 0=上、1=下（可帶 Ctrl/Shift 等修飾位）
        if cb & 0x40:
            return _WHEEL_DOWN if (cb & 1) else _WHEEL_UP
        if cb & 0x03:
            return _MOUSE_IGNORE          # 中鍵/右鍵不管
        try:
            x, y = int(bits[1]) - 1, int(bits[2]) - 1
        except (ValueError, IndexError):
            return _MOUSE_IGNORE
        if final == "m":
            return (_RELEASE, x, y)
        # bit5(32)：按著左鍵移動 = 拖曳；沒有這個位元就是剛按下去
        return ((_DRAG if cb & 0x20 else _PRESS), x, y)

    def loop(self) -> None:
        self.stdscr.timeout(60)
        while not self.ctl.should_quit:
            try:
                # 每一圈都要消化。**背景執行緒排的請求（例如模型在問問題）不會等到
                # 使用者按鍵**——原本只在 _submit() 之後消化，於是提問卡片要等到
                # 使用者自己送出點什麼才會冒出來，看起來就像根本沒有卡片。
                self._apply_view_requests()
                if self.dirty.is_set() or self.ctl.busy:
                    self.dirty.clear()
                    if self.ctl.busy:
                        self.frame += 1
                    self.draw()
            except KeyboardInterrupt:
                # Ctrl+C 可能落在畫面重繪，而不只落在下面的讀鍵盤階段。
                # 兩處都走同一條正常停止/退出流程，才不會洩出 traceback。
                self._on_ctrl_c()
                continue
            try:
                key = self._next_key()
            except curses.error:
                continue
            except KeyboardInterrupt:
                self._on_ctrl_c()
                continue
            if key is _PASTE_BEGIN:
                self.pasting = True
                continue
            if key is _PASTE_FINISH:
                self.pasting = False
                self.dirty.set()
                continue
            if key == _MOUSE_IGNORE:
                continue
            if isinstance(key, tuple) and key and key[0] in _MOUSE_KINDS:
                self._on_mouse(*key)
                continue
            # 其他任何操作（打字、捲動）都讓選取失效——列會位移，反白就對不上了
            if self._sel or self._press:
                self._sel = self._press = None
                self._dragging = False
                self.dirty.set()
            if key in (_WHEEL_UP, _WHEEL_DOWN):
                self._on_wheel(1 if key == _WHEEL_UP else -1)
            elif self.overlay:
                self._handle_overlay_key(key)
            else:
                self._handle_key(key)

    def _on_wheel(self, direction: int) -> None:
        if self.overlay and self.overlay["kind"] != "info":
            n = len(self.overlay["items"])
            if n:
                self.overlay["sel"] = (self.overlay["sel"] - direction) % n
        else:
            self.scroll_off = max(0, self.scroll_off + direction * 3)  # 上=看更舊
        self.dirty.set()

    # ------------------------------------------------ 滑鼠：點擊與框選
    def _on_mouse(self, kind: str, x: int, y: int) -> None:
        """按下→放開＝點擊；按下→移動→放開＝框選。兩者是同一組事件的兩種結局。

        浮層開著時整組都不處理：底下那些列的座標已經不代表原來的東西了。
        """
        if self.overlay:
            self._press, self._sel, self._dragging = None, None, False
            return
        if kind == _PRESS:
            self._press = (y, x)
            self._dragging = False
            if self._sel:                 # 開始新的一次操作，舊的反白先清掉
                self._sel = None
                self.dirty.set()
        elif kind == _DRAG:
            if self._press is None:
                return
            if not self._dragging and (y, x) == self._press:
                return                    # 還在原地，先不算拖曳
            self._dragging = True
            self._sel = (self._press, (y, x))
            self.dirty.set()
        elif kind == _RELEASE:
            if self._press is None:
                return
            if self._dragging:
                self._copy_selection()
            else:
                self._toggle_at(y)
            self._press, self._dragging = None, False

    def _toggle_at(self, row: int) -> None:
        """點擊只有座標、沒有元件，所以靠 `_hits`（畫的時候記下的列→目標）對應。

        點在沒有目標的地方就什麼都不做——不要順手把它當成「關掉浮層」之類的
        額外行為，那會讓誤觸變成破壞性操作。
        """
        target = self._hits.get(row)
        if not target:
            return
        if target.startswith(IMAGE_HIT_PREFIX):
            self._open_image(target[len(IMAGE_HIT_PREFIX):])
        else:
            self.ctl.toggle_thinking_block(target)
        self.dirty.set()

    def _sel_bounds(self):
        """把兩端正規化成 (起, 迄)，迄的欄位是**開區間**（含游標所在那一格）。"""
        if not self._sel:
            return None
        a, b = self._sel
        if b < a:
            a, b = b, a
        return a, (b[0], b[1] + 1)

    @staticmethod
    def _row_span(row: int, bounds, width: int):
        """這一列被選到的欄位範圍 (lo, hi)；沒被選到回 (None, None)。"""
        (r1, c1), (r2, c2) = bounds
        if row < r1 or row > r2:
            return None, None
        if r1 == r2:
            return c1, c2
        if row == r1:
            return c1, width
        if row == r2:
            return 0, c2
        return 0, width

    def _selected_text(self) -> str:
        bounds = self._sel_bounds()
        if not bounds:
            return ""
        (r1, _), (r2, _) = bounds
        out = []
        for row in range(r1, r2 + 1):
            text = self._rows.get(row, "")
            lo, hi = self._row_span(row, bounds, display_width(text))
            if lo is None:
                continue
            out.append(col_slice(text, lo, hi)[0].rstrip())
        return "\n".join(out).strip("\n")

    def _copy_selection(self) -> None:
        """放開左鍵就複製。多一步「按 Ctrl+C 才複製」只會讓人以為沒選到。"""
        text = self._selected_text()
        problem = commands_mod.copy_to_clipboard(text)
        self.ctl.notify(problem or f"已複製 {len(text)} 字元到剪貼簿")
        self.dirty.set()

    def _on_ctrl_c(self) -> None:
        if self.overlay:
            self.overlay = None
        elif self.ctl.busy:
            self.ctl.stop()
        else:
            self.ctl.request_quit()
        self.dirty.set()

    # ------------------------------------------------ 主輸入
    def _handle_key(self, key) -> None:
        if isinstance(key, int):
            self._handle_special(key)
            self.dirty.set()
            return
        if key == "\r" or key == curses.KEY_ENTER:
            # 貼上的內容裡的換行是「換行」，不是「送出」——
            # 否則貼一段程式碼進來會被切成好幾則訊息分別送出去。
            if self.pasting:
                self.inp.newline()
            else:
                self._submit()
        elif key == "\n":                 # Ctrl+J：換行
            self.inp.newline()
        elif key in ("\x7f", "\b"):
            self.inp.backspace()
        elif key == "\x03":               # Ctrl+C
            self._on_ctrl_c(); return
        elif key == "\x10":               # Ctrl+P：模型選單
            self._open_overlay("model")
        elif key == "\x0b":               # Ctrl+K：skill 選單
            self._open_overlay("skills")
        elif key == "\x0c":               # Ctrl+L：對話清單
            self._open_overlay("conv")
        elif key == "\x0f":               # Ctrl+O：開最新圖
            self._open_latest_image()
        elif key == "\t":                 # Tab：補全斜線指令
            self._complete_command()
        elif key == "\x15":               # Ctrl+U：清空輸入
            self.inp.clear()
        elif key == "\x01":               # Ctrl+A：行首
            self.inp.home()
        elif key == "\x05":               # Ctrl+E：行尾
            self.inp.end()
        elif key.isprintable():
            self.inp.insert(key)
        self.dirty.set()

    def _command_prefix(self) -> str | None:
        """輸入框正在打一個還沒帶參數的斜線指令時，回傳那段前綴。"""
        text = self.inp.text
        if not text.startswith("/") or "\n" in text or " " in text:
            return None
        return text

    def _complete_command(self) -> None:
        prefix = self._command_prefix()
        if prefix is None:
            return
        matches = self.ctl.command_suggestions(prefix)
        if not matches:
            return
        if len(matches) == 1:
            target = matches[0].name
        else:
            # 多個候選：補到共同前綴為止（跟 shell 的 Tab 行為一致）
            target = _common_prefix([m.name for m in matches])
            if len(target) <= len(prefix):
                return
        self.inp.clear()
        for ch in target:
            self.inp.insert(ch)

    def _handle_special(self, key) -> None:
        if key in (curses.KEY_BACKSPACE, 127, 8):
            self.inp.backspace()
        elif key in (curses.KEY_ENTER,):
            self._submit()
        elif key == curses.KEY_LEFT:
            self.inp.left()
        elif key == curses.KEY_RIGHT:
            self.inp.right()
        elif key == curses.KEY_UP:
            # inp.up() 只在**邏輯行之間**移動，沒有換行時它本來就什麼都不做——
            # 所以拿來捲動是免費的。配合 alternate scroll，滾輪也走這條路。
            if "\n" in self.inp.text:
                self.inp.up()
            else:
                self.scroll_off += 3
        elif key == curses.KEY_DOWN:
            if "\n" in self.inp.text:
                self.inp.down()
            else:
                self.scroll_off = max(0, self.scroll_off - 3)
        elif key == curses.KEY_HOME:
            self.inp.home()
        elif key == curses.KEY_END:
            self.inp.end()
        elif key == curses.KEY_DC:
            self.inp.delete()
        elif key == curses.KEY_PPAGE:
            self.scroll_off += 5
        elif key == curses.KEY_NPAGE:
            self.scroll_off = max(0, self.scroll_off - 5)

    def _submit(self) -> None:
        text = self.inp.text.strip()
        if not text:
            return
        # 模型正在等答案時，這一行就是答案——不能被「回覆進行中」擋下來。
        # 擋掉的話使用者根本沒辦法用打字回答（實際踩過）。
        if (self.ctl.busy and not text.startswith("/")
                and not self.ctl.pending_question):
            self.ctl.notices.append("回覆進行中，訊息已保留；請 /stop 或待完成後再送")
            self.dirty.set()
            return
        self.inp.clear()
        self.scroll_off = 0
        self.ctl.handle_input(text)
        self._apply_view_requests()

    def _apply_view_requests(self) -> None:
        """執行只有檢視層做得到的事（controller 用 request_view 排隊）。"""
        for kind, payload in self.ctl.take_view_requests():
            if kind == "overlay":
                if payload == "help":
                    self.overlay = {"kind": "info", "items": self.ctl.help_lines(),
                                    "sel": 0, "scroll": 0}
                elif payload == "settings":
                    self.open_settings()
                else:
                    self._open_overlay(str(payload))
            elif kind == "info":
                self.overlay = {"kind": "info", "items": list(payload or []),
                                "sel": 0, "scroll": 0}
            elif kind == "ask":
                # 模型在問問題：把選項擺成浮層。不想選就直接打字——
                # controller.handle_input() 會把那一行當成答案（R-H25）。
                data = payload if isinstance(payload, dict) else {}
                options = [str(o) for o in (data.get("options") or [])]
                self.overlay = {"kind": "ask", "sel": 0, "scroll": 0,
                                "question": str(data.get("question") or ""),
                                "items": options + ["（自己打字回答）"]}
                self.inp.clear()
            elif kind == "ask_done":
                if self.overlay and self.overlay.get("kind") == "ask":
                    self.overlay = None
            elif kind == "input":
                self.inp.clear()
                for ch in str(payload):
                    if ch == "\n":
                        self.inp.newline()
                    else:
                        self.inp.insert(ch)
            elif kind == "mouse":
                set_mouse_reporting(bool(payload))
        self.dirty.set()

    # ------------------------------------------------ 選單輸入
    def _back_to_startup(self) -> None:
        """子選單關閉後，如果是從啟動畫面進來的就回去。"""
        if self.from_startup:
            self.from_startup = False
            self.open_startup()

    def open_settings(self) -> None:
        """設定浮層。Enter 就地切到下一個值、不關閉——調設定通常要連調好幾項。"""
        self.overlay = {"kind": "settings", "items": self.ctl.settings_items(),
                        "sel": 0, "scroll": 0,
                        "head": ["改動立刻套用並寫進 .ai-shared/config.json，"
                                 "只影響這個資料夾"]}
        self.dirty.set()

    def open_startup(self) -> None:
        """啟動畫面：先讓人看清楚「在哪個資料夾、用哪個 AI、要接哪個對話」。

        原本 ccb tui 一開就直接載入最近的對話、什麼都不問——很容易在不知情的
        情況下接續一段不相干的舊對話（而且舊版連目前用哪個後端都沒顯示）。
        """
        self.overlay = {"kind": "startup",
                        "head": self.ctl.startup_info(),
                        "items": self.ctl.startup_choices(),
                        "sel": 0, "scroll": 0}
        self.dirty.set()

    def _open_overlay(self, kind) -> None:
        if kind == "model":
            items = self.ctl.model_choices()
        elif kind == "skills":
            items = self.ctl.skill_choices()
            if not items:
                self.ctl.notices.append(
                    "此模式無可用 skill（請先 /claude 或 /codex 切到後端）")
                self.dirty.set()
                return
        else:  # conv
            items = [{"__new__": True}] + self.ctl.list_conversations()
        self.overlay = {"kind": kind, "items": items, "sel": 0, "scroll": 0}
        self.dirty.set()

    def _handle_overlay_key(self, key) -> None:
        ov = self.overlay
        if ov["kind"] == "info":          # 任意鍵關閉
            self.overlay = None
            self._back_to_startup()
            self.dirty.set()
            return
        if ov["kind"] == "ask":
            # 提問浮層是**選項的快捷方式**，不是模態視窗：卡片自己不處理的按鍵
            # 一律照常進輸入框。不放行的話使用者會發現打字整個被吃掉。
            if not self._ask_key(key):
                self._handle_key(key)
            self.dirty.set()
            return          # 一定要 return——底下那段也認 ↑↓，會再動一次游標
        n = len(ov["items"])
        if key in (curses.KEY_UP,) or key == "\x10":
            ov["sel"] = (ov["sel"] - 1) % n
        elif key in (curses.KEY_DOWN,) or key == "\x0e":
            ov["sel"] = (ov["sel"] + 1) % n
        elif key in ("\r", "\n", curses.KEY_ENTER):
            self._overlay_select()
        elif key in ("\x1b", "\x03"):     # Esc / Ctrl+C
            self.overlay = None
            self._back_to_startup()
        elif key in ("d", "D", curses.KEY_DC) and ov["kind"] == "conv":
            self._overlay_delete()
        self.dirty.set()

    def _ask_key(self, key) -> bool:
        """提問浮層自己處理的按鍵；其餘回 False 交還給輸入框。"""
        ov = self.overlay
        if key in (curses.KEY_UP, curses.KEY_DOWN):
            step = -1 if key == curses.KEY_UP else 1
            ov["sel"] = (ov["sel"] + step) % len(ov["items"])
            return True
        if key in ("\r", "\n", curses.KEY_ENTER):
            # 已經打了字就送那段字；沒打字才算「選了游標上那一項」
            if self.inp.text.strip():
                return False
            self._overlay_select()
            return True
        if key == "\x1b":                 # Esc：收起卡片，但問題還在等
            self.overlay = None
            self.ctl.notify("卡片收起來了，直接打字回答就好")
            return True
        return False

    def _overlay_select(self) -> None:
        ov = self.overlay
        item = ov["items"][ov["sel"]]
        kind = ov["kind"]
        if kind == "ask":
            self.overlay = None
            # 最後一項是「自己打字」——關掉浮層就好，下一行輸入就是答案
            if ov["sel"] < len(ov["items"]) - 1:
                self.ctl.answer_question(str(item))
            self.dirty.set()
            return
        if kind == "settings":
            # 不關閉：調設定通常要連調好幾項，每次都重開很煩
            self.ctl.cycle_setting(item["key"])
            self._apply_view_requests()          # 例如滑鼠回報要立刻切換
            ov["items"] = self.ctl.settings_items()
            self.overlay = ov
            self.dirty.set()
            return
        self.overlay = None
        if kind == "model":
            self.ctl.apply_choice(item["mode"], item["model"])
            self._back_to_startup()      # 換完 AI 回啟動畫面，還沒選對話
        elif kind == "skills":
            self.inp.set(self.ctl.skill_prefix(item["name"]) + self.inp.text)
            self.inp.end()
        elif kind == "conv":
            # 這裡是真的挑好對話了，就進去，不要再回啟動畫面
            self.from_startup = False
            if item.get("__new__"):
                self.ctl.new_conversation()
            else:
                self.ctl.select_conversation(item["id"])
            self.scroll_off = 0
        elif kind == "startup":
            action = item["action"]
            # 「開新對話 / 繼續」是**決定了對話**；「選其他對話 / 換 AI / 設定」
            # 只是中途繞路，關掉之後要回到這個畫面重新選。
            self.from_startup = action in ("pick", "model", "settings")
            if action == "new":
                if self.ctl.conv.messages:      # 目前已是空白對話就別再開一個
                    self.ctl.new_conversation()
                self.scroll_off = 0
            elif action == "pick":
                self._open_overlay("conv")
            elif action == "model":
                self._open_overlay("model")
            elif action == "settings":
                self.open_settings()
            elif action == "resume" and item.get("id") != self.ctl.conv.id:
                self.ctl.select_conversation(item["id"])
                self.scroll_off = 0
            # 其餘的 "resume"：目前載入的就是那個對話，關掉浮層即可

    def _overlay_delete(self) -> None:
        ov = self.overlay
        item = ov["items"][ov["sel"]]
        if item.get("__new__"):
            return
        self.ctl.delete_conversation(item["id"])
        ov["items"] = [{"__new__": True}] + self.ctl.list_conversations()
        ov["sel"] = min(ov["sel"], len(ov["items"]) - 1)

    def _open_latest_image(self) -> None:
        snap = self.ctl.snapshot()
        pending = snap.get("pending") or {}
        preview = pending.get("preview") if isinstance(pending, dict) else None
        rel = (preview.get("image")
               if isinstance(preview, dict) else None)
        if not rel:
            direct_preview = snap.get("image_preview")
            rel = (direct_preview.get("image")
                   if isinstance(direct_preview, dict) else None)
        if not rel:
            for msg in reversed(snap["messages"]):
                if msg.get("images"):
                    rel = msg["images"][-1]
                    break
        if not rel:
            self.ctl.notices.append("目前沒有可開啟的圖片")
            self.dirty.set()
            return
        self._open_image(rel)

    def _open_image(self, rel: str) -> None:
        path = self.ctl.image_abspath(rel)
        opener = image_opener()
        if opener is None:
            # 開不了至少要讓人拿得到路徑，不然圖等於不存在
            self.ctl.notices.append(f"這台機器沒有開圖指令，檔案在：{path}")
            self.dirty.set()
            return
        try:
            subprocess.Popen(opener + [str(path)],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.ctl.notices.append(f"已開啟 {rel}")
        except OSError as exc:
            self.ctl.notices.append(f"開圖失敗（{exc}）：{path}")
        self.dirty.set()


def _main(stdscr, project: Project, splash: bool | None = None) -> None:
    _set_cursor_visible()
    curses.nonl()          # 不把 CR 譯成 NL：Enter=\r（送出）、Ctrl+J=\n（換行）可區分
    try:
        curses.set_escdelay(25)   # 預設 1000ms 會讓按 Esc 後的下一鍵被吞掉
    except (curses.error, AttributeError):
        pass
    stdscr.keypad(True)
    _init_colors()
    ctl = TuiController(project)
    # 滑鼠預設**關閉**。開啟 X11 滑鼠回報（?1000h）之後，終端機的左鍵
    # 按下/放開會被程式吃掉，使用者就無法框選複製——而「複製 AI 的回覆」
    # 是聊天工具的核心需求，比滾輪重要。要滾輪、或想點開收合的思考，用
    # /mouse 打開（多數終端機仍可按住 Option/Fn/Shift 臨時框選）。
    set_mouse_reporting(ctl.mouse_enabled)
    set_bracketed_paste(True)
    set_alt_scroll(True)
    view = _View(stdscr, ctl)
    if ctl.show_startup if splash is None else splash:
        view.open_startup()
    try:
        view.loop()
    finally:
        # 關閉 TUI 時要同時收掉 running 與 queued 圖片工作；
        # daemon worker 本身不夠，mflux 子行程可能在 Python 離開後繼續吃 GPU。
        from .. import imagejobs
        ctl.stop()
        from ..jobs.shutdown import drain_shutdown
        drain_shutdown(ctl.jobs)
        set_alt_scroll(False)
        set_bracketed_paste(False)
        set_mouse_reporting(False)
