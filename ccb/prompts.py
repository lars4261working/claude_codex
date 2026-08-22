"""提示詞設定檔（prompt profile）：把「你要這些 AI 用什麼取向做事」存成檔案。

為什麼是檔案不是 config.json 裡的字串：取向指示動輒好幾段，塞進 JSON 要跳脫
換行、難讀難改，而且沒辦法版控成獨立檔案。放成 `.ai-shared/prompts/*.md`
之後，你可以用任何編輯器改、可以放進 git、可以一次備好幾份切換。

套用到三個後端的方式不一樣，這點必須講清楚：

    Qwen    直接進系統提示詞，每回合重組 → **切換後立刻生效**
    Claude  寫進 CLAUDE.md 的 ccb:prompt 區塊 → 它**下一個新 session** 才會讀到
    Codex   寫進 AGENTS.md 的同名區塊 → 同上

會這樣分是因為 Claude/Codex 的 harness 在它們自己的 CLI 裡，ccb 沒有插手它們
系統提示詞的管道；而 CLAUDE.md / AGENTS.md 正是官方設計給「專案層指示」的地方。
"""

from __future__ import annotations

import re
import time
from pathlib import Path

# 單一設定檔的字元上限。提示詞不是越長越好——塞太多會稀釋真正重要的指示，
# 對本機小模型尤其明顯。
MAX_PROFILE_CHARS = 20_000

# 內建範例（templates/prompts/），給人直接抄或當起點
BUILTIN_DIR = Path(__file__).resolve().parent.parent / "templates" / "prompts"

_SAFE_NAME = re.compile(r"^[\w一-鿿][\w一-鿿 .-]{0,58}$")


class PromptError(Exception):
    """設定檔操作的可預期失敗（訊息直接給使用者看）。"""


def prompts_dir(project) -> Path:
    return project.shared_dir / "prompts"


def normalise_name(raw: str) -> str:
    """把使用者給的名稱正規化成安全的檔名主幹。"""
    name = (raw or "").strip()
    if name.lower().endswith(".md"):
        name = name[:-3]
    name = name.strip()
    if not name:
        raise PromptError("名稱不可為空。")
    if "/" in name or "\\" in name or name in (".", ".."):
        raise PromptError("名稱不可含路徑分隔符號。")
    if not _SAFE_NAME.match(name):
        raise PromptError(
            f"名稱「{name}」不合法：只能用中英文、數字、底線、空白、點與減號，"
            f"且不超過 59 個字。")
    return name


def profile_path(project, name: str) -> Path:
    return prompts_dir(project) / f"{normalise_name(name)}.md"


def _describe(path: Path, builtin: bool = False) -> dict:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
        stat = path.stat()
    except OSError:
        return {"name": path.stem, "title": "（讀不到）", "chars": 0,
                "updated": 0, "builtin": builtin, "path": str(path)}
    title = ""
    for line in text.splitlines():
        line = line.strip().lstrip("#").strip()
        if line:
            title = line[:48]
            break
    return {"name": path.stem, "title": title or "（空白）", "chars": len(text),
            "updated": stat.st_mtime, "builtin": builtin, "path": str(path)}


def list_profiles(project) -> list[dict]:
    """專案內的設定檔（新到舊）。"""
    directory = prompts_dir(project)
    if not directory.is_dir():
        return []
    items = [_describe(p) for p in directory.glob("*.md")]
    return sorted(items, key=lambda x: x["updated"], reverse=True)


def list_builtins() -> list[dict]:
    """內建範例。"""
    if not BUILTIN_DIR.is_dir():
        return []
    return sorted((_describe(p, builtin=True) for p in BUILTIN_DIR.glob("*.md")),
                  key=lambda x: x["name"])


def resolve_path(project, name: str) -> Path | None:
    """這個名稱實際對應到哪個檔案（專案內優先，再找內建範例）。找不到回 None。"""
    try:
        safe = normalise_name(name)
    except PromptError:
        return None
    local = prompts_dir(project) / f"{safe}.md"
    if local.is_file():
        return local
    builtin = BUILTIN_DIR / f"{safe}.md"
    return builtin if builtin.is_file() else None


def read_profile(project, name: str) -> str:
    """讀一份設定檔；先找專案內的，再找內建範例。"""
    path = profile_path(project, name)
    if not path.is_file():
        fallback = BUILTIN_DIR / f"{normalise_name(name)}.md"
        if not fallback.is_file():
            raise PromptError(f"找不到提示詞設定檔「{name}」（用 ccb prompt list 看有哪些）")
        path = fallback
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise PromptError(f"讀取失敗：{exc}") from exc


def write_profile(project, name: str, text: str, *, overwrite: bool = False) -> Path:
    if len(text) > MAX_PROFILE_CHARS:
        raise PromptError(
            f"內容 {len(text)} 字元，超過上限 {MAX_PROFILE_CHARS}。"
            f"提示詞太長會稀釋重點，建議精簡後再匯入。")
    path = profile_path(project, name)
    if path.exists() and not overwrite:
        raise PromptError(f"「{path.stem}」已存在。加 --force 覆寫，或換一個名稱。")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    except OSError as exc:
        raise PromptError(f"寫入失敗：{exc}") from exc
    return path


def import_profile(project, source, name: str | None = None, *,
                   overwrite: bool = False) -> Path:
    """從外部檔案匯入一份設定檔。"""
    src = Path(str(source)).expanduser()
    if not src.is_file():
        raise PromptError(f"找不到檔案：{src}")
    try:
        text = src.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise PromptError(f"讀取失敗：{exc}") from exc
    if not text.strip():
        raise PromptError(f"{src.name} 是空的，沒有東西可以匯入。")
    return write_profile(project, name or src.stem, text, overwrite=overwrite)


def delete_profile(project, name: str) -> None:
    path = profile_path(project, name)
    if not path.is_file():
        raise PromptError(f"找不到「{name}」。")
    try:
        path.unlink()
    except OSError as exc:
        raise PromptError(f"刪除失敗：{exc}") from exc


def active_name(project) -> str:
    return str(project.config.get("prompt_profile") or "").strip()


def active_text(project) -> str:
    """目前生效的提示詞內容；沒設定或讀不到就回空字串（絕不讓對話掛掉）。"""
    name = active_name(project)
    if not name:
        return ""
    try:
        return read_profile(project, name).strip()
    except PromptError:
        return ""


def set_active(project, name: str | None) -> str:
    """把 prompt_profile 寫回 config.json。回傳設定後的名稱（空字串＝停用）。"""
    if name:
        name = normalise_name(name)
        read_profile(project, name)          # 不存在就先報錯，別寫進去才發現
    else:
        name = ""
    try:
        project.update_config({"prompt_profile": name})
    except OSError as exc:
        raise PromptError(f"寫入 config.json 失敗：{exc}") from exc
    return name


def stamp() -> str:
    return time.strftime("%Y-%m-%d %H:%M")
