"""Shared argument, text, traversal and provenance helpers."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING
import os
import re
import stat

from ..sandbox import ToolError
from .. import provenance as provenance_mod

if TYPE_CHECKING:
    from ..tools import ToolContext


_SKIP_DIRS = {
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv",
    ".mypy_cache", ".pytest_cache", ".ruff_cache", "dist", "build",
    ".DS_Store", ".idea", ".vscode-test", "site-packages", ".next",
}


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


def _walk(root: Path, *, follow_symlinks: bool = False):
    """走訪 root 底下的一般檔案，絕不跟隨 symlink／special file。"""
    for dirpath, dirnames, filenames in os.walk(root, followlinks=follow_symlinks):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS
                       and not d.startswith(".git")
                       and not (Path(dirpath) / d).is_symlink()]
        for name in filenames:
            if name.casefold() == ".git":
                continue
            candidate = Path(dirpath) / name
            try:
                mode = candidate.lstat().st_mode
            except OSError:
                continue
            if stat.S_ISREG(mode) and not candidate.is_symlink():
                yield candidate


def _provenance_store(ctx: ToolContext) -> provenance_mod.ProvenanceStore:
    """Bind this turn's context to the workspace provenance store, lazily."""

    if ctx.provenance is None:
        ctx.provenance = provenance_mod.ProvenanceStore(ctx.workspace.root)
    return ctx.provenance


def _provenance_notice(ctx: ToolContext,
                       store: provenance_mod.ProvenanceStore) -> str:
    """降級只講一次，但一定要講——沉默的降級跟沒有邊界一樣危險（R-T10）。"""

    if not store.degraded or ctx.provenance_notice_sent:
        return ""
    ctx.provenance_notice_sent = True
    return (f"\n\n（提醒：{store.degraded}；"
            "這一輪無法判斷檔案是不是從網路來的。）")


SUMMARY_MAX_CHARS = 4_000


def _short(text: str, n: int = 60) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[:n] + "…"


def _full(text: str) -> str:
    """壓成單行但不截斷（上限只是防呆）。"""
    return _short(text, SUMMARY_MAX_CHARS)
