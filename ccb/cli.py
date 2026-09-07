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
    ccb prompt …             管理提示詞設定檔（改變 AI 的取向）
    ccb route …              檢視或調整「自動」模式的路由取向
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
from .config import DEFAULTS, Project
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
    if args.command in {"chat", "tui"} and args.job_runtime is not None:
        project._job_runtime_override = args.job_runtime
    if args.command in {"chat", "tui"} and args.tool_registry is not None:
        project._tool_registry_override = args.tool_registry
    if args.command in {"chat", "tui"} and args.process_sandbox is not None:
        project._process_sandbox_override = args.process_sandbox
    if args.command in {"chat", "tui"}:
        for key in ("provider", "image", "connection"):
            value = getattr(args, "sandbox_" + key)
            if value is not None:
                setattr(project, "_sandbox_" + key + "_override", value)
    if args.command in {"chat", "tui"} and args.model_capabilities is not None:
        project._model_capabilities_override = args.model_capabilities
    # status 唯讀，不自動建立；其餘使用指令會自動建立 .ai-shared/（像 claude/codex 一樣即開即用）
    if args.command not in ("init", "status", "tools", "route"):
        _auto_init(project)

    handlers = {
        "init": lambda: init_project(project),
        "chat": lambda: _cmd_chat(project, args),
        "tui": lambda: _cmd_tui(project, args),
        "sync": lambda: _cmd_sync(project, args),
        "note": lambda: _cmd_note(project, args),
        "status": lambda: _cmd_status(project),
        "tools": lambda: _cmd_tools(project),
        "prompt": lambda: _cmd_prompt(project, args),
        "route": lambda: _cmd_route(project, args),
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


def _print_capabilities(project):
    from .model_profiles import capability_catalog, project_config
    catalog = capability_catalog(project_config(project))
    print(f"模型能力模式      {catalog['mode']}（{catalog['revision'][:12]}）")
    for backend, entry in catalog["backends"].items():
        effort = entry["effort"]
        print(f"{backend} effort     {effort.get('dispatch', '能力設定無效')}")
        if effort.get("status") == "unverified-passthrough":
            print("                  此模型支援未驗證，CLI 拒絕時直接回報")
        for reason in entry["reasons"]:
            print("                  " + reason)


def _cmd_status(project: Project) -> None:
    cfg = project.config
    state = project.load_state()
    handoff = Handoff(project)
    _print_capabilities(project)

    print(f"ccb v{__version__}")
    print(f"專案根目錄        {project.root}")

    claude_bin = find_claude() or "（找不到）"
    codex_bin = find_codex() or "（找不到，請執行 install.sh）"
    print(f"claude 執行檔     {claude_bin}")
    print(f"codex 執行檔      {codex_bin}")
    # Qwen 這一格顯示的是實際會載入的權重版本，不是 qwen_model 那個字串。
    from .chat.backends import variant_model_name
    print(f"預設模型          claude={cfg['claude_model'] or 'CLI 預設'}  "
          f"codex={cfg['codex_model'] or 'CLI 預設'}  "
          f"qwen={variant_model_name(cfg)}")
    # 檢查目前選用的那個版本，不是永遠檢查原檔——切到別的版本之後
    # 這裡如果還報 27B 的路徑「可用」，就等於沒檢查。
    from .chat.backends import _model_variant, _qwen_model_path
    qwen_model = _qwen_model_path(cfg)
    runtime_key = ("qwen_vlm_python"
                   if str(cfg.get("qwen_server") or "") == "mlx_vlm"
                   else "qwen_python")
    qwen_python = Path(str(cfg.get(runtime_key) or "")).expanduser()
    qwen_ready = qwen_model.is_dir() and qwen_python.is_file()
    print(f"Qwen 本機後端     {'可用' if qwen_ready else '設定不完整'}  "
          f"版本={_model_variant(cfg)}  model={qwen_model}  python={qwen_python}")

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
          f"Web={'允許' if cfg.get('qwen_web_access') else '禁止'}  "
          f"shell網路={'允許' if cfg.get('qwen_allow_network') else '禁止'}"
          f"（細節見 ccb tools）")


