"""TUI 的純渲染輔助（不含 curses，可獨立測試）。

curses 對中日韓寬字元的換行不會自己算寬度，所以這裡自己算：
East Asian Wide/Fullwidth 與常見 emoji 視為寬度 2，其餘 1。
"""

from __future__ import annotations

import re
import unicodedata

# 常見 emoji / 符號區段（粗略，用於換行寬度估算）
_WIDE_RANGES = (
    (0x1100, 0x115F), (0x2E80, 0x303E), (0x3041, 0x33FF), (0x3400, 0x4DBF),
    (0x4E00, 0x9FFF), (0xA000, 0xA4CF), (0xAC00, 0xD7A3), (0xF900, 0xFAFF),
    (0xFE30, 0xFE4F), (0xFF00, 0xFF60), (0xFFE0, 0xFFE6),
    (0x1F300, 0x1FAFF), (0x2600, 0x27BF),
)


def char_width(ch: str) -> int:
    """單一字元的終端顯示寬度（0/1/2）。"""
    if not ch:
        return 0
    # 零寬字元：組合記號、格式字元(Cf，如 ZWSP/ZWNJ/ZWJ/BOM)、變體選擇子(Mn/Me)
    if unicodedata.combining(ch) or unicodedata.category(ch) in ("Mn", "Me", "Cf"):
        return 0
    code = ord(ch)
    if unicodedata.east_asian_width(ch) in ("W", "F"):
        return 2
    for lo, hi in _WIDE_RANGES:
        if lo <= code <= hi:
            return 2
    return 1


def _text(value) -> str:
    """Tolerate legacy/non-string trace values without crashing curses."""
    if isinstance(value, str):
        return value
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value[:65_536].decode("utf-8", "replace") \
            + ("…（bytes 截斷）" if len(value) > 65_536 else "")
    try:
        return str(value)
    except Exception:  # pragma: no cover - hostile legacy object's __str__
        return f"<{type(value).__name__}>"


def display_width(s: str) -> int:
    return sum(char_width(c) for c in _text(s))


def _bounded_prefix(text: str, width: int) -> tuple[str, bool]:
    """回傳塞得進 ``width`` 的前綴，以及是否還有內容被省略。

    收合列只需要知道螢幕上放得下的那一小段，不能為了判斷是否超寬而掃過
    整則工具輸出。字元數上限也防止大量零寬字元讓這個判斷退化成全字串掃描。
    """
    text = _text(text)
    width = max(0, width)
    char_limit = max(64, width * 4 + 1)
    out: list[str] = []
    used = 0
    for index, ch in enumerate(text):
        if index >= char_limit:
            return "".join(out), True
        ch_width = char_width(ch)
        if used + ch_width > width:
            return "".join(out), True
        out.append(ch)
        used += ch_width
    return text, False


def wrap_text(text: str, width: int) -> list[str]:
    """依顯示寬度換行，保留原有換行；寬字元不會被切半。"""
    text = _text(text)
    if width < 1:
        width = 1
    lines: list[str] = []
    for raw in text.split("\n"):
        if raw == "":
            lines.append("")
            continue
        cur = ""
        cur_w = 0
        for ch in raw:
            w = char_width(ch)
            # cur 非空才換行；避免「首字元就比 width 寬」時多出一條空行
            if cur and cur_w + w > width:
                lines.append(cur)
                cur, cur_w = "", 0
            cur += ch
            cur_w += w
        lines.append(cur)
    return lines


def col_slice(text: str, lo: int, hi: int) -> tuple[str, int]:
    """取顯示欄位 [lo, hi) 範圍內的子字串，回傳 (子字串, 它實際的起始欄)。

    框選是用「螢幕座標」講話的，但字串是用「字元」存的——CJK 一個字佔兩欄，
    兩者不能直接當索引用。寬字元也不切半：只要跟範圍有交集就整個算進來，
    所以實際起始欄可能比 lo 小一格（呼叫端畫反白時要用回傳的那個欄位）。
    """
    out, start, col = "", None, 0
    for ch in text:
        w = char_width(ch)
        if col < hi and col + w > lo:
            if start is None:
                start = col
            out += ch
        col += w
        if col >= hi:
            break
    return out, (start if start is not None else min(lo, col))


