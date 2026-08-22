"""終端機輸出小工具：統一的顏色與訊息格式。"""

from __future__ import annotations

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
