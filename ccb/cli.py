"""指令入口。所有子指令的分派都在這裡，邏輯放在各自的模組。

    ccb init                 初始化目前專案
    ccb chat [-p 埠] 　      統一對話介面（網頁）：一個對話、隨時切換後端與模型
    ccb tui                  統一對話介面（終端）：同 chat 但留在命令列
    ccb claude [-m 模型] …   同步後啟動 Claude Code（其餘參數原樣傳給 claude）
    ccb codex  [-m 模型] …   同步後啟動 Codex（其餘參數原樣傳給 codex）
    ccb sync [--recent [N]]  手動同步（--recent 重新匯入最近 N 個 session）
    ccb note "文字"          寫一則手動交接筆記
    ccb status               顯示環境與同步狀態
    ccb tools                顯示本機 Qwen 目前開放的工具與權限
    ccb watch [-i 秒]        背景輪詢，持續自動同步（VSCode 工作流用）
    ccb hook                 安裝 Claude Code Stop hook（自動同步）
    ccb clear                歸檔並清空交接檔
"""

from __future__ import annotations

import argparse
import datetime as _dt
import sys
import time
from pathlib import Path

from . import __version__, claude_source
from .config import Project
from .context import Handoff
from .hooks import install_claude_stop_hook
from .initproj import init_project
from .launcher import find_claude, find_codex, launch
from .sync import rewind_recent, run_sync
from .util import info, ok, warn


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)

    # claude / codex 子指令手動解析：除了 -m/--model 全部原樣透傳，
    # 避免 argparse 把 --continue 之類的底層 CLI 參數當成錯誤。
    if argv and argv[0] in ("claude", "codex"):
        return _run_tool(argv[0], argv[1:])

    parser = _build_parser()
    args = parser.parse_args(argv)

    if not args.command:
        parser.print_help()
        return 0

    project = Project()
    # status 唯讀，不自動建立；其餘使用指令會自動建立 .ai-shared/（像 claude/codex 一樣即開即用）
    if args.command not in ("init", "status", "tools"):
        _auto_init(project)

    handlers = {
        "init": lambda: init_project(project),
        "chat": lambda: _cmd_chat(project, args),
        "tui": lambda: _cmd_tui(project, args),
        "sync": lambda: _cmd_sync(project, args),
        "note": lambda: _cmd_note(project, args),
        "status": lambda: _cmd_status(project),
        "tools": lambda: _cmd_tools(project),
        "watch": lambda: _cmd_watch(project, args),
        "hook": lambda: install_claude_stop_hook(project),
        "clear": lambda: _cmd_clear(project),
    }
    result = handlers[args.command]()
    return result if isinstance(result, int) else 0


# ---------------------------------------------------------------- 子指令實作


def _run_tool(tool: str, rest: list[str]) -> int:
    """解析 `ccb claude/codex` 的 -m/--model，其餘參數原樣傳給底層 CLI。"""
    model: str | None = None
    extra: list[str] = []
    i = 0
    while i < len(rest):
        arg = rest[i]
        if arg in ("-m", "--model") and i + 1 < len(rest):
            model = rest[i + 1]
            i += 2
        elif arg.startswith("--model="):
            model = arg.split("=", 1)[1]
            i += 1
        elif arg == "--" and not extra:
            i += 1  # 允許 `ccb claude -- --某參數` 的慣用寫法
        else:
            extra.append(arg)
            i += 1

    project = Project()
    _auto_init(project, for_tui=True)
    return launch(project, tool, model, extra)


def _auto_init(project: Project, for_tui: bool = False) -> None:
    """首次在此資料夾使用時自動建立 .ai-shared/（僅儲存，不碰使用者檔案）。"""
    from .initproj import ensure_shared
    if ensure_shared(project):
        info(f"首次在此資料夾使用，已自動建立 {project.shared_dir}（僅作用於此資料夾）")
        if for_tui:
            info("提示：想讓原生 claude/codex 開場自動接續交接，可執行一次 ccb init 注入記憶檔")


def _cmd_chat(project: Project, args) -> None:
    from .chat.server import serve  # 延遲載入，不拖慢其他指令
    serve(project, port=args.port, open_browser=not args.no_browser)


def _cmd_tui(project: Project, args=None) -> None:
    from .chat.tui import run_tui  # 延遲載入 curses
    run_tui(project, splash=False if getattr(args, "no_splash", False) else None)