def _activity_line(text: str) -> tuple[str, str]:
    """一則活動 → (要顯示的文字, 樣式)。

    思考（💭 開頭）本身就有記號了，再加一個 ⚙ 會變成「⚙ 💭 …」很醜，
    而且思考跟工具是兩種不同的東西，視覺上該分得開。
    """
    text = _text(text)
    if text.startswith("💭"):
        return text, "hint"
    return f"⚙ {text}", "meta"


_BLANK_RUN = re.compile(r"\n{3,}")


def _tidy(text: str) -> str:
    """把模型吐出來的連續空行壓成一個。

    它常在工具呼叫前後多打好幾個換行，畫面上就是一大片空白，
    看起來像壞掉（實際回報：「還可以看到不開看的地方」）。
    """
    return _BLANK_RUN.sub("\n\n", _text(text).strip())


def _is_thinking(value: str) -> bool:
    return _text(value).startswith("💭")


# 點擊目標的命名空間：思考區塊用 `ts#序號`，圖片用這個前綴加相對路徑。
IMAGE_HIT_PREFIX = "img:"
WINDOW_HIT_PREFIX = "window:"
# 長活動（例如 run_bash 的整段 heredoc）收合成一行時，尾巴要講怎麼看全文
_MORE_CLICK = "…（點一下展開）"
_MORE_PLAIN = "…"
_EXPANDED_WINDOW_LINES = 200
_EXPANDED_WINDOW_CHARS = 32_768


def wrap_text_window(text: str, width: int, *, start: int = 0,
                     max_lines: int = _EXPANDED_WINDOW_LINES,
                     max_chars: int = _EXPANDED_WINDOW_CHARS) \
        -> tuple[list[str], int, bool]:
    """Wrap one bounded character window and return (lines, next, has_more)."""
    value = _text(text)
    width = max(1, int(width))
    index = max(0, min(int(start), len(value)))
    hard_end = min(len(value), index + max(1, int(max_chars)))
    lines: list[str] = []
    current: list[str] = []
    current_width = 0
    while index < hard_end and len(lines) < max(1, int(max_lines)):
        char = value[index]
        if char == "\n":
            lines.append("".join(current))
            current, current_width = [], 0
            index += 1
            continue
        width_of_char = char_width(char)
        if current and current_width + width_of_char > width:
            lines.append("".join(current))
            current, current_width = [], 0
            continue
        current.append(char)
        current_width += width_of_char
        index += 1
    if current and len(lines) < max(1, int(max_lines)):
        lines.append("".join(current))
    return lines, index, index < len(value)


def image_line(rel: str, clickable: bool) -> str:
    """圖片那一行的文字。

    終端機嵌不了圖，所以這一行是使用者**唯一**能拿到圖的入口——一定要講清楚
    怎麼打開它（實際回報：「他圖片放在哪裡 我要怎麼看」）。
    """
    how = "點一下開啟" if clickable else "Ctrl+O 開最新一張"
    return f"🖼 圖片：{_text(rel)}（{how}）"


def preview_line(rel: str, step, total, clickable: bool) -> str:
    """進行中 stepwise 預覽；和最終圖片使用相同的安全開圖入口。"""
    count = str(step or "?") + (f"/{total}" if total else "")
    how = "點一下開啟" if clickable else "Ctrl+O 開啟"
    return f"🖼 逐步預覽 {count}：{rel}（{how}）"


def activity_key(msg: dict, ordinal: int) -> str:
    """一則活動的識別鍵。跟思考共用同一個「已展開」集合，用 `a` 區隔序號。"""
    ts = msg.get("ts")
    return f"{ts:.6f}#a{ordinal}" if isinstance(ts, (int, float)) else f"p#a{ordinal}"


def thinking_key(msg: dict, ordinal: int) -> str:
    """一段思考的識別鍵。

    用訊息的 `ts` 而不是它在清單裡的索引：/compact、/rewind、切換對話都會
    讓索引整批位移，用索引當鍵的話「點開的是 A、位移後展開的是 B」。
    進行中的回覆還沒有 ts，用 `p` 佔位，`assistant_done` 時再接到真正的 ts。
    """
    ts = msg.get("ts")
    return f"{ts:.6f}#{ordinal}" if isinstance(ts, (int, float)) else f"p#{ordinal}"


