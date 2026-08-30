"""啟動 claude / codex CLI，前後各自動同步一次。

流程（以 `ccb codex` 為例）：
    1. sync  —— 把「另一邊」（Claude）剛講完的內容收進 HANDOFF.md
    2. 啟動 codex（互動模式），Codex 開場會依 AGENTS.md 指示讀 HANDOFF.md
    3. 使用者結束 codex 後再 sync 一次 —— 這段對話立刻可供下一個工具使用

Codex 若不在 PATH 上，會自動到 VSCode 擴充套件目錄找官方隨附的執行檔。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from .config import HOME, Project, effort_value
from .sync import run_sync
from .util import error, info

# VSCode 的 Codex 擴充套件會把 CLI 執行檔放在這裡（依版本命名多個目錄）
_CODEX_EXT_GLOB = ".vscode/extensions/openai.chatgpt-*/bin/linux-x86_64/codex"


def find_claude() -> str | None:
    return shutil.which("claude")


def find_codex() -> str | None:
    """PATH 優先；找不到就用最新版 VSCode 擴充套件內的執行檔。"""
    found = shutil.which("codex")
    if found:
        return found
    candidates = sorted(
        HOME.glob(_CODEX_EXT_GLOB),
        key=lambda p: p.stat().st_mtime,
    )
    return str(candidates[-1]) if candidates else None


def _inside_ai_cli() -> str | None:
    """偵測是否正在另一個 AI CLI 的殼裡執行（把指令打進對話框的常見失誤）。

    互動式 TUI 疊在另一個 AI 裡面只會卡在背景看不到，直接擋下並提示。
    """
    if os.environ.get("CLAUDECODE") or os.environ.get("CLAUDE_CODE_ENTRYPOINT"):
        return "Claude Code"
    if any(key.startswith("CODEX_") for key in os.environ):
        return "Codex"
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return "非互動式環境"
    return None


def launch(project: Project, tool: str, model: str | None,
           extra_args: list[str]) -> int:
    """同步 → 啟動 CLI → 結束後再同步。回傳 CLI 的結束碼。"""
    host = _inside_ai_cli()
    if host:
        error(f"偵測到你在 {host} 裡面執行 `ccb {tool}`——這樣新工具只會開在背景，看不到畫面。")
        info("正確做法：先離開目前的 AI（Codex 用 Ctrl+C 或 /quit；Claude 用 Ctrl+C 兩次），")
        info(f"回到 shell 提示字元（$）再執行 `ccb {tool}`；或另開一個終端機分頁執行。")
        info("交接檔已是最新，切換過去脈絡不會斷。")
        run_sync(project, quiet=True)  # 至少把目前對話收進交接檔
        return 1

    binary = find_claude() if tool == "claude" else find_codex()
    if not binary:
        error(f"找不到 {tool} 執行檔。請先執行 install.sh，或確認已安裝 {tool}。")
        return 127

    # 模型：指令列 > 專案 config.json > CLI 預設
    model = model or project.config.get(f"{tool}_model")

    info("啟動前同步交接檔…")
    run_sync(project, quiet=True)

    # 思考強度沿用同一份設定（`ccb tui` 的 /effort 與設定浮層改的就是它），
    # 這樣同一個專案在原生 CLI 與 ccb 對話介面裡想得一樣深。空字串＝不帶。
    effort = effort_value(project.config, tool)

    cmd = [binary]
    if model:
        # 兩個 CLI 都吃 --model（codex 亦支援 -m）
        cmd += ["--model", model]
    if effort:
        # claude 有專用旗標；codex 走 config 覆寫（值先被當 TOML 解析）
        cmd += (["--effort", effort] if tool == "claude"
                else ["-c", f'model_reasoning_effort="{effort}"'])
    cmd += extra_args

    info(f"啟動 {tool}" + (f"（模型：{model}）" if model else "")
         + (f"（強度：{effort}）" if effort else "")
         + "，結束後會自動回收本次對話。")
    code = subprocess.call(cmd, cwd=project.root)

    counts = run_sync(project, quiet=True)
    harvested = counts.get(tool, 0)
    if harvested:
        info(f"已把本次 {tool} 對話（{harvested} 則訊息）寫入 HANDOFF.md，"
             f"可直接切換到另一個工具。")
    return code
