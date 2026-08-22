"""共享交接檔 HANDOFF.md 的管理。

HANDOFF.md 是整套系統的核心：兩個 AI 的對話都會被增量寫進來，
而 CLAUDE.md / AGENTS.md 會指示各自的 AI 在開工前先讀這個檔。

檔案結構（以 `## ` 開頭的段落為單位）：

    # AI 共享交接區          ← 固定表頭（HEADER）
    ## [時間] 來自 Claude Code
    **使用者：** ...
    **Claude：** ...
    ## [時間] 手動筆記
    ...

段落是輪替（rotation）的最小單位：檔案過大時，整段搬進 archive/。
"""

from __future__ import annotations

import datetime as _dt

from .config import Project
from .util import truncate

HEADER = """# AI 共享交接區（由 ccb 自動維護）

> 這個檔案記錄 Claude Code 與 Codex 在本專案的近期對話交接。
> 由 `ccb sync` 自動追加，請勿手動編輯（手動筆記請用 `ccb note "..."`）。
> 越下面的段落越新。
"""

# 訊息角色 → 交接檔中顯示的名稱
_ROLE_LABEL = {
    "user": "使用者",
    "claude": "Claude",
    "codex": "Codex",
}

_SOURCE_LABEL = {
    "claude": "Claude Code",
    "codex": "Codex",
    "note": "手動筆記",
}


def _now() -> str:
    return _dt.datetime.now().strftime("%Y-%m-%d %H:%M")


class Handoff:
    """對 HANDOFF.md 的所有讀寫都經過這個類別。"""

    def __init__(self, project: Project):
        self.project = project
        self.path = project.handoff_file

    # ------------------------------------------------------------ 建立 / 讀取

    def ensure_exists(self) -> None:
        if not self.path.is_file():
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(HEADER, encoding="utf-8")

    def read(self) -> str:
        return self.path.read_text(encoding="utf-8") if self.path.is_file() else ""

    # ------------------------------------------------------------ 追加內容

    def append_messages(self, source: str, messages: list[dict]) -> None:
        """把一批訊息以一個段落追加到檔尾。

        messages 的每一項：{"role": "user"|"claude"|"codex", "text": str}
        """
        if not messages:
            return
        self.ensure_exists()
        limit = self.project.config["max_msg_chars"]

        lines = [f"\n## [{_now()}] 來自 {_SOURCE_LABEL.get(source, source)}\n"]
        for msg in messages:
            label = _ROLE_LABEL.get(msg["role"], msg["role"])
            lines.append(f"**{label}：** {truncate(msg['text'], limit)}\n")

        with self.path.open("a", encoding="utf-8") as fh:
            fh.write("\n".join(lines))
        self.rotate_if_needed()

    def append_note(self, text: str) -> None:
        """使用者手動補充的交接筆記。"""
        self.ensure_exists()
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(f"\n\n## [{_now()}] 手動筆記\n\n{text.strip()}\n")

    # ------------------------------------------------------------ 輪替 / 清空

    def rotate_if_needed(self) -> bool:
        """檔案超過 max_handoff_kb 時，把較舊段落搬進 archive/，保留最近段落。"""
        cfg = self.project.config
        if not self.path.is_file():
            return False
        if self.path.stat().st_size <= cfg["max_handoff_kb"] * 1024:
            return False

        content = self.read()
        sections = _split_sections(content)

        keep_bytes = cfg["keep_recent_kb"] * 1024
        kept: list[str] = []
        size = 0
        for section in reversed(sections):  # 從最新往回保留
            size += len(section.encode("utf-8"))
            if size > keep_bytes and kept:
                break
            kept.insert(0, section)
        archived = sections[: len(sections) - len(kept)]

        if archived:
            self._archive("\n".join(archived))

        self.path.write_text(HEADER + "\n" + "\n".join(kept), encoding="utf-8")
        return bool(archived)

    def clear(self) -> None:
        """整份歸檔後重建空白交接檔。"""
        if self.path.is_file() and self.read().strip() != HEADER.strip():
            self._archive(self.read())
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(HEADER, encoding="utf-8")

    def _archive(self, content: str) -> None:
        """把內容附加到「當日」的歸檔檔（附加而非覆寫，避免同日多次輪替互相蓋掉）。"""
        self.project.archive_dir.mkdir(parents=True, exist_ok=True)
        stamp = _dt.datetime.now().strftime("%Y%m%d")
        archive_file = self.project.archive_dir / f"HANDOFF-{stamp}.md"
        with archive_file.open("a", encoding="utf-8") as fh:
            if fh.tell() == 0:
                fh.write(f"# 交接檔歸檔（{stamp}）\n")
            fh.write("\n" + content.strip() + "\n")


def _split_sections(content: str) -> list[str]:
    """去掉表頭後，把內容切成以 `## ` 開頭的段落清單。"""
    body = content
    if body.startswith(HEADER):
        body = body[len(HEADER):]
    sections: list[str] = []
    current: list[str] = []
    for line in body.splitlines(keepends=True):
        if line.startswith("## ") and current:
            sections.append("".join(current))
            current = []
        current.append(line)
    if current and "".join(current).strip():
        sections.append("".join(current))
    return sections
