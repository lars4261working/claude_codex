"""斜線指令註冊表。

指令集中在這裡而不是散在 controller 裡，是為了讓「說明、自動補全、錯字建議」
三件事共用同一份真相——加一個指令只要加一筆 Command，help 與補全會自動跟上。

分組沿用使用者的心智模型（做事 / 上下文 / 輸出 / 設定），不是按實作分。
"""

from __future__ import annotations

import difflib
import os
import platform
import shlex
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import compact as compact_mod
from .conversation import BACKENDS

GROUPS = ("做事", "上下文", "輸出", "設定", "其他")


@dataclass(frozen=True)
class Command:
    name: str                       # 含斜線，例如 "/compact"
    group: str
    summary: str
    handler: Callable
    arg_hint: str = ""              # 參數提示，例如 "<關鍵字>"
    aliases: tuple[str, ...] = field(default_factory=tuple)

    @property
    def display(self) -> str:
        return f"{self.name} {self.arg_hint}".strip()


# --------------------------------------------------------------- 做事

def _cmd_backend(ctl, arg, *, mode):
    ctl.set_mode(mode)


def _cmd_model(ctl, arg):
    ctl.set_model(arg)


def _cmd_stop(ctl, arg):
    ctl.stop()


def _cmd_new(ctl, arg):
    ctl.new_conversation()


def _cmd_resume(ctl, arg):
    ctl.request_view("overlay", "conv")


def _cmd_continue(ctl, arg):
    """Continue Qwen task state; /resume remains conversation switching."""
    ctl.continue_qwen_task()


def _cmd_again(ctl, arg):
    """換一個 AI 重答上一題——ccb 的招牌動作。"""
    backend = arg.strip().lstrip("/").lower()
    if backend and backend not in ("auto", *BACKENDS):
        ctl.notify(f"未知後端「{backend}」；可用：auto、{'、'.join(BACKENDS)}")
        return
    text = ctl.pop_last_exchange()
    if text is None:
        return
    if backend:
        ctl.set_mode(backend, quiet=True)
    ctl.notify(f"用「{ctl.mode_label()}」重答上一題")
    ctl.submit(text)


def _cmd_rewind(ctl, arg):
    """撤回最後一輪，並把問題放回輸入框讓你改寫。"""
    text = ctl.pop_last_exchange()
    if text is None:
        return
    ctl.request_view("input", text)
    ctl.notify("已撤回上一輪，問題已放回輸入框")


# --------------------------------------------------------------- 上下文

def _cmd_compact(ctl, arg):
    ctl.start_compact(arg, replace=True)


def _cmd_recap(ctl, arg):
    ctl.start_compact(arg, replace=False)


def _cmd_artifact(ctl, arg):
    """匯入本機已落地的 Claude Artifact。線上的讀不到，理由見 controller。"""
    ctl.import_artifact(arg)



def _budget_report(cfg, stats, char_limit: int, char_pct: int) -> list[str]:
    """把三個上限講成同一套話：各自用了多少、什麼單位、準不準、哪個先到。

    使用者讀到一個百分比卻說不出它是哪個界線、怎麼算的，就沒辦法診斷「為什麼
    這次壓得比上次早」。所以每一行都帶單位與精確性，最後明講哪個最接近。
    """
    from ..agent import budget as budget_mod

    def _positive(key) -> int:
        try:
            value = int(cfg.get(key) or 0)
        except (TypeError, ValueError):
            return 0
        return value if value > 0 else 0

    exact = bool(stats["token_exact"])
    tokens = int(stats["tokens"])
    measured: list = []

    history_tokens = _positive("qwen_history_tokens")
    if history_tokens:
        measured.append(budget_mod.Measurement(
            "每回合重帶歷史", tokens, history_tokens, budget_mod.TOKENS, exact=exact))
    else:
        measured.append(budget_mod.Measurement(
            "每回合重帶歷史", int(stats["chars"]), char_limit, budget_mod.CHARS))

    try:
        window = max(1000, int(cfg.get("context_window_tokens") or 120000))
        at = min(0.99, max(0.1, float(cfg.get("auto_compact_at") or 0.75)))
    except (TypeError, ValueError):
        window, at = 120000, 0.75
    if cfg.get("auto_compact", True):
        measured.append(budget_mod.Measurement(
            "自動壓縮觸發點", tokens, int(window * at), budget_mod.TOKENS, exact=exact))

    lines = [item.describe() for item in measured]
    near = budget_mod.nearest(measured)
    if near is not None:
        lines.append(f"最接近的界線：{near.name}"
                     f"（{near.percent}%，以{near.unit}計，"
                     f"{'精確' if near.exact else '估算'}）")
    if not history_tokens:
        lines.append(f"  歷史以字元計價（{char_pct}%）；要改以 token 計價，"
                     "設定 qwen_history_tokens")
    return lines


