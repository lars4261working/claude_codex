"""增量同步：把兩個 AI 的新對話寫進 HANDOFF.md。

水位線（watermark）機制：
    state.json 記錄每個 session 檔「已處理到第幾行」。
    每次同步只讀水位線之後的新行，所以同一句話永遠不會被匯入兩次。

state.json 結構：
    {
      "sources": {
        "claude": {"files": {"<檔案路徑>": {"lines": 120}}, "last_sync": "..."},
        "codex":  {"files": {"<檔案路徑>": {"lines": 45, "match": true}}, ...}
      }
    }

    codex 的 "match" 是快取：這個 session 是否屬於本專案
    （判斷要開檔讀第一行，快取後就不必每次重讀幾百個舊檔）。
"""

from __future__ import annotations

import datetime as _dt

from . import claude_source, codex_source
from .config import Project
from .context import Handoff
from .util import info, ok

_SOURCES = {
    "claude": claude_source,
    "codex": codex_source,
}


def run_sync(project: Project, sources: tuple[str, ...] = ("claude", "codex"),
             quiet: bool = False) -> dict[str, int]:
    """把每個來源的新訊息追加到交接檔，回傳 {來源: 新訊息數}。"""
    state = project.load_state()
    handoff = Handoff(project)
    counts: dict[str, int] = {}

    for name in sources:
        messages = _collect_new(project, state, name)
        if messages:
            handoff.append_messages(name, messages)
        counts[name] = len(messages)

    project.save_state(state)

    if not quiet:
        for name, count in counts.items():
            if count:
                ok(f"{name}：匯入 {count} 則新訊息 → {handoff.path.name}")
            else:
                info(f"{name}：沒有新訊息")
    return counts


def baseline(project: Project, sources: tuple[str, ...] = ("claude", "codex")) -> None:
    """把所有既有紀錄標記為「已處理」但不匯入。

    在 `ccb init` 時呼叫，避免第一次同步把整個歷史灌進交接檔。
    """
    state = project.load_state()
    for name in sources:
        _collect_new(project, state, name, consume_only=True)
    project.save_state(state)


def rewind_recent(project: Project, n: int,
                  sources: tuple[str, ...] = ("claude", "codex")) -> None:
    """把每個來源「最近 n 個 session」的水位線歸零。

    下次 sync 會把這些 session 完整重新匯入 —— 用在 init 之後
    想把剛剛的對話帶進交接檔的情境（`ccb sync --recent`）。
    """
    state = project.load_state()
    for name in sources:
        files = _project_files(project, state, name)
        file_state = state["sources"].setdefault(name, {}).setdefault("files", {})
        for path in files[-n:]:
            entry = file_state.get(str(path))
            if entry:
                entry["lines"] = 0
    project.save_state(state)


# ---------------------------------------------------------------- 內部工具


def _collect_new(project: Project, state: dict, name: str,
                 consume_only: bool = False) -> list[dict]:
    """讀取來源 name 所有專案內 session 檔的新訊息，並推進水位線。"""
    module = _SOURCES[name]
    src_state = state["sources"].setdefault(name, {})
    file_state: dict = src_state.setdefault("files", {})

    collected: list[dict] = []
    for path in _project_files(project, state, name):
        entry = file_state.setdefault(str(path), {})
        start = entry.get("lines", 0)
        messages, total = module.extract_messages(path, start_line=start)
        entry["lines"] = total
        if not consume_only:
            collected.extend(messages)

    src_state["last_sync"] = _dt.datetime.now().isoformat(timespec="seconds")
    return collected


def _project_files(project: Project, state: dict, name: str) -> list:
    """來源 name 屬於本專案的 session 檔（舊到新）。codex 需過濾 + 快取。"""
    module = _SOURCES[name]
    files = module.session_files(project.root)
    if name != "codex":
        return files

    file_state = (
        state["sources"].setdefault("codex", {}).setdefault("files", {})
    )
    matched = []
    for path in files:
        entry = file_state.setdefault(str(path), {})
        try:
            mtime = path.stat().st_mtime
        except OSError:
            mtime = 0
        # 只要檔案 mtime 變了就重判：避免「寫到一半/暫時讀不到」被永久快取成不屬本專案
        if "match" not in entry or entry.get("match_mtime") != mtime:
            entry["match"] = codex_source.belongs_to_project(path, project.root)
            entry["match_mtime"] = mtime
        if entry["match"]:
            matched.append(path)
    return matched
