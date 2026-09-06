"""Shell execution, retaining core policy and per-turn confirmation."""

from __future__ import annotations

from typing import TYPE_CHECKING
import os

from ..sandbox import NEED_EXEC, PERMISSION_LEVELS, ToolError
from ...jobs.processes import ProcessRequest, run_process
from .. import limits
from ._shared import (
    _require,
    _as_int,
)

if TYPE_CHECKING:
    from ..tools import ToolContext


def _require_full_access_confirmation(ctx: ToolContext, command: str) -> None:
    """full-access 的第一次執行要問過人。

    R-T6 已經誠實寫明：指令攔截是軟邊界，黑名單擋得住手滑、擋不住蓄意繞過，
    所以 `full-access` 等於把 shell 交給模型。原本那是一個開關——切下去之後
    整段對話都是敞開的。這裡把它改成「一個回合問一次」：使用者看得到實際要跑
    的指令，而授權不會累積到下一個回合。

    問不到人時**擋下來**（fail closed）。沒有人在環的 full-access 就只是
    「模型可以在這台機器上跑任何東西」，那個組合不該預設成立。
    """

    if ctx.workspace.level < PERMISSION_LEVELS["full-access"]:
        return                      # workspace-write 有硬路徑邊界，維持原樣
    if not ctx.full_access_confirm or ctx.full_access_approved:
        return
    if ctx.ask is None:
        raise ToolError(
            "full-access 要先問過使用者才能執行指令，但這個回合問不到人。"
            "請改用 workspace-write，或在 TUI／Web 介面裡執行。")
    answer = ctx.ask(
        "要用 full-access（沒有路徑邊界）執行這個指令嗎？\n\n"
        + limits.clip(command, 800),
        "允許這個回合|不要")
    if "允許" not in str(answer):
        raise ToolError(
            "使用者沒有同意執行這個指令。請換一個做法，"
            "或說明為什麼非它不可、需要什麼授權。")
    ctx.full_access_approved = True


def _do_run_bash(ctx: ToolContext, args: dict) -> str:
    from ..process_sandbox import run_sandboxed, validate_arguments
    validate_arguments(ctx, args)
    ws = ctx.workspace
    ws.require(NEED_EXEC, "執行指令")
    command = _require(args, "command")
    ctx.set_event_details(command=command, returncode=None, timed_out=False)
    ws.check_command(command)
    _require_full_access_confirmation(ctx, command)
    timeout = _as_int(args, "timeout", ctx.bash_timeout, 1, limits.BASH_MAX_TIMEOUT)

    env = dict(os.environ)
    env["CCB_AGENT"] = "1"          # 讓被呼叫的腳本能認出自己是被代理跑的
    env.pop("CLAUDECODE", None)
    try:
        proc = run_sandboxed(ctx, ProcessRequest(
            ("/bin/bash", "-c", command), ws.root, env=env,
            timeout=timeout, producer="shell",
            output_bytes=limits.BASH_MAX_OUTPUT_CHARS * 4))
    except OSError as exc:
        raise ToolError(f"無法執行指令：{exc}") from exc
    if not proc.cleanup.released:
        ctx.set_event_details(returncode=None, timed_out=True)
        raise ToolError("指令清理尚未確認；工作仍持有資源，不能宣告已停止。")
    if proc.stopped or proc.timed_out:
        ctx.set_event_details(returncode=None, timed_out=True)
        label = ("指令已由使用者停止" if proc.stopped
                 else f"指令逾時（{timeout} 秒）已被中止")
        return (f"{label}：{command.strip()[:200]}\n"
                f"中止前的輸出：\n{limits.clip(proc.stdout + proc.stderr, 4000)}")
    ctx.set_event_details(returncode=proc.returncode, timed_out=False)
    parts = [f"$ {command.strip()}",
             f"（退出碼 {proc.returncode}，耗時 {proc.elapsed:.1f} 秒）"]
    stdout = (proc.stdout or "").rstrip()
    stderr = (proc.stderr or "").rstrip()
    if stdout:
        parts.append("stdout:\n" + limits.clip(stdout, limits.BASH_MAX_OUTPUT_CHARS))
    if stderr:
        parts.append("stderr:\n" + limits.clip(stderr, limits.BASH_MAX_OUTPUT_CHARS // 2))
    if not stdout and not stderr:
        parts.append("（沒有任何輸出）")
    return "\n".join(parts)