def _cmd_context(ctl, arg):
    cfg = ctl.project.config
    stats = compact_mod.context_stats(ctl.conv, config=cfg)
    limit = int(cfg.get("qwen_history_chars", 240000))
    pct = int(stats["chars"] * 100 / limit) if limit else 0
    images = int(stats.get("image_count") or 0)
    lines = [
        f"目前對話：{stats['messages']} 則訊息、{stats['chars']:,} 字元"
        f"（{'精確' if stats['token_exact'] else '估算'} "
        f"{stats['tokens']:,} tokens；範圍：已存對話＋角色模板"
        + ("，**純文字**" if images else "") + "）",
        f"  使用者 {stats['user_chars']:,} ‧ AI 回覆 {stats['assistant_chars']:,}"
        + (f" ‧ 摘要 {stats['summary_chars']:,}" if stats["summary_chars"] else ""),
    ]
    if images:
        # 圖片的視覺 prefill 不在 chat template 的計數範圍內。少算了就要講，
        # 不能讓上面那個數字被當成「這次請求要花多少」。
        lines.append(
            f"  另有 {images} 張圖片**未計入**上面的 token："
            "視覺成本只有在實際送出含圖請求時才量得到")
    lines.extend(_budget_report(cfg, stats, limit, pct))
    lines.extend([
        ("tokenizer：" + stats["token_source"]
         + (f"；fallback 原因：{stats['token_error']}"
            if stats["token_error"] else "")),
        "太長時用 /compact 壓縮（會先備份，救得回來）",
    ])
    ui = ctl.conv.ui or {}
    observed = ui.get("last_qwen_request_tokens")
    if observed:
        kind = ("含圖片" if ui.get("last_qwen_request_had_images")
                else "該次未附圖")
        lines.insert(2, f"上次 Qwen 實際送入：{int(observed):,} tokens"
                     f"（伺服器觀測、{kind}；可能含工具迴圈內容）")
    ctl.notify_many(lines)


# --------------------------------------------------------------- 輸出

def _clipboard_command() -> list[str] | None:
    if platform.system() == "Darwin" and shutil.which("pbcopy"):
        return ["pbcopy"]
    for cmd in (["wl-copy"], ["xclip", "-selection", "clipboard"], ["xsel", "-ib"]):
        if shutil.which(cmd[0]):
            return cmd
    return None


def copy_to_clipboard(text: str) -> str | None:
    """把文字送進系統剪貼簿。成功回 None，失敗回一句要顯示給使用者的話。

    /copy 與滑鼠框選都走這裡——兩條路的失敗訊息應該一模一樣。
    """
    if not text:
        return "沒有選到任何文字"
    cmd = _clipboard_command()
    if cmd is None:
        return "這台機器找不到剪貼簿指令（pbcopy / wl-copy / xclip）"
    try:
        subprocess.run(cmd, input=text.encode("utf-8"), check=True, timeout=10)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"複製失敗：{exc}"
    return None


def _cmd_copy(ctl, arg):
    """複製回覆到剪貼簿——比用滑鼠框選可靠，而且不會把行號/邊框一起框進去。"""
    index = None
    if arg.strip():
        try:
            index = int(arg.strip())
        except ValueError:
            ctl.notify("用法：/copy（最後一則）或 /copy 3（第 3 則）")
            return
    text = ctl.message_text(index)
    if text is None:
        ctl.notify("沒有可複製的內容")
        return
    problem = copy_to_clipboard(text)
    ctl.notify(problem or f"已複製 {len(text)} 字元到剪貼簿")


def _cmd_export(ctl, arg):
    path = ctl.export_markdown(arg.strip())
    if path:
        ctl.notify(f"已匯出：{path}")


