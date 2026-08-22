"""安裝 Claude Code 的 Stop hook，讓每輪對話結束自動執行 `ccb sync`。

寫入專案的 .claude/settings.json（版控可共享）。裝了之後，
在 VSCode 或終端機用 Claude Code，每講完一輪，內容就自動進 HANDOFF.md，
切去 Codex 時完全不需要手動同步。

Codex 端沒有等效的專案級 hook，改由 `ccb codex` 啟動前同步、
或 `ccb watch` 背景輪詢來補（見 docs/USAGE.md）。
"""

from __future__ import annotations

import json

from .config import Project
from .util import info, ok

_HOOK_COMMAND = "ccb sync --quiet"


def install_claude_stop_hook(project: Project) -> None:
    settings_path = project.root / ".claude" / "settings.json"
    settings_path.parent.mkdir(parents=True, exist_ok=True)

    settings: dict = {}
    if settings_path.is_file():
        try:
            settings = json.loads(settings_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            info(f"{settings_path} 不是合法 JSON，將重新建立。")
    if not isinstance(settings, dict):        # 合法 JSON 但非物件
        info(f"{settings_path} 結構不符（非物件），將重新建立。")
        settings = {}

    hooks = settings.get("hooks")
    if not isinstance(hooks, dict):           # hooks 欄位型別不符也修正
        hooks = {}
        settings["hooks"] = hooks
    stop_hooks = hooks.get("Stop")
    if not isinstance(stop_hooks, list):
        stop_hooks = []
        hooks["Stop"] = stop_hooks
    if _already_installed(stop_hooks):
        info("Stop hook 已存在，略過。")
        return

    stop_hooks.append({
        "hooks": [{"type": "command", "command": _HOOK_COMMAND}],
    })
    settings_path.write_text(
        json.dumps(settings, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    ok(f"已在 {settings_path} 安裝 Stop hook：每輪 Claude 對話結束自動同步。")


def _already_installed(stop_hooks: list) -> bool:
    for group in stop_hooks:
        if not isinstance(group, dict):
            continue
        for hook in group.get("hooks", []) or []:
            if isinstance(hook, dict) and "ccb sync" in hook.get("command", ""):
                return True
    return False
