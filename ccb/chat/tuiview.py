"""TUI 的純渲染輔助（不含 curses，可獨立測試）。

curses 對中日韓寬字元的換行不會自己算寬度，所以這裡自己算：
East Asian Wide/Fullwidth 與常見 emoji 視為寬度 2，其餘 1。
"""

from __future__ import annotations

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


def display_width(s: str) -> int:
    return sum(char_width(c) for c in s)


def wrap_text(text: str, width: int) -> list[str]:
    """依顯示寬度換行，保留原有換行；寬字元不會被切半。"""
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


def _backend_label(b: str) -> str:
    return {"claude": "Claude", "codex": "Codex", "qwen": "Qwen"}.get(b, b)


def build_lines(snapshot: dict, width: int) -> list[tuple[str, str]]:
    """把對話狀態攤平成 (文字, 樣式) 清單，供捲動區逐行繪製。

    樣式："user" / "claude" / "codex" / "qwen" / "meta" / "err" / "img" / "text"。
    """
    out: list[tuple[str, str]] = []

    def add(text: str, style: str, indent: str = ""):
        for i, ln in enumerate(wrap_text(text, max(1, width - len(indent)))):
            out.append((indent + ln, style))

    for msg in snapshot["messages"]:
        if msg["role"] == "user":
            add(f"你：{msg['text']}", "user")
        elif msg["role"] == "summary":
            # /compact 產生的摘要。要讓使用者一眼看出「這裡壓縮過」，
            # 否則會以為前面的對話憑空消失了。
            add(f"✻ 先前 {msg.get('covers', '?')} 則對話已壓縮成摘要"
                f"（原對話已備份在 chat/archive/）", "meta")
            add(msg.get("text", ""), "meta", indent="  ")
        else:
            b = msg.get("backend", "claude")
            head = f"{_backend_label(b)}" + (f"·{msg['model']}" if msg.get("model") else "")
            add(head + "：", b)
            for act in msg.get("activities", []):
                add(f"⚙ {act}", "meta", indent="  ")
            add(msg.get("text", ""), "text", indent="  ")
            for rel in msg.get("images", []):
                add(f"🖼 圖片：{rel}", "img", indent="  ")
            if msg.get("error"):
                add(f"⚠ {msg['error']}", "err", indent="  ")
        out.append(("", "text"))   # 訊息間空行

    # 送出後、後端尚未開始前的即時回聲
    if snapshot.get("pending_user"):
        add(f"你：{snapshot['pending_user']}", "user")
        out.append(("", "text"))

    # 進行中的回覆
    p = snapshot.get("pending")
    if p:
        b = p.get("backend", "claude")
        head = f"{_backend_label(b)}" + (f"·{p['model']}" if p.get("model") else "")
        add(head + "（回覆中…）：", b)
        if p.get("route"):
            add(f"🧭 {p['route']}", "meta", indent="  ")
        for act in p.get("activities", []):
            add(f"⚙ {act}", "meta", indent="  ")
        if p.get("text"):
            add(p["text"], "text", indent="  ")
        for rel in p.get("images", []):
            add(f"🖼 圖片：{rel}", "img", indent="  ")
    return out
