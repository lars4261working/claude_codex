"""列舉各後端可用的內建 skill（讀 SKILL.md 的 frontmatter）。

- Codex：$CODEX_HOME/skills/**/SKILL.md（含 .system 內建）
- Claude：~/.claude/skills、專案 .claude/skills、以及已安裝的 marketplace 外掛 skill

選 skill 後，TUI 會把「請使用 <name> skill」提示詞包進訊息——兩個 CLI 都靠
prompt 觸發對應 skill（Codex 也會自動啟用，明講更保險）。
"""

from __future__ import annotations

import re
from pathlib import Path

from ..config import CODEX_HOME, HOME


def _parse_skill(path: Path) -> dict | None:
    """從 SKILL.md 的 YAML frontmatter 取 name / description。"""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    name, desc = None, ""
    # 只掃前 40 行的 frontmatter 區
    for line in text.splitlines()[:40]:
        m = re.match(r'\s*name:\s*(.+?)\s*$', line)
        if m and name is None:
            name = _clean_scalar(m.group(1))
        m = re.match(r'\s*description:\s*(.+?)\s*$', line)
        if m and not desc:
            desc = _clean_scalar(m.group(1))
    if not name:
        name = path.parent.name
    return {"name": name, "description": desc[:120], "path": str(path)}


def _clean_scalar(val: str) -> str:
    """去除成對引號（單/雙）；YAML 區塊標記（>、|、>- 等）視為無內文。"""
    val = val.strip()
    if val in (">", "|", ">-", "|-", ">+", "|+", ""):
        return ""
    if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
        val = val[1:-1]
    return val.strip()


def _collect(globs: list[Path]) -> list[dict]:
    seen = set()
    out = []
    for base in globs:
        if not base.is_dir():
            continue
        for skill_md in sorted(base.rglob("SKILL.md")):
            info = _parse_skill(skill_md)
            if info and info["name"] not in seen:
                seen.add(info["name"])
                out.append(info)
    return out


def list_skills(backend: str, project_root: Path | None = None) -> list[dict]:
    """回傳該後端可用的 skill 清單 [{name, description, path}]。"""
    if backend == "codex":
        return _collect([CODEX_HOME / "skills"])
    if backend == "claude":
        bases = [HOME / ".claude" / "skills",
                 HOME / ".claude" / "plugins" / "marketplaces"]
        if project_root:
            bases.append(Path(project_root) / ".claude" / "skills")
        return _collect(bases)
    return []


def skill_prefix(name: str) -> str:
    """把選到的 skill 包成一句提示詞前綴，接在使用者訊息前。"""
    return f"（請使用 {name} skill 完成以下任務）\n"