def _cmd_sync(project: Project, args) -> None:
    if args.recent is not None:
        n = args.recent if (args.recent and args.recent > 0) else 1  # 負數/0 視為 1
        info(f"重新匯入最近 {n} 個 session…")
        rewind_recent(project, n)
    run_sync(project, quiet=args.quiet)


def _cmd_note(project: Project, args) -> None:
    Handoff(project).append_note(args.text)
    ok("已寫入手動筆記。")


def _cmd_clear(project: Project) -> None:
    Handoff(project).clear()
    ok("交接檔已歸檔並清空。")


def _cmd_watch(project: Project, args) -> None:
    """每 interval 秒同步一次；有新訊息才輸出，Ctrl+C 結束。"""
    info(f"開始監看（每 {args.interval} 秒），Ctrl+C 結束。")
    try:
        while True:
            counts = run_sync(project, quiet=True)
            total = sum(counts.values())
            if total:
                stamp = _dt.datetime.now().strftime("%H:%M:%S")
                detail = "、".join(f"{k} {v} 則" for k, v in counts.items() if v)
                ok(f"[{stamp}] 同步了 {detail}")
            time.sleep(args.interval)
    except KeyboardInterrupt:
        info("停止監看。")


def _cmd_status(project: Project) -> None:
    cfg = project.config
    state = project.load_state()
    handoff = Handoff(project)

    print(f"ccb v{__version__}")
    print(f"專案根目錄        {project.root}")

    claude_bin = find_claude() or "（找不到）"
    codex_bin = find_codex() or "（找不到，請執行 install.sh）"
    print(f"claude 執行檔     {claude_bin}")
    print(f"codex 執行檔      {codex_bin}")
    print(f"預設模型          claude={cfg['claude_model'] or 'CLI 預設'}  "
          f"codex={cfg['codex_model'] or 'CLI 預設'}  "
          f"qwen={cfg.get('qwen_model') or 'Qwen3.8-27B'}")
    qwen_model = Path(str(cfg.get("qwen_model_path") or "")).expanduser()
    qwen_python = Path(str(cfg.get("qwen_python") or "")).expanduser()
    qwen_ready = qwen_model.is_dir() and qwen_python.is_file()
    print(f"Qwen 本機後端     {'可用' if qwen_ready else '設定不完整'}  "
          f"model={qwen_model}  python={qwen_python}")

    if handoff.path.is_file():
        size_kb = handoff.path.stat().st_size / 1024
        mtime = _dt.datetime.fromtimestamp(handoff.path.stat().st_mtime)
        print(f"交接檔            {handoff.path}（{size_kb:.1f} KB，"
              f"更新於 {mtime:%Y-%m-%d %H:%M}）")
    else:
        print("交接檔            （尚未建立）")

    for name in ("claude", "codex"):
        src = state.get("sources", {}).get(name, {})
        tracked = src.get("files", {})
        active = sum(1 for v in tracked.values() if v.get("match", True))
        last = src.get("last_sync", "從未")
        print(f"{name:6} 來源       追蹤 {active} 個 session，上次同步：{last}")

    claude_dir = claude_source.project_slug(project.root)
    if not (project.root / "CLAUDE.md").is_file():
        warn("CLAUDE.md 不存在 —— 請執行 ccb init")
    if not (project.root / "AGENTS.md").is_file():
        warn("AGENTS.md 不存在 —— 請執行 ccb init")
    print(f"Claude 紀錄目錄   ~/.claude/projects/{claude_dir}")
    tools_on = bool(cfg.get("qwen_tools", True))
    print(f"Qwen 工具層       {'啟用' if tools_on else '關閉'}  "
          f"權限={cfg.get('qwen_permission', 'workspace-write')}  "
          f"網路={'允許' if cfg.get('qwen_allow_network') else '禁止'}"
          f"（細節見 ccb tools）")