def artifact_key(msg: dict) -> str:
    """匯入 artifact 的識別鍵。跟思考／活動共用「已展開」集合，用 #art 區隔避免撞號。"""
    ts = msg.get("ts")
    return f"{ts:.6f}#art" if isinstance(ts, (int, float)) else "p#art"


def _render_body(add, msg: dict, expand_thinking: bool = False,
                 live: bool = False, expanded=frozenset(),
                 clickable: bool = False,
                 activity_windows: dict | None = None) -> None:
    """畫一則 AI 回覆的內容。

    有 parts（時間序）就照順序交錯畫——思考、工具、說明本來就是交替發生的，
    分成「活動全部在上、文字全部在下」會讓人完全對不起來哪段思考對應哪句話。
    舊對話沒有 parts，退回舊的分段畫法。

    **連續的思考預設收合成一行。** Qwen 開了思考模式會吐幾十上百行，
    全部展開會把前面的對話整個推出畫面（實際回報：「介面壞了，看不到之前的」）。
    回覆進行中時額外顯示最新那一行，讓人看得出它還在動。

    收合成的那一行**是可以點的**（`expanded` 是被點開的區塊鍵集合）——
    /think 是整場對話的總開關，想看的往往只是眼前這一段。
    """
    ordinal = 0
    act_ordinal = 0

    windows = activity_windows if isinstance(activity_windows, dict) else {}

    def draw_act(value: str) -> None:
        """一則活動。太長就收合成一行，點一下看全文（R-U20b）。

        指令與 prompt 是使用者最想看全文的東西，但攤開來會把對話推出畫面——
        跟思考同一個取捨，所以用同一套機制。
        """
        nonlocal act_ordinal
        line, style = _activity_line(_text(value))
        key = activity_key(msg, act_ordinal)
        act_ordinal += 1
        open_ = key in expanded
        add(line, style, indent="  ", hit=key, collapse=not open_,
            window_key=key if open_ else None,
            window_start=windows.get(key, 0))

    def draw_block(block: list[str]) -> None:
        nonlocal ordinal
        key = thinking_key(msg, ordinal)
        ordinal += 1
        _render_thinking(add, block, expand_all=expand_thinking,
                         open_=key in expanded, live=live, key=key,
                         clickable=clickable)

    parts = msg.get("parts")
    if isinstance(parts, list) and parts:
        index = 0
        while index < len(parts):
            part = parts[index]
            if not isinstance(part, dict):
                draw_act(part)
                index += 1
                continue
            kind, value = part.get("t"), _text(part.get("v", ""))
            if kind == "act" and _is_thinking(value):
                block = []
                while index < len(parts):
                    candidate = parts[index]
                    if not isinstance(candidate, dict) \
                            or candidate.get("t") != "act" \
                            or not _is_thinking(candidate.get("v", "")):
                        break
                    block.append(_text(candidate.get("v", "")))
                    index += 1
                draw_block(block)
                continue
            if kind == "act":
                draw_act(value)
            elif kind == "img":
                add(image_line(value, clickable), "img", indent="  ",
                    hit=IMAGE_HIT_PREFIX + value)
            elif value.strip():
                add(_tidy(value), "text", indent="  ")
            index += 1
        return
    activities = (msg.get("activities")
                  if isinstance(msg.get("activities"), list) else [])
    thinking = [_text(a) for a in activities if _is_thinking(a)]
    if thinking:
        draw_block(thinking)
    for act in activities:
        if _is_thinking(act):
            continue
        draw_act(_text(act))
    if (msg.get("text") or "").strip():
        add(_tidy(msg["text"]), "text", indent="  ")
    for rel in (msg.get("images") or []):
        rel = _text(rel)
        add(image_line(rel, clickable), "img", indent="  ",
            hit=IMAGE_HIT_PREFIX + rel)