def _cmd_tools(project: Project) -> None:
    """列出本機 Qwen 這一輪會拿到哪些工具、在什麼權限下跑。

    工具層是唯一「模型能真的動到檔案」的地方，所以要有一個不必開對話、
    不必載入 52 GB 權重就能檢查的入口——尤其是在別人的專案裡第一次用的時候。
    """
    from .agent.sandbox import PERMISSION_LEVELS, Workspace
    from .agent.tools import PARENT_TOOLS, TOOL_SPECS, available_tools

    _print_capabilities(project)
    cfg = project.config
    enabled = bool(cfg.get("qwen_tools", True))
    permission = str(cfg.get("qwen_permission") or "workspace-write")
    allow_network = bool(cfg.get("qwen_allow_network", False))
    allow_web = bool(cfg.get("qwen_web_access", False))
    writable_workers = bool(cfg.get("qwen_writable_workers", True))
    names = cfg.get("qwen_tool_names") or None

    print(f"專案根目錄        {project.root}")
    print(f"工具層            {'啟用' if enabled else '關閉（qwen_tools=false，純聊天）'}")
    if permission not in PERMISSION_LEVELS:
        warn(f"qwen_permission 值 {permission!r} 無效，執行時會退回 workspace-write")
        permission = "workspace-write"
    print(f"權限模式          {permission}")
    print(f"受控 Web          {'允許（公開 HTTPS 搜尋／讀取／下載）' if allow_web else '禁止（預設）'}")
    print(f"shell 網路        {'允許（curl / remote Git / 安裝；離線保證失效）' if allow_network else '禁止（預設）'}")
    print(f"可寫 worker       {'啟用（乾淨 Git、最多兩個）' if writable_workers else '關閉（parent 串行）'}")
    print(f"每回合上限        {cfg.get('qwen_max_iterations', 12)} 輪 / "
          f"{cfg.get('qwen_turn_timeout', 900)} 秒 / "
          f"工具輸出 {cfg.get('qwen_tool_budget_chars', 120000)} 字元")

    if not enabled:
        return
    workspace = Workspace(project.root, permission=permission,
                          allow_network=allow_network, allow_web=allow_web)
    active = {spec.name for spec in available_tools(
        workspace, [str(n) for n in names] if isinstance(names, list) and names else None,
        include_writable_workers=writable_workers)}
    print("\n工具：")
    for spec in TOOL_SPECS:
        mark = "✓" if spec.name in active else "✗"
        reason = "" if spec.name in active else (
            "（權限不足）" if not workspace.allows(spec.need) else
            "（qwen_web_access 關閉）" if spec.requires_web and not allow_web else
            "（qwen_writable_workers 關閉）" if spec.name in PARENT_TOOLS
            and not writable_workers else
            "（不在 qwen_tool_names 白名單）")
        gist = spec.description.split("。", 1)[0] + "。"   # 只取第一句，別把整段描述倒出來
        print(f"  {mark} {spec.name:<12} {gist}{reason}")

    if allow_network:
        warn("qwen_allow_network=true：模型可以執行 curl / git clone 等指令，"
             "「對話不離開這台 Mac」的保證已不成立。")
    if allow_web:
        warn("qwen_web_access=true：搜尋詞與讀取的公開網頁會離開本機；"
             "shell 網路權限仍維持獨立。")
    if permission == "full-access":
        warn("qwen_permission=full-access：路徑邊界與危險指令攔截全部解除，"
             "等同把 shell 交給模型，只在你信任的專案裡開。")