def _cmd_tools(project: Project) -> None:
    """列出本機 Qwen 這一輪會拿到哪些工具、在什麼權限下跑。

    工具層是唯一「模型能真的動到檔案」的地方，所以要有一個不必開對話、
    不必載入 52 GB 權重就能檢查的入口——尤其是在別人的專案裡第一次用的時候。
    """
    from .agent.sandbox import PERMISSION_LEVELS, Workspace
    from .agent.tools import TOOL_SPECS, available_tools

    cfg = project.config
    enabled = bool(cfg.get("qwen_tools", True))
    permission = str(cfg.get("qwen_permission") or "workspace-write")
    allow_network = bool(cfg.get("qwen_allow_network", False))
    names = cfg.get("qwen_tool_names") or None

    print(f"專案根目錄        {project.root}")
    print(f"工具層            {'啟用' if enabled else '關閉（qwen_tools=false，純聊天）'}")
    if permission not in PERMISSION_LEVELS:
        warn(f"qwen_permission 值 {permission!r} 無效，執行時會退回 workspace-write")
        permission = "workspace-write"
    print(f"權限模式          {permission}")
    print(f"網路              {'允許（已關閉離線保證）' if allow_network else '禁止（預設，對話不出本機）'}")
    print(f"每回合上限        {cfg.get('qwen_max_iterations', 12)} 輪 / "
          f"{cfg.get('qwen_turn_timeout', 900)} 秒 / "
          f"工具輸出 {cfg.get('qwen_tool_budget_chars', 120000)} 字元")

    if not enabled:
        return
    workspace = Workspace(project.root, permission=permission,
                          allow_network=allow_network)
    active = {spec.name for spec in available_tools(
        workspace, [str(n) for n in names] if isinstance(names, list) and names else None)}
    print("\n工具：")
    for spec in TOOL_SPECS:
        mark = "✓" if spec.name in active else "✗"
        reason = "" if spec.name in active else (
            "（權限不足）" if not workspace.allows(spec.need) else "（不在 qwen_tool_names 白名單）")
        gist = spec.description.split("。", 1)[0] + "。"   # 只取第一句，別把整段描述倒出來
        print(f"  {mark} {spec.name:<12} {gist}{reason}")

    if allow_network:
        warn("qwen_allow_network=true：模型可以執行 curl / git clone 等指令，"
             "「對話不離開這台 Mac」的保證已不成立。")
    if permission == "full-access":
        warn("qwen_permission=full-access：路徑邊界與危險指令攔截全部解除，"
             "等同把 shell 交給模型，只在你信任的專案裡開。")


# ---------------------------------------------------------------- 參數定義


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ccb",
        description="Claude-Codex Bridge：讓 Claude Code 與 Codex 共享對話上下文。",
    )
    parser.add_argument("--version", action="version", version=f"ccb {__version__}")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("init", help="初始化目前專案（建立 .ai-shared/、注入記憶檔）")

    p = sub.add_parser("chat", help="統一對話介面（網頁）：隨時切換後端與模型，免複製上下文")
    p.add_argument("-p", "--port", type=int, default=8765, help="埠號（預設 8765）")
    p.add_argument("--no-browser", action="store_true", help="不自動開瀏覽器")

    p = sub.add_parser("tui", help="統一對話介面（終端）：同 chat 但留在命令列，不開瀏覽器")
    p.add_argument("--no-splash", action="store_true",
                   help="略過啟動畫面，直接載入最近的對話")

    for tool in ("claude", "codex"):
        p = sub.add_parser(tool, help=f"同步後啟動 {tool}（其餘參數原樣傳入）")
        p.add_argument("-m", "--model", help="本次使用的模型（覆寫 config.json）")
        p.add_argument("extra", nargs=argparse.REMAINDER,
                       help=f"傳給 {tool} CLI 的其他參數")

    p = sub.add_parser("sync", help="手動同步兩邊的新對話到交接檔")
    p.add_argument("--recent", nargs="?", const=1, type=int, metavar="N",
                   help="重新匯入最近 N 個 session（預設 1）")
    p.add_argument("--quiet", action="store_true", help="安靜模式（給 hook 用）")

    p = sub.add_parser("note", help="寫一則手動交接筆記")
    p.add_argument("text", help="筆記內容")

    sub.add_parser("status", help="顯示環境與同步狀態")
    sub.add_parser("tools", help="顯示本機 Qwen 目前開放的工具與權限")

    p = sub.add_parser("watch", help="背景輪詢自動同步（VSCode 工作流）")
    p.add_argument("-i", "--interval", type=int, default=20, metavar="秒",
                   help="輪詢間隔秒數（預設 20）")

    sub.add_parser("hook", help="安裝 Claude Code Stop hook：每輪對話後自動同步")
    sub.add_parser("clear", help="歸檔並清空交接檔")
    return parser


if __name__ == "__main__":
    sys.exit(main())
