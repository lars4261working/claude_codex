"""Host-provided workflow callbacks and per-turn task state."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING
import re
import secrets

from ..sandbox import ToolError
from .. import limits
from ._shared import (
    _arg,
    _require,
    _as_bool,
)

if TYPE_CHECKING:
    from ..tools import ToolContext


def _do_explore(ctx: ToolContext, args: dict) -> str:
    task = _arg(args, "task").strip()
    if not task:
        raise ToolError("explore 需要 task：要查清楚的那件事")
    if ctx.explore is None:
        raise ToolError("這個回合沒有探索子代理可用，請直接用 read_file / "
                        "search_text 自己查")
    return ctx.explore(task, _arg(args, "focus").strip())


_TODO_MARKS = {"x": "completed", "~": "in_progress", " ": "pending", "": "pending"}


_TODO_LINE = re.compile(r"^\s*(?:[-*]\s*)?\[(.?)\]\s*(.+?)\s*$")


_TODO_SHOW = {"completed": "[x]", "in_progress": "[~]", "pending": "[ ]"}


_TODO_EMPTY = re.compile(r"^\s*(?:[-*]\s*)?\[.?\]\s*$")


def parse_todos(text: str) -> list[dict]:
    """把一行一項的清單解析成 [{status, content}]。

    **刻意用純文字而不是 JSON 陣列**：R-T3 規定參數只能宣告 string/boolean
    （宣告 array 會讓 qwen3_coder parser 靜默丟掉整個 tool call），而且要 27B
    在 XML 參數裡寫出一串合法的巢狀 JSON，錯字機率遠高於寫三行 `[ ] 做什麼`。
    """
    todos: list[dict] = []
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        match = _TODO_LINE.match(line)
        if match:
            status = _TODO_MARKS.get(match.group(1).strip().lower(), "pending")
            content = match.group(2)
        else:
            # 只有標記沒有內容（例如「[ ]   」）——那不是一項，是空行
            if _TODO_EMPTY.match(line):
                continue
            status, content = "pending", line.lstrip("-* ").strip()
        if not content:
            continue
        todos.append({"status": status,
                      "content": limits.clip(content, limits.TODO_MAX_ITEM_CHARS)})
        if len(todos) >= limits.TODO_MAX_ITEMS:
            break
    return todos


def render_todos(todos: list[dict]) -> str:
    return "\n".join(f"{_TODO_SHOW[t['status']]} {t['content']}" for t in todos)


def _do_ask_user(ctx: ToolContext, args: dict) -> str:
    question = _arg(args, "question").strip()
    if not question:
        raise ToolError("ask_user 需要 question：你想問使用者什麼")
    if ctx.ask is None:
        raise ToolError("這個回合沒辦法問使用者。請用你現有的資訊做判斷，"
                        "並在回答裡說明你假設了什麼")
    return ctx.ask(question, _arg(args, "options"))


def _do_todo(ctx: ToolContext, args: dict) -> str:
    todos = parse_todos(_arg(args, "list"))
    if not todos:
        raise ToolError("todo 需要 list：一行一項，例如「[x] 讀原圖」")
    ctx.todos[:] = todos
    done = sum(1 for t in todos if t["status"] == "completed")
    return (f"清單已更新（{done}/{len(todos)} 完成）：\n{render_todos(todos)}\n"
            f"接著做「進行中」那一項。做完一項就再叫一次 todo 把它標成 [x]。")


def _do_run_writable_workers(ctx: ToolContext, args: dict) -> str:
    """Launch an isolated bundle without granting workers main-tree authority."""
    if ctx.worker_launcher is None:
        raise ToolError("run_writable_workers 只能由已啟用寫入 worker 的 parent 使用")
    task_1 = _require(args, "task_1")
    scope_1 = _require(args, "scope_1")
    task_2 = _arg(args, "task_2").strip()
    scope_2 = _arg(args, "scope_2").strip()
    if bool(task_2) != bool(scope_2):
        raise ToolError("task_2 與 scope_2 必須同時提供，或同時留空")
    if not _as_bool(args, "independent", False):
        raise ToolError(
            "必須明確設 independent=true，確認任務沒有共用介面、"
            "產生檔或執行順序；否則請由 parent 串行實作。")

    request = {
        "task_1": task_1,
        "scope_1": scope_1,
        "task_2": task_2,
        "scope_2": scope_2,
        "independent": True,
    }
    launched = ctx.worker_launcher(request)
    if not isinstance(launched, tuple) or len(launched) != 2:
        raise ToolError("worker launcher 回傳格式錯誤，沒有建立 bundle")
    bundle, summary = launched
    if bundle is None:
        raise ToolError("worker launcher 沒有回傳 bundle")
    bundle_id = secrets.token_urlsafe(18)
    while bundle_id in ctx.worker_bundles:  # pragma: no cover - defensive entropy guard
        bundle_id = secrets.token_urlsafe(18)
    count = 2 if task_2 else 1
    detail = str(summary or "worker 已完成，等待 parent 審查。")
    output = (f"worker bundle 已建立（{count} 個 worker）。\n"
              f"bundle_id={bundle_id}\n{detail}\n"
              "這些變更尚未進入 parent 工作樹；審查後另行呼叫 "
              "merge_worker_patches。")
    if len(output) > ctx.result_max_chars:
        raise ToolError(
            "worker bundle 超過 parent 工具輸出上限，已拒絕登記；"
            "不會把 canonical patch 截斷後交給 merge。")
    ctx.worker_bundles[bundle_id] = bundle
    return output


def _do_merge_worker_patches(ctx: ToolContext, args: dict) -> str:
    """Consume one ephemeral bundle and record mutation only after publication."""
    if ctx.worker_merger is None:
        raise ToolError("merge_worker_patches 只能由已啟用寫入 worker 的 parent 使用")
    bundle_id = _require(args, "bundle_id")
    # Pop before crossing the merger trust boundary.  A failed, stopped or
    # successful attempt is single-use and can never be replayed in this turn.
    marker = object()
    bundle = ctx.worker_bundles.pop(bundle_id, marker)
    if bundle is marker:
        raise ToolError("worker bundle 不存在、已使用，或不屬於這個 parent 回合")
    changed_paths: list[Path] = []
    for result in getattr(bundle, "results", ()):
        for raw in getattr(result, "changed_paths", ()):
            target = ctx.workspace.resolve(str(raw), for_write=True)
            if target not in changed_paths:
                changed_paths.append(target)
    if ctx.conflict_protection and not changed_paths:
        raise ToolError("worker bundle 沒有可驗證的 changed_paths，不會發布")
    if changed_paths:
        ctx.guard_mutation(changed_paths)
    summary = ctx.worker_merger(bundle)
    # The callback contract is strict: returning means the combined patch has
    # already passed preflight and was atomically published to the parent tree.
    # Any failure must raise, in which case execute() records ok=False and never
    # observes these mutation details.
    if changed_paths:
        ctx.refresh_mutation(changed_paths)
    ctx.set_event_details(path=str(ctx.workspace.root), changed=True)
    return (str(summary or "worker patches 已原子合併到 parent 工作樹。")
            + "\nworker 內部測試只是參考；現在必須由 parent 另行執行 "
              "run_tests 驗證合併後結果。")
