"""chat 交接前言的標記字串——單一定義處。

ccb chat 送給後端的 prompt 是「交接前言 + 使用者新訊息」。這段 prompt 會被
CLI 原封不動記進本機 session 紀錄，而 `ccb sync` 又會收割這些紀錄；
若不處理，HANDOFF.md 會塞滿前言雜訊。所以：

    chat/conversation.py  用這裡的標記「組」prompt
    claude_source.py      用 extract_chat_user_text()「拆」回真正的使用者訊息
    codex_source.py       同上
"""

from __future__ import annotations

# ccb 自己發給後端的內部請求（摘要、分類…）開頭。這些不是真人講的話，
# 同步時必須整筆丟掉，否則 HANDOFF.md 會被摘要 prompt 洗版。
CCB_INTERNAL_MARKER = "<ccb-internal>"

# 前言開頭（用來辨識這是 chat 組出的 prompt）
CHAT_PREAMBLE_PREFIX = "（系統交接："

# 前言與使用者新訊息的分隔線
CHAT_END_MARKER = "（交接結束。以下是使用者的新訊息，請回應它：）"


def extract_chat_user_text(text: str) -> str:
    """若 text 是 chat 組出的 prompt，取回其中真正的使用者訊息；否則原樣返回。"""
    if text.startswith(CHAT_PREAMBLE_PREFIX) and CHAT_END_MARKER in text:
        return text.split(CHAT_END_MARKER, 1)[1].strip()
    return text