def _render_thinking(add, block: list[str], *, expand_all: bool, open_: bool,
                     live: bool, key: str | None = None,
                     clickable: bool = False) -> None:
    """一段連續的思考：展開就全畫，收合就一行可點的摘要。

    `expand_all`（/think）是整場對話的總開關，維持舊行為：全部攤開、不畫摘要行。
    沒開總開關時，每一段各自收合，摘要行帶著自己的識別鍵給點擊用。

    摘要文字會照當下能不能點而變：滑鼠回報關著時點了也沒反應，所以那時候要
    告訴使用者先 /mouse——提示必須是當下為真的那一句，不能寫個做不到的操作。
    """
    if not block:
        return
    if expand_all:
        for line in block:
            add(line, "hint", indent="  ")
        return
    if open_:
        how = "點一下收合" if clickable else "/mouse 後點一下收合"
    else:
        how = "點一下展開" if clickable else "/think 展開，/mouse 後可點"
    add(f"💭 思考 {len(block)} 段（{how}）", "hint", indent="  ", hit=key)
    if open_:
        for line in block:
            add(line, "hint", indent="  ")
        return
    if live:
        # 進行中時給一行最新的，讓人看得出它還在想，而不是卡住了
        latest = block[-1].lstrip("💭 ").strip()
        if latest:
            add(f"   … {latest[:70]}", "hint", indent="  ", hit=key)


def _backend_label(b: str) -> str:
    return {"claude": "Claude", "codex": "Codex", "qwen": "Qwen"}.get(b, b)


def build_lines(snapshot: dict, width: int) -> list[tuple[str, str]]:
    """把對話狀態攤平成 (文字, 樣式) 清單，供捲動區逐行繪製。

    樣式："user" / "claude" / "codex" / "qwen" / "meta" / "err" / "img" / "text"。
    """
    return build_lines_with_hits(snapshot, width)[0]