def _cmd_prompt(project: Project, args) -> int:
    """管理提示詞設定檔。這是「改變 AI 取向」的入口。"""
    from . import prompts
    from .initproj import apply_prompt_profile

    action = args.action or "list"
    target = (args.target or "").strip()

    try:
        if action == "list":
            active = prompts.active_name(project)
            mine = prompts.list_profiles(project)
            print(f"目前啟用：{active or '（無，使用各後端預設取向）'}")
            print(f"存放位置：{prompts.prompts_dir(project)}")
            if mine:
                print("\n專案內的設定檔：")
                for item in mine:
                    mark = "●" if item["name"] == active else " "
                    print(f"  {mark} {item['name']:<14} {item['chars']:>5} 字元  "
                          f"{item['title']}")
            else:
                print("\n專案內還沒有設定檔。")
            builtins = prompts.list_builtins()
            if builtins:
                print("\n內建範例（ccb prompt import --builtin 名稱）：")
                for item in builtins:
                    print(f"    {item['name']:<14} {item['chars']:>5} 字元  "
                          f"{item['title']}")
            print("\n用法：ccb prompt import <檔案> [--name 名稱] [--force]")
            print("      ccb prompt use <名稱>   /  ccb prompt use off  停用")
            return 0

        if action == "import":
            if args.builtin:
                source = prompts.BUILTIN_DIR / f"{prompts.normalise_name(args.builtin)}.md"
                path = prompts.import_profile(project, source, args.name or args.builtin,
                                              overwrite=args.force)
            else:
                if not target:
                    warn("請指定要匯入的檔案：ccb prompt import <檔案>")
                    return 1
                path = prompts.import_profile(project, target, args.name,
                                              overwrite=args.force)
            ok(f"已匯入 {path.name} → {path}")
            info(f"啟用它：ccb prompt use {path.stem}")
            return 0

        if action == "show":
            name = target or prompts.active_name(project)
            if not name:
                warn("目前沒有啟用任何設定檔；用 ccb prompt show <名稱> 指定一份")
                return 1
            print(prompts.read_profile(project, name).rstrip())
            return 0

        if action in ("use", "off"):
            name = "" if action == "off" or target.lower() in ("off", "none", "無") else target
            if action == "use" and not target:
                warn("請指定名稱：ccb prompt use <名稱>（停用用 ccb prompt use off）")
                return 1
            applied = prompts.set_active(project, name or None)
            count = apply_prompt_profile(project)
            if applied:
                ok(f"已啟用取向「{applied}」")
            else:
                ok("已停用取向設定，回到各後端的預設行為")
            info("Qwen 立刻生效；Claude / Codex 要等下一個新 session 才會讀到"
                 f"（已更新 {count} 個記憶檔）")
            return 0

        if action == "delete":
            if not target:
                warn("請指定名稱：ccb prompt delete <名稱>")
                return 1
            if prompts.active_name(project) == prompts.normalise_name(target):
                prompts.set_active(project, None)
                apply_prompt_profile(project, quiet=True)
            prompts.delete_profile(project, target)
            ok(f"已刪除「{target}」")
            return 0
    except prompts.PromptError as exc:
        warn(str(exc))
        return 1
    warn(f"未知的子指令：{action}")
    return 1


_BIAS_HELP = {
    "balanced": "照 routes 表（預設）",
    "local": "盡量用本機 Qwen（生圖除外，本機做不到）",
    "quality": "維持路由的後端，但一律用該後端最強的模型",
    "fast": "維持路由的後端，但一律用最快最省的模型",
}


