"""Shared argument and text helpers for built-in tools."""

from __future__ import annotations

from pathlib import Path
from ..sandbox import ToolError
import re


_BINARY_EXTS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".pdf", ".zip", ".gz",
    ".bz2", ".xz", ".tar", ".7z", ".mp3", ".mp4", ".mov", ".wav", ".safetensors",
    ".bin", ".pyc", ".so", ".dylib", ".o", ".a", ".class", ".jar", ".woff",
    ".woff2", ".ttf", ".otf", ".npy", ".npz", ".pkl", ".db", ".sqlite",
    ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
}


def _arg(args: dict, name: str, default: str = "") -> str:
    value = args.get(name, default)
    if value is None:
        return default
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _require(args: dict, name: str) -> str:
    value = _arg(args, name).strip()
    if not value:
        raise ToolError(f"缺少必要參數 {name}。")
    return value


def _as_int(args: dict, name: str, default: int, low: int, high: int) -> int:
    """寬鬆轉型：模型常會回 "100"、"100 行"、"約 100" 這種東西。"""
    raw = _arg(args, name).strip()
    if not raw:
        return default
    match = re.search(r"-?\d+", raw)
    if not match:
        return default
    try:
        value = int(match.group())
    except ValueError:
        return default
    return max(low, min(high, value))


def _as_bool(args: dict, name: str, default: bool = False) -> bool:
    raw = args.get(name, None)
    if isinstance(raw, bool):
        return raw
    if raw is None:
        return default
    return str(raw).strip().lower() in ("true", "1", "yes", "y", "是", "on")


def _is_probably_binary(path: Path) -> bool:
    if path.suffix.lower() in _BINARY_EXTS:
        return True
    try:
        with path.open("rb") as handle:
            return b"\x00" in handle.read(4096)
    except OSError:
        return False


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise ToolError(f"讀取失敗：{exc}") from exc