def build_lines_with_hits(
        snapshot: dict, width: int) -> tuple[list[tuple[str, str]], list[str | None]]:
    """同 `build_lines`，另外回傳等長的「每一行點到誰」清單（沒有就是 None）。

    curses 沒有元件樹，滑鼠事件只有 (x, y)，所以想讓某一行可點，就得在攤平的
    同時把「這一行屬於哪個東西」記下來，畫的時候再對應到螢幕列。
    """
    out: list[tuple[str, str]] = []
    hits: list[str | None] = []
    expanded = frozenset(snapshot.get("expanded_thinking") or ())
    clickable = bool(snapshot.get("mouse"))

    def add(text: str, style: str, indent: str = "", hit: str | None = None,
            collapse: bool = False, window_key: str | None = None,
            window_start=0):
        text = _text(text)
        avail = max(1, width - len(indent))
        if collapse:
            _, clipped = _bounded_prefix(text, avail)
            if clipped:
                tail = _MORE_CLICK if clickable else _MORE_PLAIN
                visible_tail, tail_clipped = _bounded_prefix(tail, avail)
                if tail_clipped:
                    # 終端窄到連完整提示都放不下時，至少保持單行。
                    text = visible_tail
                else:
                    body, _ = _bounded_prefix(
                        text, avail - display_width(visible_tail))
                    text = body + visible_tail
            else:
                hit = None      # 沒有東西可展開，就不要讓它看起來可點
        if window_key is not None:
            try:
                start = max(0, int(window_start or 0))
            except (TypeError, ValueError):
                start = 0
            wrapped, next_offset, more = wrap_text_window(
                text, avail, start=start)
            if start:
                previous = max(0, start - _EXPANDED_WINDOW_CHARS)
                out.append((indent + f"… 上一頁（offset {previous}）", "hint"))
                hits.append(f"{WINDOW_HIT_PREFIX}{previous}:{window_key}")
            for ln in wrapped:
                out.append((indent + ln, style))
                hits.append(hit)
            if more:
                out.append((indent + f"… 下一頁（offset {next_offset}）", "hint"))
                hits.append(f"{WINDOW_HIT_PREFIX}{next_offset}:{window_key}")
            return
        for ln in wrap_text(text, avail):
            out.append((indent + ln, style))
            hits.append(hit)

    for msg in snapshot["messages"]:
        if msg["role"] == "user":
            add(f"你：{msg['text']}", "user")
        elif msg["role"] == "summary":
            # /compact 產生的摘要。要讓使用者一眼看出「這裡壓縮過」，
            # 否則會以為前面的對話憑空消失了。
            add(f"✻ 先前 {msg.get('covers', '?')} 則對話已壓縮成摘要"
                f"（原對話已備份在 chat/archive/）", "meta")
            add(msg.get("text", ""), "meta", indent="  ")
        elif msg["role"] == "artifact":
            # 匯入來的外部內容。它不是使用者打的字，也不是 AI 說的話——
            # 看不出差別的話，讀的人會把別人寫的東西當成自己的脈絡。
            title = msg.get("title") or "未命名"
            head = f"⎘ 匯入的 artifact：{title}"
            omitted = int(msg.get("truncated") or 0)
            if omitted:
                head += f"（已截斷，省略約 {omitted:,} 字元）"
            add(head, "meta")
            akey = artifact_key(msg)
            aopen = akey in expanded
            add(msg.get("text", ""), "meta", indent="  ", hit=akey,
                collapse=not aopen,
                window_key=akey if aopen else None,
                window_start=(snapshot.get("activity_windows") or {}).get(akey, 0))
        else:
            b = msg.get("backend", "claude")
            head = f"{_backend_label(b)}" + (f"·{msg['model']}" if msg.get("model") else "")
            add(head + "：", b)
            semantic = msg.get("outcome")
            if semantic in {"complete", "partial", "stopped", "blocked", "failed"}:
                labels = {"complete": "完成", "partial": "部分完成",
                          "stopped": "已停止", "blocked": "受阻",
                          "failed": "失敗"}
                evidence = msg.get("evidence") if isinstance(msg.get("evidence"), list) else []
                verified = sum(1 for item in evidence
                               if isinstance(item, dict) and item.get("verified"))
                pending_count = len(msg.get("pending_work") or [])
                trace = _text(msg.get("turn_id") or msg.get("trace_id") or "")
                suffix = f" · trace {trace[:20]}" if trace else ""
                style = "err" if semantic in {"blocked", "failed"} else "meta"
                add(f"◇ {labels[semantic]} · 驗證證據 {verified}/{len(evidence)}"
                    f" · 待處理 {pending_count}{suffix}", style, indent="  ")
            elif b == "qwen":
                add("◇ 舊記錄／未驗證 outcome", "hint", indent="  ")
            _render_body(add, msg, snapshot.get("expand_thinking", False),
                         expanded=expanded, clickable=clickable,
                         activity_windows=snapshot.get("activity_windows"))
            if msg.get("error"):
                add(f"⚠ {msg['error']}", "err", indent="  ")
        out.append(("", "text"))   # 訊息間空行
        hits.append(None)

    # 送出後、後端尚未開始前的即時回聲
    if snapshot.get("pending_user"):
        add(f"你：{snapshot['pending_user']}", "user")
        out.append(("", "text"))
        hits.append(None)

    # 進行中的回覆
    p = snapshot.get("pending")
    if p:
        b = p.get("backend", "claude")
        head = f"{_backend_label(b)}" + (f"·{p['model']}" if p.get("model") else "")
        add(head + "（回覆中…）：", b)
        if p.get("route"):
            add(f"🧭 {p['route']}", "meta", indent="  ")
        _render_body(add, p, snapshot.get("expand_thinking", False), live=True,
                     expanded=expanded, clickable=clickable,
                     activity_windows=snapshot.get("activity_windows"))
        preview = p.get("preview")
        if isinstance(preview, dict) and preview.get("image"):
            rel = str(preview["image"])
            add(preview_line(rel, preview.get("step"), preview.get("total"),
                             clickable),
                "img", indent="  ", hit=IMAGE_HIT_PREFIX + rel)
    direct_preview = snapshot.get("image_preview")
    pending_preview = p.get("preview") if isinstance(p, dict) else None
    if (isinstance(direct_preview, dict) and direct_preview.get("image")
            and (not isinstance(pending_preview, dict)
                 or pending_preview.get("image") != direct_preview.get("image"))):
        rel = str(direct_preview["image"])
        add("圖片工作進行中：", "meta")
        add(preview_line(rel, direct_preview.get("step"),
                         direct_preview.get("total"), clickable),
            "img", indent="  ", hit=IMAGE_HIT_PREFIX + rel)
    return out, hits
