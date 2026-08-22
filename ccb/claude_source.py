"""從 Claude Code 的本機紀錄擷取對話。

Claude Code 把每個 session 存成 JSONL：
    ~/.claude/projects/<專案路徑代稱>/<session-id>.jsonl

每一行是一筆紀錄，我們只關心：
    {"type": "user",      "message": {"content": "..." | [blocks]}, ...}
    {"type": "assistant", "message": {"content": [blocks]}, ...}

其餘（工具呼叫、快照、meta 訊息、子代理 sidechain）一律略過。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from .config import CLAUDE_PROJECTS_DIR
from .markers import CCB_INTERNAL_MARKER, extract_chat_user_text

# 使用者訊息若以這些字樣開頭 / 包含這些標記，代表是系統注入而非真人輸入
_SKIP_MARKERS = (
    CCB_INTERNAL_MARKER,   # ccb 自己發的摘要/分類請求，不是真人講的話
    "<command-name>",
    "<local-command-stdout>",
    "<system-reminder>",
    "Caveat:",
    "[Request interrupted",
)

SOURCE_NAME = "claude"


def project_slug(root: Path) -> str:
    """把專案絕對路徑轉成 Claude Code 的目錄代稱。

    規則：路徑中非 [A-Za-z0-9-] 的字元都變成 '-'。
    例：/a/b/my_proj → -a-b-my-proj
    """
    # macOS 的 /var 實際是 /private/var；Claude 與 ccb 可能分別記下
    # 兩種字面路徑。先正規化，避免同一專案產生不同 slug。
    try:
        root = Path(root).expanduser().resolve()
    except (OSError, RuntimeError):
        root = Path(root).expanduser()
    return re.sub(r"[^A-Za-z0-9-]", "-", str(root))


def session_files(root: Path) -> list[Path]:
    """本專案的所有 session 檔，依修改時間由舊到新。"""
    project_dir = CLAUDE_PROJECTS_DIR / project_slug(root)
    if not project_dir.is_dir():
        return []
    return sorted(project_dir.glob("*.jsonl"), key=lambda p: p.stat().st_mtime)


def extract_messages(path: Path, start_line: int = 0) -> tuple[list[dict], int]:
    """讀取一個 session 檔第 start_line 行之後的新訊息。

    回傳 (messages, 已處理的總行數)。
    messages 的每一項：{"role": "user"|"claude", "text": str}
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
    if not isinstance(record, dict):   # 合法 JSON 但非物件（如 [1,2,3]、"x"）
        return None
    rtype = record.get("type")
    if rtype not in ("user", "assistant"):
        return None
    if record.get("isMeta") or record.get("isSidechain"):
        return None

    content = (record.get("message") or {}).get("content")
    text = _content_to_text(content)
    if not text:
        return None

    if rtype == "user":
        if any(marker in text[:200] for marker in _SKIP_MARKERS):
            return None
        # ccb chat 的 prompt 含交接前言，只保留真正的使用者訊息
        return {"role": "user", "text": extract_chat_user_text(text)}
    return {"role": "claude", "text": text}


def _content_to_text(content) -> str:
    """message.content 可能是字串或 block 清單；只取純文字 block。"""
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = [
            block.get("text", "")
            for block in content
            if isinstance(block, dict) and block.get("type") == "text"
        ]
        return "\n".join(p for p in parts if p).strip()
    return ""
