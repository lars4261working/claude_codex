"""初始化專案：建立 .ai-shared/ 並注入 CLAUDE.md / AGENTS.md 指示。

CLAUDE.md（Claude Code 自動讀）與 AGENTS.md（Codex 自動讀）會被加入一段
以 `<!-- ccb:begin -->` / `<!-- ccb:end -->` 包住的指示，要求 AI 開工前
先讀 .ai-shared/HANDOFF.md。重複執行 init 只會更新標記內的內容（冪等）。
"""

from __future__ import annotations

import json
from pathlib import Path

from .config import DEFAULTS, Project
from .context import Handoff
from .sync import baseline
from .util import info, ok

_MARK_BEGIN = "<!-- ccb:begin -->"
_MARK_END = "<!-- ccb:end -->"

_TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"

# 檔名 → 模板檔
_MEMORY_FILES = {
    "CLAUDE.md": "snippet_claude.md",
    "AGENTS.md": "snippet_agents.md",
}


def ensure_shared(project: Project) -> bool:
    """建立 .ai-shared/ 的最小骨架（僅儲存用，不碰使用者的 CLAUDE.md/AGENTS.md）。

    給使用指令（chat/sync/…）自動初始化用——讓 ccb 像 claude/codex 一樣
    開了終端機就能用，不必先手動 ccb init。回傳是否為本次新建。
    """
    if project.shared_dir.is_dir():
        return False
    project.shared_dir.mkdir(parents=True, exist_ok=True)
    project.archive_dir.mkdir(parents=True, exist_ok=True)
    if not project.config_file.is_file():
        project.config_file.write_text(
            json.dumps(DEFAULTS, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    gitignore = project.shared_dir / ".gitignore"
    if not gitignore.is_file():
        # state.json/archive/chat 是機器狀態；HANDOFF.md 留給使用者決定是否版控
        gitignore.write_text("state.json\narchive/\nchat/\n", encoding="utf-8")
    # 既有歷史不灌進交接檔，只從現在開始收
    baseline(project)
    return True


def init_project(project: Project) -> None:
    """完整初始化：最小骨架 + 注入 CLAUDE.md / AGENTS.md 記憶檔（顯式 ccb init 用）。"""
    ensure_shared(project)
    Handoff(project).ensure_exists()

    for filename, template in _MEMORY_FILES.items():
        _inject_snippet(project.root / filename, _TEMPLATES_DIR / template)

    ok(f"初始化完成：{project.shared_dir}")
    info("已注入 CLAUDE.md / AGENTS.md。想把最近的對話帶進交接檔：ccb sync --recent")


def _inject_snippet(target: Path, template: Path) -> None:
    """把模板內容放進 target 的 ccb 標記區塊（無則追加，有則替換）。"""
    snippet = template.read_text(encoding="utf-8").strip()
    block = f"{_MARK_BEGIN}\n{snippet}\n{_MARK_END}\n"

    if not target.is_file():
        target.write_text(block, encoding="utf-8")
        info(f"建立 {target.name}")
        return

    content = target.read_text(encoding="utf-8")
    if _MARK_BEGIN in content and _MARK_END in content:
        head, rest = content.split(_MARK_BEGIN, 1)
        _, tail = rest.split(_MARK_END, 1)
        content = head + block.rstrip("\n") + tail
        target.write_text(content, encoding="utf-8")
        info(f"更新 {target.name} 的 ccb 區塊")
    else:
        joiner = "" if content.endswith("\n\n") else "\n\n"
        target.write_text(content + joiner + block, encoding="utf-8")
        info(f"在 {target.name} 追加 ccb 區塊")