def _cmd_search(ctl, arg):
    keyword = arg.strip()
    if not keyword:
        ctl.notify("用法：/search <關鍵字>")
        return
    low = keyword.lower()
    hits = []
    for i, msg in enumerate(ctl.conv.messages):
        text = msg.get("text") or ""
        if low in text.lower():
            pos = text.lower().index(low)
            snippet = text[max(0, pos - 25):pos + 55].replace("\n", " ")
            who = ("你" if msg["role"] == "user"
                   else "摘要" if msg["role"] == "summary"
                   else ctl.backend_label(msg.get("backend", "")))
            hits.append(f"  [{i}] {who}：…{snippet}…")
    if not hits:
        ctl.notify(f"這個對話裡找不到「{keyword}」")
        return
    ctl.notify_many([f"「{keyword}」共 {len(hits)} 處：", *hits[:12]]
                    + ([f"  …還有 {len(hits) - 12} 處"] if len(hits) > 12 else []))


def _cmd_title(ctl, arg):
    if not arg.strip():
        ctl.notify(f"目前標題：{ctl.conv.title or '（無）'}；用 /title 新標題 修改")
        return
    ctl.conv.title = arg.strip()[:60]
    ctl.conv.save()
    ctl.notify(f"標題已改為「{ctl.conv.title}」")


# --------------------------------------------------------------- 設定

def _cmd_perm(ctl, arg):
    ctl.cycle_permission()


def _cmd_sandbox(ctl, arg):
    ctl.cycle_sandbox()


def _cmd_effort(ctl, arg):
    """三個後端共用的「想多久」旋鈕。

    /perm、/sandbox 是「能做什麼」，這個是「想多深」——同一組指令風格，
    因為使用者調它們的頻率差不多（難題調高、閒聊調低）。
    """
    if not arg.strip():
        # 十幾行的清單放提示列只看得到最後一行，所以走 info 浮層
        ctl.show_info(ctl.effort_lines())
        return
    ctl.set_effort(arg)


def _cmd_qperm(ctl, arg):
    if arg.strip():
        ctl.set_qwen_permission(arg)
    else:
        ctl.cycle_qwen_permission()


def _cmd_scope(ctl, arg):
    """把專案外的目錄加進 Qwen 的唯讀範圍。

    存在的理由：在 A 專案裡開 ccb，卻想問 B 資料夾裡那份文件在說什麼——
    這很常見。以前只能開 full-access（把危險指令攔截也一起拆掉）或把檔案
    複製進專案。/scope 只放寬讀取，寫入仍然只能在專案內。
    """
    arg = arg.strip()
    if not arg:
        scopes = ctl.scope_list()
        if scopes:
            ctl.notify_many(["Qwen 目前的額外唯讀範圍：",
                             *[f"  {s}" for s in scopes],
                             "用 /scope <目錄> 新增、/scope clear 清除"])
        else:
            ctl.notify("目前沒有額外唯讀範圍。用 /scope <目錄> 把專案外的資料夾"
                       "加進來（可讀不可寫）")
        return
    if arg.lower() in ("clear", "reset", "清除"):
        ctl.clear_scope()
        return
    ctl.add_scope(arg)


def _cmd_settings(ctl, arg):
    """開設定浮層。TUI 沒有滑鼠可點的按鈕，這就是「設定」的入口。"""
    ctl.request_view("overlay", "settings")


def _cmd_prompt(ctl, arg):
    """切換「取向」——也就是套在所有後端上的自訂提示詞設定檔。"""
    if not arg.strip():
        ctl.notify_many(ctl.prompt_lines())
        return
    ctl.set_prompt_profile(arg)


def _cmd_bias(ctl, arg):
    if not arg.strip():
        from ..cli import _BIAS_HELP
        current = ctl.project.config.get("route_bias", "balanced")
        ctl.notify_many([f"自動路由取向：{current}",
                         *[f"  {k:<9}{v}" for k, v in _BIAS_HELP.items()],
                         "用 /bias <名稱> 切換"])
        return
    ctl.set_route_bias(arg)


