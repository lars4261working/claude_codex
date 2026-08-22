"""終端機輸出小工具：統一的顏色與訊息格式。"""

from __future__ import annotations

import time
from pathlib import Path

# 這個 Python 行程載入 ccb 的時刻。Python 只在啟動時讀一次 .py，
# 之後改原始碼對正在跑的行程沒有任何影響——但使用者看不出來，
# 會以為「修好的東西沒生效」。用這個時間戳跟檔案 mtime 比對就講得出來。
_LOADED_AT = time.time()


def source_changed_since_start() -> float:
    """ccb 套件裡有沒有 .py 比本行程啟動還新？有的話回傳最新的 mtime，否則 0。"""
    newest = 0.0
    try:
        package = Path(__file__).resolve().parent
        for path in package.rglob("*.py"):
            try:
                newest = max(newest, path.stat().st_mtime)
            except OSError:
                continue
    except OSError:
        return 0.0
    return newest if newest > _LOADED_AT + 1 else 0.0

import sys

_USE_COLOR = sys.stdout.isatty()


def _paint(code: str, text: str) -> str:
    return f"\033[{code}m{text}\033[0m" if _USE_COLOR else text


def info(msg: str) -> None:
    print(f"{_paint('36', '[ccb]')} {msg}")


def ok(msg: str) -> None:
    print(f"{_paint('32', '[ccb]')} {msg}")


def warn(msg: str) -> None:
    print(f"{_paint('33', '[ccb]')} {msg}", file=sys.stderr)


def error(msg: str) -> None:
    print(f"{_paint('31', '[ccb]')} {msg}", file=sys.stderr)


def truncate(text: str, limit: int) -> str:
    """超過 limit 字元就截斷並標註，讓交接檔保持精簡。"""
    text = text.strip()
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + f"\n…（已截斷，原文 {len(text)} 字元）"
