"""從 Codex 的本機紀錄擷取對話。

Codex（CLI 與 VSCode 擴充套件共用）把每個 session 存成 JSONL：
    ~/.codex/sessions/YYYY/MM/DD/rollout-<時間>-<id>.jsonl

第一行是 session_meta（含 cwd，用來判斷屬於哪個專案），之後我們只關心：
    {"type": "event_msg", "payload": {"type": "user_message",  "message": "..."}}
    {"type": "event_msg", "payload": {"type": "agent_message", "message": "..."}}

子代理（subagent）session 會被略過，避免與主對話重複。
"""

from __future__ import annotations

import json
from pathlib import Path

from .config import CODEX_SESSIONS_DIR
from .markers import CCB_INTERNAL_MARKER, extract_chat_user_text

# 使用者訊息若包含這些標記，代表是 Codex 自己注入的環境資訊
_SKIP_MARKERS = (
    CCB_INTERNAL_MARKER,   # ccb 自己發的摘要/分類請求，不是真人講的話
    "<environment_context>",
    "<user_instructions>",
    "<ENVIRONMENT_CONTEXT>",
    "<turn_aborted>",
)

SOURCE_NAME = "codex"


def session_files(root: Path) -> list[Path]:
    """整個 sessions 目錄的候選檔案，依修改時間由舊到新。

    是否屬於本專案要開檔讀 session_meta 才知道（見 belongs_to_project），
    這裡先全部列出，由 sync 層搭配 state 快取過濾。
    """
    if not CODEX_SESSIONS_DIR.is_dir():
        return []
    return sorted(CODEX_SESSIONS_DIR.rglob("*.jsonl"), key=lambda p: p.stat().st_mtime)


def belongs_to_project(path: Path, root: Path) -> bool:
    """讀第一行 session_meta 判斷這個 session 是否在本專案、且不是子代理。"""
    try:
        with path.open(encoding="utf-8") as fh:
            first = fh.readline()
        meta = json.loads(first)
    except (OSError, json.JSONDecodeError, ValueError):
        return False
    if not isinstance(meta, dict) or meta.get("type") != "session_meta":
        return False
    payload = meta.get("payload") or {}
    if payload.get("thread_source") == "subagent":
        return False
    source = payload.get("source")
    if isinstance(source, dict) and "subagent" in source:
        return False
    cwd = payload.get("cwd")
    if not isinstance(cwd, str) or not cwd:
        return False
    # macOS 有 /var ↔ /private/var 等等價路徑；兩邊都解析後再比，
    # 也能容忍使用者從 symlink 進入專案。
    try:
        return Path(cwd).expanduser().resolve() == Path(root).expanduser().resolve()
    except (OSError, RuntimeError):
        return cwd == str(root)


def extract_messages(path: Path, start_line: int = 0) -> tuple[list[dict], int]:
    """讀取一個 session 檔第 start_line 行之後的新訊息。

    回傳 (messages, 已處理的總行數)。
    messages 的每一項：{"role": "user"|"codex", "text": str}
    """
    messages: list[dict] = []
    total = 0
    with path.open(encoding="utf-8") as fh:
        for total, line in enumerate(fh, start=1):
            if total <= start_line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            msg = _parse_record(record)
            if msg:
                messages.append(msg)
    return messages, total


def _parse_record(record: dict) -> dict | None:
    """一筆 JSONL 紀錄 → 訊息 dict；不需要的紀錄回傳 None。"""
    if not isinstance(record, dict):   # 合法 JSON 但非物件
        return None
    if record.get("type") != "event_msg":
        return None
    payload = record.get("payload") or {}
    ptype = payload.get("type")
    text = (payload.get("message") or "").strip()
    if not text:
        return None

    if ptype == "user_message":
        if any(marker in text[:200] for marker in _SKIP_MARKERS):
            return None
        # ccb chat 的 prompt 含交接前言，只保留真正的使用者訊息
        return {"role": "user", "text": extract_chat_user_text(text)}
    if ptype == "agent_message":
        return {"role": "codex", "text": text}
    return None