def _cmd_route(ctl, arg):
    cfg = ctl.project.config
    routes = cfg.get("routes") or {}
    who = cfg.get("router_backend", "claude")
    lines = [f"分類器：{who}"
             + (f"（{cfg.get('router_model')}）" if who == "claude" else "")
             + f"　整體取向：{cfg.get('route_bias', 'balanced')}",
             "自動模式的路由表（.ai-shared/config.json 的 routes）："]
    reaches_qwen = False
    for category, route in routes.items():
        if not isinstance(route, dict):
            continue
        backend = route.get("backend", "claude")
        model = route.get("model") or "預設"
        reaches_qwen = reaches_qwen or backend == "qwen"
        lines.append(f"  {category:<11} → {ctl.backend_label(backend)} · {model}")
    if not reaches_qwen:
        lines.append("⚠ 目前沒有任何類別會路由到 Qwen——在自動模式下永遠不會用到本機模型。")
        lines.append("  想讓 Qwen 參與：在 config.json 的 routes 把某個類別的 backend 改成 qwen，")
        lines.append("  或直接用 /qwen 手動切換（選擇會記在這個對話裡）。")
    ctl.notify_many(lines)


def _cmd_tools(ctl, arg):
    ctl.notify_many(ctl.tool_layer_lines())


def _cmd_image(ctl, arg):
    """本機生圖。文字／海報類會自動換成 16 步不掛 LoRA（見 imagegen 模組說明）。"""
    ctl.generate_image(arg.strip())


def _cmd_inpaint(ctl, arg):
    """Qwen 遮罩局部改圖；`--` 明確分開兩個路徑與自然語言 prompt。"""
    usage = "用法：/inpaint <原圖路徑> <遮罩路徑> -- <要重繪的內容>"
    try:
        parts = shlex.split(arg)
    except ValueError as exc:
        ctl.notify(f"{usage}（{exc}）")
        return
    if "--" not in parts:
        ctl.notify(usage)
        return
    split = parts.index("--")
    if split != 2 or len(parts) <= split + 1:
        ctl.notify(usage)
        return
    ctl.inpaint_image(parts[0], parts[1], " ".join(parts[split + 1:]))


def _cmd_jobs(ctl, arg):
    if getattr(ctl, "jobs", None) is None:
        ctl.notify_many(ctl.job_lines())
    else:
        ctl.show_info(ctl.job_lines())


def _cmd_job(ctl, arg):
    ctl.show_info(ctl.job_lines(arg.strip()))


def _cmd_cancel(ctl, arg):
    ctl.cancel_job(arg.strip() or "latest")


def _cmd_unload(ctl, arg):
    """卸載本機模型釋放記憶體。要跑別的 MLX 工作（生圖等）時用。"""
    ctl.unload_qwen()


def _cmd_think(ctl, arg):
    """展開／收合思考內容。收合是預設——不然幾十行思考會把對話推出畫面。"""
    ctl.toggle_thinking()


def _cmd_mouse(ctl, arg):
    ctl.toggle_mouse()


