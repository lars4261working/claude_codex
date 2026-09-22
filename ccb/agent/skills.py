"""本機 Qwen 的 Skill：從受驗證的 root 發現 `SKILL.md`，載入它的指令。

三個後端裡只有 Qwen 的 harness 在 ccb 自己裡，所以只有它的 Skill 要我們自己實作。
`chat/skills.py` 做的是另一件事——列舉 Claude／Codex 的 skill 給 TUI 選單用，
那是「給人看」；這裡是「載進提示詞給模型照做」，嚴格度本來就不一樣：

| | `chat/skills.py` | 這裡 |
|---|---|---|
| 用途 | 列給人選 | 載進提示詞 |
| 沒有 name | 退回用目錄名 | **跳過**（連叫什麼都說不清的東西不該影響模型） |
| 沒有 description | 允許 | **跳過**（description 是模型判斷要不要用它的唯一依據） |
| symlink | 不檢查 | **解析後必須仍在 root 內** |
| 大小 | 不檢查 | 有上限 |

frontmatter 的**格式**則刻意跟 `chat/skills.py` 一致（掃前 40 行、`key: value`、
去成對引號）。同一個 `SKILL.md` 在兩邊讀出不同的名字，是使用者最難查的那種問題。

## 這個模組不做的事

* **不執行任何東西。** Skill 是指令文字，不是程式。沒有 loader、沒有 exec、
  沒有下載。
* **不擴權。** 載入的內容只流向提示詞組裝。它能改變模型讀到什麼，不能改變
  workspace 邊界、權限等級、網路政策或確認要求——共通工程契約的「模型文字不是
  設定」對 Skill 文字同樣成立，而 Skill 還更危險一點：它來自檔案，可能是從別處
  抄來的。
* **不猜。** 驗證失敗就跳過並記下原因，絕不半載入。一個讀到一半的指令比沒有更糟。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

# SKILL.md 本身的上限。指令要能塞進提示詞，太大就不是指令而是文件。
MAX_SKILL_BYTES = 64 * 1024
# 單個 reference 的上限。它是按需讀的，可以比指令大，但仍然有界。
MAX_REFERENCE_BYTES = 128 * 1024
# 一個 root 最多認幾個 Skill，以及往下找幾層。
MAX_SKILLS_PER_ROOT = 64
MAX_DEPTH = 3
# frontmatter 只掃前面這幾行，跟 chat/skills.py 一致。
FRONTMATTER_LINES = 40

_NAME = re.compile(r"\s*name:\s*(.+?)\s*$")
_DESC = re.compile(r"\s*description:\s*(.+?)\s*$")
# Skill 名稱會進提示詞也會被使用者拿來指名，限制成好打好認的字元。
_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.-]{0,63}$")
# 指令裡「顯式引用」一個 reference 的寫法：Markdown 連結或反引號路徑。
_REFERENCE = re.compile(r"\[[^\]]*\]\(([^)]+)\)|`([^`\n]+\.(?:md|txt|json|yaml|yml))`")


@dataclass(frozen=True)
class Skill:
    """一個通過驗證、可以載入的 Skill。"""

    name: str
    description: str
    path: Path
    root: Path

    @property
    def directory(self) -> Path:
        return self.path.parent


@dataclass(frozen=True)
class Rejected:
    """一個沒通過驗證的候選。**原因一定要留下來**——不然使用者只會看到它沒出現。"""

    path: str
    reason: str


@dataclass(frozen=True)
class Discovery:
    skills: tuple[Skill, ...]
    rejected: tuple[Rejected, ...]

    def by_name(self, name: str) -> Skill | None:
        for skill in self.skills:
            if skill.name == name:
                return skill
        return None


# ------------------------------------------------------------------ frontmatter

def _clean_scalar(value: str) -> str:
    """去成對引號；YAML 區塊標記視為無內文。與 chat/skills.py 同一套規則。"""
    value = value.strip()
    if value in (">", "|", ">-", "|-", ">+", "|+", ""):
        return ""
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        value = value[1:-1]
    return value.strip()


def _frontmatter(text: str) -> tuple[str, str]:
    """取 name 與 description。認不得的欄位一律忽略而不是報錯。

    忽略而非報錯是刻意的：別人的 Skill 將來可能多出新欄位，舊版 ccb 不該因此
    整個讀不了它。
    """
    name = description = ""
    for line in text.splitlines()[:FRONTMATTER_LINES]:
        match = _NAME.match(line)
        if match and not name:
            name = _clean_scalar(match.group(1))
        match = _DESC.match(line)
        if match and not description:
            description = _clean_scalar(match.group(1))
    return name, description


# ------------------------------------------------------------------ 驗證

def _within(path: Path, root: Path) -> bool:
    """解析之後仍然在 root 裡面嗎。symlink 指到外面就是逃逸。"""
    try:
        return path.resolve().is_relative_to(root.resolve())
    except (OSError, ValueError, RuntimeError):
        return False


def _inspect(candidate: Path, root: Path) -> tuple[Skill | None, str]:
    """驗一個候選。回傳 (Skill 或 None, 失敗原因)。"""
    if not _within(candidate, root):
        return None, "解析之後跑到 root 外面（symlink 逃逸）"
    try:
        info = candidate.stat()
    except OSError as exc:
        return None, f"讀不到：{exc}"
    if not candidate.is_file():
        return None, "不是一般檔案"
    if info.st_size > MAX_SKILL_BYTES:
        return None, f"{info.st_size} 位元組，超過上限 {MAX_SKILL_BYTES}"
    try:
        text = candidate.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return None, f"讀取失敗：{exc}"

    name, description = _frontmatter(text)
    if not name:
        return None, "frontmatter 沒有 name"
    if not _SAFE_NAME.match(name):
        return None, "name 含有不允許的字元"
    if not description:
        # description 是模型判斷「要不要用這個 Skill」的唯一依據，沒有它，
        # 這個 Skill 只能靠使用者指名，那就失去了自動選用的意義。
        return None, "frontmatter 沒有 description"
    return Skill(name=name, description=description[:200],
                 path=candidate, root=root), ""


def _candidates(root: Path) -> list[Path]:
    """找出 root 底下有界深度內的 SKILL.md。"""
    found: list[Path] = []
    try:
        entries = sorted(root.iterdir())
    except OSError:
        return found

    def walk(directory: Path, depth: int) -> None:
        if depth > MAX_DEPTH or len(found) >= MAX_SKILLS_PER_ROOT:
            return
        try:
            children = sorted(directory.iterdir())
        except OSError:
            return
        for child in children:
            if len(found) >= MAX_SKILLS_PER_ROOT:
                return
            try:
                if child.is_file() and child.name == "SKILL.md":
                    found.append(child)
                elif child.is_dir():
                    walk(child, depth + 1)
            except OSError:
                continue

    for entry in entries:
        if len(found) >= MAX_SKILLS_PER_ROOT:
            break
        try:
            if entry.is_file() and entry.name == "SKILL.md":
                found.append(entry)
            elif entry.is_dir():
                walk(entry, 1)
        except OSError:
            continue
    return found


# ------------------------------------------------------------------ 對外

def discover(roots) -> Discovery:
    """掃過每個 root，回傳通過驗證的 Skill 與被拒絕的原因。

    **任何一個 root 出問題都不可以讓回合失敗**——讀不到就當成沒有，繼續看下一個。
    同名時先掃到的贏（root 的順序就是優先順序），後來的記成被拒絕而不是靜默覆蓋：
    「哪個 Skill 生效」不該取決於檔案系統的排列。
    """
    skills: list[Skill] = []
    rejected: list[Rejected] = []
    seen: set[str] = set()

    for raw in roots or ():
        try:
            root = Path(raw).expanduser()
        except (OSError, ValueError, RuntimeError):
            continue
        if not root.is_dir():
            continue
        for candidate in _candidates(root):
            skill, reason = _inspect(candidate, root)
            if skill is None:
                rejected.append(Rejected(str(candidate), reason))
                continue
            if skill.name in seen:
                rejected.append(Rejected(
                    str(candidate),
                    f"已經有同名的 Skill「{skill.name}」，先掃到的優先"))
                continue
            seen.add(skill.name)
            skills.append(skill)
    return Discovery(tuple(skills), tuple(rejected))


def referenced_files(instructions: str) -> list[str]:
    """指令裡**顯式引用**到的 reference。沒被提到的檔案不會被讀。"""
    names: list[str] = []
    for link, code in _REFERENCE.findall(instructions or ""):
        value = (link or code).strip()
        if value and not value.startswith(("http://", "https://", "#")):
            if value not in names:
                names.append(value)
    return names


def load(skill: Skill) -> tuple[str, list[str], list[str]]:
    """載入指令與它顯式引用的 reference。

    回傳 `(指令, 讀到的 reference 文字, 沒讀到的說明)`。
    讀不到的 reference **不會**讓 Skill 失效——指令本身才是主體；但缺了什麼要講，
    不能靜默丟掉，否則模型會照著一份少一半的說明做事。
    """
    try:
        instructions = skill.path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return "", [], [f"指令讀取失敗：{exc}"]

    texts: list[str] = []
    missing: list[str] = []
    for name in referenced_files(instructions):
        target = skill.directory / name
        if not _within(target, skill.root):
            missing.append(f"{name}（跑到 Skill root 外面，沒有讀）")
            continue
        try:
            size = target.stat().st_size
        except OSError:
            missing.append(f"{name}（找不到）")
            continue
        if size > MAX_REFERENCE_BYTES:
            missing.append(f"{name}（{size} 位元組，超過上限）")
            continue
        try:
            texts.append(f"# {name}\n" + target.read_text(
                encoding="utf-8", errors="replace"))
        except OSError as exc:
            missing.append(f"{name}（讀取失敗：{exc}）")
    return instructions, texts, missing


def default_roots(project_root, home=None) -> list[Path]:
    """使用者層級與專案層級的 Skill root。順序就是同名時的優先順序。"""
    base = Path(home) if home else Path.home()
    roots = [base / ".qwen" / "skills"]
    if project_root:
        roots.insert(0, Path(project_root) / ".qwen" / "skills")
    return roots
