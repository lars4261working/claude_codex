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

# 提示詞設定檔用的**第二個**受管區塊。跟交接區塊分開，才能各自獨立更新——
# 換一份取向設定不該動到交接指示，反之亦然。
_PROMPT_BEGIN = "<!-- ccb:prompt:begin -->"
_PROMPT_END = "<!-- ccb:prompt:end -->"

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
    apply_prompt_profile(project, quiet=True)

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


def apply_prompt_profile(project: Project, quiet: bool = False) -> int:
    """把目前啟用的提示詞設定檔寫進 CLAUDE.md / AGENTS.md 的 ccb:prompt 區塊。

    Claude/Codex 的系統提示詞在它們自己的 CLI 裡，ccb 沒有插手的管道；
    CLAUDE.md / AGENTS.md 正是官方設計給「專案層指示」的地方，所以走這條路。
    代價是**它們下一個新 session 才讀得到**（Qwen 則是立刻生效）。

    回傳實際寫到幾個檔案。設定檔為空時會清掉區塊（等於還原預設取向）。
    """
    from .prompts import active_name, active_text, resolve_path

    name = active_name(project)
    text = active_text(project).strip()
    body = ""
    if text:
        # 來源要寫真實路徑：用內建範例時檔案不在 .ai-shared/prompts/ 底下，
        # 寫死那個路徑會讓人照著去找卻找不到。
        source = resolve_path(project, name)
        try:
            shown = str(source.relative_to(project.root)) if source else name
        except ValueError:
            shown = str(source) if source else name
        body = (f"## 使用者指定的取向（由 ccb 管理，來源：{shown}）\n\n{text}\n")
    written = 0
    for filename in _MEMORY_FILES:
        target = project.root / filename
        if _replace_block(target, _PROMPT_BEGIN, _PROMPT_END, body):
            written += 1
            if not quiet:
                info(f"{'更新' if body else '清除'} {filename} 的取向區塊")
    return written


def _replace_block(target: Path, begin: str, end: str, body: str) -> bool:
    """把 target 裡 begin/end 之間的內容換成 body（body 為空＝移除整個區塊）。

    檔案不存在且 body 為空時什麼都不做（不要為了清空而生出一個檔案）。
    """
    block = f"{begin}\n{body.strip()}\n{end}\n" if body.strip() else ""
    if not target.is_file():
        if not block:
            return False
        try:
            target.write_text(block, encoding="utf-8")
        except OSError:
            return False
        return True
    try:
        content = target.read_text(encoding="utf-8")
    except OSError:
        return False
    if begin in content and end in content:
        head, rest = content.split(begin, 1)
        _, tail = rest.split(end, 1)
        updated = head + (block.rstrip("\n") if block else "") + tail
    elif block:
        joiner = "" if content.endswith("\n\n") else "\n\n"
        updated = content + joiner + block
    else:
        return False
    if updated == content:
        return False
    try:
        if not updated.strip():
            # 區塊清掉之後整個檔案就空了 → 這個檔案本來就只有 ccb 的區塊，
            # 是我們自己建的。留一個空檔案在使用者的專案裡是垃圾。
            target.unlink(missing_ok=True)
        else:
            target.write_text(updated, encoding="utf-8")
    except OSError:
        return False
    return True