def _cmd_cost(ctl, arg):
    s = ctl.session
    mins = max(1, int((time.time() - ctl.started_at) // 60))
    lines = [
        f"本次工作階段：{s['turns']} 回合 ‧ {mins} 分鐘",
        f"  輸入 {s['input']:,} tokens ‧ 輸出 {s['output']:,} tokens",
    ]
    if s.get("cost"):
        lines.append(f"  費用估算 ${s['cost']:.4f}")
    else:
        lines.append("  費用 $0（Max 方案與本機 Qwen 都不另計費）")
    if ctl.rate_limit:
        lines.append(f"  Claude 用量窗：{ctl.rate_limit}")
    ctl.notify_many(lines)


def _cmd_status(ctl, arg):
    ctl.notify_many(ctl.status_lines())


def _cmd_sync(ctl, arg):
    ctl.run_sync()


def _cmd_note(ctl, arg):
    if not arg.strip():
        ctl.notify("用法：/note 要寫進交接檔的文字")
        return
    ctl.write_note(arg.strip())


# --------------------------------------------------------------- 其他

def _cmd_help(ctl, arg):
    ctl.request_view("overlay", "help")


def _cmd_quit(ctl, arg):
    ctl.request_quit()


COMMANDS: tuple[Command, ...] = (
    # ---- 做事
    Command("/auto", "做事", "自動路由（依訊息內容選 AI）", 
            lambda c, a: _cmd_backend(c, a, mode="auto")),
    Command("/claude", "做事", "改用 Claude Code",
            lambda c, a: _cmd_backend(c, a, mode="claude")),
    Command("/codex", "做事", "改用 Codex",
            lambda c, a: _cmd_backend(c, a, mode="codex")),
    Command("/qwen", "做事", "改用本機 Qwen（離線、有工具）",
            lambda c, a: _cmd_backend(c, a, mode="qwen")),
    Command("/model", "做事", "設定模型（空白＝該後端預設）", _cmd_model, "[名稱]"),
    Command("/again", "做事", "換一個 AI 重答上一題", _cmd_again, "[後端]",
            ("/retry",)),
    Command("/rewind", "做事", "撤回上一輪，問題放回輸入框", _cmd_rewind, "",
            ("/undo",)),
    Command("/image", "做事", "本機生圖（Qwen-Image，約兩分鐘）", _cmd_image,
            "<描述>", ("/img",)),
    Command("/inpaint", "做事", "Qwen 遮罩局部改圖（白改黑留）", _cmd_inpaint,
            "<原圖> <遮罩> -- <描述>"),
    Command("/jobs", "做事", "查看目前對話的工作佇列與進度", _cmd_jobs),
    Command("/job", "做事", "查看指定工作的狀態", _cmd_job, "<job-id>"),
    Command("/cancel", "做事", "取消目前對話的指定或最近工作", _cmd_cancel,
            "[job-id|latest]"),
    Command("/stop", "做事", "停止進行中的回覆", _cmd_stop),
    Command("/new", "做事", "開一個新對話（沿用目前的 AI）", _cmd_new, "",
            ("/clear", "/reset")),
    Command("/resume", "做事", "切換到其他對話", _cmd_resume, "", ("/conv",)),
    Command("/continue", "做事", "續跑上次未完成的 Qwen 任務", _cmd_continue,
            "", ("/continue-task",)),
    # ---- 上下文
    Command("/compact", "上下文", "壓縮對話：舊訊息換成摘要（會先備份）",
            _cmd_compact, "[著重的重點]"),
    Command("/recap", "上下文", "摘要目前對話但不修改它", _cmd_recap,
            "[著重的重點]"),
    Command("/context", "上下文", "目前對話佔用多少上下文", _cmd_context),
    Command("/artifact", "上下文", "匯入本機已落地的 Claude Artifact",
            _cmd_artifact, "[序號|id|url|路徑]"),
    # ---- 輸出
    Command("/copy", "輸出", "複製回覆到剪貼簿", _cmd_copy, "[第幾則]"),
    Command("/export", "輸出", "匯出 Markdown（精簡／遮罩診斷／本機完整）",
            _cmd_export,
            "[concise|diagnostic-redacted|full-local] [路徑]"),
    Command("/search", "輸出", "在這個對話裡搜尋", _cmd_search, "<關鍵字>"),
    Command("/title", "輸出", "重新命名這個對話", _cmd_title, "[新標題]",
            ("/rename",)),
    # ---- 設定
    Command("/perm", "設定", "切換 Claude 權限模式", _cmd_perm),
    Command("/sandbox", "設定", "切換 Codex 沙箱模式", _cmd_sandbox),
    Command("/qperm", "設定", "切換 Qwen 工具權限", _cmd_qperm, "[模式]"),
    Command("/effort", "設定", "思考強度（claude／codex／qwen）", _cmd_effort,
            "[後端] [強度]"),
    Command("/scope", "設定", "把專案外的目錄加進 Qwen 唯讀範圍", _cmd_scope,
            "[目錄|clear]"),
    Command("/tools", "設定", "本機 Qwen 的工具層狀態", _cmd_tools),
    Command("/unload", "設定", "卸載本機模型釋放記憶體（下次用會自動重載）",
            _cmd_unload, "", ("/free",)),
    Command("/settings", "設定", "開設定面板（可就地調整所有選項）", _cmd_settings,
            "", ("/set", "/config")),
    Command("/route", "設定", "自動模式的路由表（為什麼沒選到 Qwen）", _cmd_route),
    Command("/prompt", "設定", "切換 AI 的取向（自訂提示詞設定檔）", _cmd_prompt,
            "[名稱|off]"),
    Command("/bias", "設定", "自動路由取向：balanced/local/quality/fast", _cmd_bias,
            "[取向]"),
    Command("/think", "設定", "展開／收合模型的思考內容", _cmd_think, "",
            ("/thinking",)),
    Command("/mouse", "設定", "切換滑鼠滾輪（關閉才能用滑鼠框選複製）", _cmd_mouse),
    # ---- 其他
    Command("/cost", "其他", "本次工作階段的用量", _cmd_cost, "", ("/usage",)),
    Command("/status", "其他", "環境與同步狀態", _cmd_status),
    Command("/sync", "其他", "把對話同步進 HANDOFF.md", _cmd_sync),
    Command("/note", "其他", "寫一則交接筆記", _cmd_note, "<文字>"),
    Command("/help", "其他", "顯示這份說明", _cmd_help, "", ("/?",)),
    Command("/quit", "其他", "離開", _cmd_quit, "", ("/exit", "/q")),
)

_BY_NAME: dict[str, Command] = {}
for _cmd in COMMANDS:
    _BY_NAME[_cmd.name] = _cmd
    for _alias in _cmd.aliases:
        _BY_NAME[_alias] = _cmd

ALL_NAMES: tuple[str, ...] = tuple(sorted(_BY_NAME))


def find(name: str) -> Command | None:
    return _BY_NAME.get(name.lower())


@dataclass(frozen=True)
class Suggestion:
    """補全候選。`name` 是**實際比對到的那個名稱**——可能是別名。

    這件事必須分清楚：打 /c 會命中 /new（它的別名是 /clear），如果畫面上顯示
    「/new」，使用者會看不懂為什麼打 /c 會冒出 /new。顯示比對到的別名才對得起來。
    """

    name: str
    command: Command

    @property
    def display(self) -> str:
        return f"{self.name} {self.command.arg_hint}".strip()

    @property
    def summary(self) -> str:
        if self.name != self.command.name:
            return f"{self.command.summary}（＝{self.command.name}）"
        return self.command.summary


def suggest(prefix: str, limit: int = 8) -> list[Suggestion]:
    """自動補全：回傳名稱或別名以 prefix 開頭的候選（一個指令只出現一次）。"""
    prefix = prefix.lower()
    seen: set[str] = set()
    out: list[Suggestion] = []
    for name in ALL_NAMES:
        if not name.startswith(prefix):
            continue
        cmd = _BY_NAME[name]
        if cmd.name in seen:
            continue
        seen.add(cmd.name)
        out.append(Suggestion(name, cmd))
        if len(out) >= limit:
            break
    return out


def did_you_mean(name: str) -> str:
    """打錯字時給一個最接近的建議，省得使用者去翻 /help。"""
    match = difflib.get_close_matches(name.lower(), ALL_NAMES, n=1, cutoff=0.6)
    return match[0] if match else ""


def help_lines() -> list[str]:
    """/help 的內容：快捷鍵 + 依分組列出所有指令。"""
    lines = [
        "快捷鍵：Ctrl+P 模型選單 · Ctrl+K skill 選單 · Ctrl+L 對話清單",
        "        Tab 補全指令 · Shift+Enter 換行 · Ctrl+O 開最新圖 · Ctrl+C 停止/離開",
        "        PgUp/PgDn 捲動對話",
        "",
    ]
    width = max(len(c.display) for c in COMMANDS) + 2
    for group in GROUPS:
        members = [c for c in COMMANDS if c.group == group]
        if not members:
            continue
        lines.append(f"── {group} ──")
        for cmd in members:
            alias = f"（同 {'、'.join(cmd.aliases)}）" if cmd.aliases else ""
            lines.append(f"  {cmd.display.ljust(width)}{cmd.summary}{alias}")
        lines.append("")
    lines.append("滑鼠框選不了？那是滾輪捕捉造成的，用 /mouse 關掉即可；")
    lines.append("或按住 Option（iTerm2）/ Fn（終端機）/ Shift 也能暫時繞過。")
    lines.append("想複製回覆，用 /copy 更省事。")
    return lines


def dispatch(ctl, line: str) -> None:
    """執行一行斜線指令。未知指令給錯字建議。"""
    parts = line.strip().split(maxsplit=1)
    name = parts[0].lower()
    arg = parts[1].strip() if len(parts) > 1 else ""
    cmd = find(name)
    if cmd is None:
        hint = did_you_mean(name)
        ctl.notify(f"未知指令：{name}"
                   + (f"　你是不是要打 {hint}？" if hint else "（/help 看全部）"))
        return
    cmd.handler(ctl, arg)