def _cmd_route(project: Project, args) -> int:
    """檢視或調整自動路由的取向。"""
    cfg = project.config
    action = args.action or "show"

    # show 是唯讀的（所以 route 不在自動初始化名單裡），但 bias/classifier 會寫檔，
    # 這時才需要 .ai-shared/ 存在。
    if action in ("bias", "classifier"):
        _auto_init(project)

    if action == "bias":
        value = (args.value or "").strip().lower()
        if value not in _BIAS_HELP:
            warn(f"取向只能是：{'、'.join(_BIAS_HELP)}")
            return 1
        project.update_config({"route_bias": value})
        ok(f"路由取向已設為 {value}（{_BIAS_HELP[value]}）")
        return 0

    if action == "reset":
        _auto_init(project)
        project.update_config({"routes": DEFAULTS["routes"],
                               "bias_models": DEFAULTS["bias_models"]})
        ok("路由表已還原成目前版本的預設值（含 local → Qwen 與各類別的描述/關鍵字）")
        info("你之前自訂的類別會被覆蓋；原本的值仍在 git 或備份裡的話可以手動貼回")
        return 0

    if action == "classifier":
        value = (args.value or "").strip().lower()
        if value not in ("claude", "qwen", "keyword"):
            warn("分類器只能是：claude（準）、qwen（離線）、keyword（不呼叫模型）")
            return 1
        project.update_config({"router_backend": value})
        ok(f"意圖分類器已設為 {value}")
        return 0

    routes = cfg.get("routes") or {}
    bias = cfg.get("route_bias", "balanced")
    who = cfg.get("router_backend", "claude")
    print(f"分類器      {who}"
          + (f"（模型 {cfg.get('router_model')}）" if who == "claude" else ""))
    print(f"整體取向    {bias}　{_BIAS_HELP.get(bias, '')}")
    print("\n類別 → 後端：")
    reaches_qwen = False
    for name, route in routes.items():
        if not isinstance(route, dict):
            continue
        reaches_qwen = reaches_qwen or route.get("backend") == "qwen"
        model = route.get("model") or "預設"
        print(f"  {name:<12} → {route.get('backend', 'claude'):<7} · {model:<16}"
              f"{route.get('description', '')}")
    if not reaches_qwen:
        warn("沒有任何類別會路由到 Qwen——自動模式下永遠不會用到本機模型")
    # 舊版寫下的 config.json 只有 backend/model，沒有描述與關鍵字——
    # 那會讓分類器的提示詞變成「（未描述）」，分類品質直接掉下來。
    stale = [n for n, r in routes.items()
             if isinstance(r, dict) and not r.get("description")]
    if stale:
        warn(f"這些類別沒有 description：{'、'.join(stale)}"
             f"——分類器看不到說明，準度會下降")
        info("用 ccb route reset 還原成目前版本的預設路由表（含描述與關鍵字）")
    print("\n用法：ccb route bias <balanced|local|quality|fast>")
    print("      ccb route classifier <claude|qwen|keyword>")
    print("      ccb route reset          還原成預設路由表")
    print("      類別與關鍵字直接編輯 .ai-shared/config.json 的 routes")
    return 0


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
    p.add_argument("--model-capabilities", choices=("legacy", "observe", "enforce"),
                   help="本次啟動的模型能力模式；不改原生設定或載入模型探測")
    p.add_argument("--process-sandbox", choices=("legacy", "required"),
                   help="程序隔離要求；原生限制未通過時 required 拒絕執行")
    p.add_argument("--sandbox-provider", choices=("native", "podman"), help="隔離 provider；podman 使用明示 Linux runtime")
    p.add_argument("--sandbox-image", help="已安裝的 ccb sandbox ABI image；不自動下載")
    p.add_argument("--sandbox-connection", help="既有本機 Podman connection 名稱")
    p.add_argument("--tool-registry", choices=("legacy", "observe", "enforce"),
                   help="本次啟動的工具註冊模式；enforce 需要 --job-runtime enforce")
    p.add_argument("--job-runtime", choices=("legacy", "observe", "enforce"),
                   help="本次啟動的工作管理模式；不修改專案設定")

    p = sub.add_parser("tui", help="統一對話介面（終端）：同 chat 但留在命令列，不開瀏覽器")
    p.add_argument("--model-capabilities", choices=("legacy", "observe", "enforce"),
                   help="本次啟動的模型能力模式；不改原生設定或載入模型探測")
    p.add_argument("--process-sandbox", choices=("legacy", "required"),
                   help="程序隔離要求；原生限制未通過時 required 拒絕執行")
    p.add_argument("--sandbox-provider", choices=("native", "podman"), help="隔離 provider；podman 使用明示 Linux runtime")
    p.add_argument("--sandbox-image", help="已安裝的 ccb sandbox ABI image；不自動下載")
    p.add_argument("--sandbox-connection", help="既有本機 Podman connection 名稱")
    p.add_argument("--tool-registry", choices=("legacy", "observe", "enforce"),
                   help="本次啟動的工具註冊模式；enforce 需要 --job-runtime enforce")
    p.add_argument("--no-splash", action="store_true",
                   help="略過啟動畫面，直接載入最近的對話")
    p.add_argument("--job-runtime", choices=("legacy", "observe", "enforce"),
                   help="本次啟動的工作管理模式；不修改專案設定")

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

    p = sub.add_parser("prompt", help="管理提示詞設定檔（改變 AI 的取向）")
    p.add_argument("action", nargs="?", default="list",
                   choices=["list", "import", "show", "use", "off", "delete"],
                   help="預設 list")
    p.add_argument("target", nargs="?", default="", help="檔案路徑或設定檔名稱")
    p.add_argument("--name", help="匯入時指定名稱（預設用檔名）")
    p.add_argument("--builtin", help="改為匯入內建範例")
    p.add_argument("--force", action="store_true", help="覆寫同名設定檔")

    p = sub.add_parser("route", help="檢視或調整「自動」模式的路由取向")
    p.add_argument("action", nargs="?", default="show",
                   choices=["show", "bias", "classifier", "reset"], help="預設 show")
    p.add_argument("value", nargs="?", default="", help="要設定的值")

    p = sub.add_parser("watch", help="背景輪詢自動同步（VSCode 工作流）")
    p.add_argument("-i", "--interval", type=int, default=20, metavar="秒",
                   help="輪詢間隔秒數（預設 20）")

    sub.add_parser("hook", help="安裝 Claude Code Stop hook：每輪對話後自動同步")
    sub.add_parser("clear", help="歸檔並清空交接檔")
    return parser


if __name__ == "__main__":
    sys.exit(main())
