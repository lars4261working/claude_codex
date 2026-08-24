"""Versioned, minimized checkpoints for resumable Qwen action turns.

Only trusted completion facts are persisted. Raw tool output, reasoning and generic
shell commands deliberately never enter the checkpoint.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Iterable

from .completion import (CompletionContract, ToolEvent, derive_phase,
                         is_test_command, missing_effects, missing_labels)

VERSION = 1
MAX_EVENTS = 200
MAX_TODOS = 12
MAX_TEXT = 4096


@dataclass(frozen=True)
class RestoredCheckpoint:
    question: str
    contract: CompletionContract
    events: tuple[ToolEvent, ...]
    todos: tuple[dict, ...]
    repair_attempts: int
    created_at: float


_RESUME = re.compile(
    r"^(?:繼續|繼續(?:上次|剛才|先前)?(?:未完成的?)?(?:那個|這個|的)?(?:任務|工作|修正)?|"
    r"接著(?:做|完成)(?:上次|剛才|未完成的?)?(?:任務|工作)?|"
    r"(?:continue|resume)(?:\s+(?:the\s+)?(?:last|previous|unfinished)\s+task)?)$",
    re.IGNORECASE,
)


def is_resume_request(text: str) -> bool:
    body = re.sub(r"[。！!？?，,；;\s]+", " ", str(text or "").strip()).strip()
    return bool(body and _RESUME.fullmatch(body))


def build_checkpoint(question: str, contract: CompletionContract,
                     events: Iterable[ToolEvent], todos: Iterable[dict], *,
                     repair_attempts: int = 0,
                     previous: dict | None = None) -> dict:
    now = time.time()
    created = _number((previous or {}).get("created_at"), now)
    event_list = list(events)
    # Search queries and final URLs can contain tokens or private terms. Source registry is
    # process-local; continuation deliberately re-runs Web research instead of persisting it.
    persistable = [event for event in event_list
                   if event.tool not in {"web_search", "read_webpage",
                                         "run_writable_workers"}]
    safe_events = [_event_to_dict(event) for event in persistable[-MAX_EVENTS:]]
    safe_todos = []
    for item in list(todos)[:MAX_TODOS]:
        if not isinstance(item, dict):
            continue
        content = str(item.get("content") or "").strip()[:500]
        status = str(item.get("status") or "pending")
        if content and status in {"pending", "in_progress", "completed"}:
            safe_todos.append({"status": status, "content": content})
    return {
        "version": VERSION,
        "question": str(question or "")[:20_000],
        "contract": {
            "require_mutation": bool(contract.require_mutation),
            "require_tests": bool(contract.require_tests),
            "require_image": bool(contract.require_image),
            "require_web_source": bool(contract.require_web_source),
            "require_download": bool(contract.require_download),
            "tests_opted_out": bool(contract.tests_opted_out),
        },
        "events": safe_events,
        "todos": safe_todos,
        "phase": derive_phase(contract, persistable).value,
        "missing_effects": list(missing_effects(contract, persistable)),
        "repair_attempts": max(0, min(100, int(repair_attempts or 0))),
        "created_at": created,
        "updated_at": now,
    }


def restore_checkpoint(raw) -> RestoredCheckpoint | None:
    if not isinstance(raw, dict) or raw.get("version") != VERSION:
        return None
    question = raw.get("question")
    spec = raw.get("contract")
    if not isinstance(question, str) or not question.strip() or not isinstance(spec, dict):
        return None
    contract = CompletionContract(
        require_mutation=bool(spec.get("require_mutation")),
        require_tests=bool(spec.get("require_tests")),
        require_image=bool(spec.get("require_image")),
        require_web_source=bool(spec.get("require_web_source")),
        require_download=bool(spec.get("require_download")),
        tests_opted_out=bool(spec.get("tests_opted_out")),
    )
    if not contract.is_action:
        return None
    raw_events = raw.get("events")
    if not isinstance(raw_events, list) or len(raw_events) > MAX_EVENTS:
        return None
    events = []
    for index, item in enumerate(raw_events, start=1):
        event = _event_from_dict(item, index)
        if event is None:
            return None
        events.append(event)
    raw_todos = raw.get("todos") or []
    if not isinstance(raw_todos, list) or len(raw_todos) > MAX_TODOS:
        return None
    todos = []
    for item in raw_todos:
        if not isinstance(item, dict):
            return None
        status = item.get("status")
        content = item.get("content")
        if status not in {"pending", "in_progress", "completed"} \
                or not isinstance(content, str) or not content.strip():
            return None
        todos.append({"status": status, "content": content[:500]})
    try:
        repairs = max(0, min(100, int(raw.get("repair_attempts") or 0)))
    except (TypeError, ValueError):
        return None
    return RestoredCheckpoint(
        question=question, contract=contract, events=tuple(events),
        todos=tuple(todos), repair_attempts=repairs,
        created_at=_number(raw.get("created_at"), time.time()))


def summary(restored: RestoredCheckpoint) -> str:
    missing = missing_labels(missing_effects(restored.contract, restored.events))
    changed = []
    for event in restored.events:
        if event.ok and event.changed and event.path and event.path not in changed:
            changed.append(event.path)
    lines = ["【可信任的未完成任務 checkpoint】",
             "原始任務：" + restored.question,
             "目前階段：" + derive_phase(restored.contract,
                                            restored.events).value,
             "尚缺：" + ("；".join(missing) if missing else "無"),
             f"已記錄工具事件：{len(restored.events)}；測試回修："
             f"{restored.repair_attempts}"]
    if changed:
        lines.append("曾修改：" + "、".join(changed[:12]))
    if restored.todos:
        lines.append("待辦：" + " / ".join(
            f"{item['status']}:{item['content']}" for item in restored.todos))
    lines.append("請先確認必要檔案現況，再只完成尚缺效果；不要重播舊 shell 指令。")
    return "\n".join(lines)


def public_summary(raw) -> str | None:
    restored = restore_checkpoint(raw)
    if restored is None:
        return None
    missing = missing_labels(missing_effects(restored.contract, restored.events))
    phase = derive_phase(restored.contract, restored.events).value
    return f"未完成 Qwen 任務：phase={phase}；" + ("；".join(missing) if missing else "待收尾")


def _event_to_dict(event: ToolEvent) -> dict:
    data = {"sequence": int(event.sequence), "tool": str(event.tool)[:100],
            "ok": bool(event.ok), "timed_out": bool(event.timed_out)}
    for key in ("path", "artifact", "test_framework", "content_type", "sha256"):
        value = getattr(event, key)
        if isinstance(value, str) and value:
            data[key] = value[:MAX_TEXT]
    for key in ("returncode", "tests_passed", "tests_failed", "tests_skipped",
                "byte_count"):
        value = getattr(event, key)
        if isinstance(value, int):
            data[key] = value
    if event.changed is not None:
        data["changed"] = bool(event.changed)
    # Keep only recognized test commands; generic run_bash content can contain secrets.
    if event.command and (event.tool == "run_tests" or is_test_command(event.command)):
        data["command"] = event.command[:MAX_TEXT]
    return data


def _event_from_dict(item, sequence: int) -> ToolEvent | None:
    if not isinstance(item, dict) or not isinstance(item.get("tool"), str) \
            or not isinstance(item.get("ok"), bool):
        return None
    command = item.get("command")
    if command is not None:
        if not isinstance(command, str):
            return None
        if item["tool"] != "run_tests" and not is_test_command(command):
            command = None
    values = {}
    for key in ("path", "artifact", "test_framework", "content_type", "sha256"):
        value = item.get(key)
        values[key] = value[:MAX_TEXT] if isinstance(value, str) else None
    for key in ("returncode", "tests_passed", "tests_failed", "tests_skipped",
                "byte_count"):
        value = item.get(key)
        values[key] = value if isinstance(value, int) else None
    return ToolEvent(
        sequence=sequence, tool=item["tool"][:100], ok=item["ok"],
        path=values["path"], command=command,
        returncode=values["returncode"], timed_out=bool(item.get("timed_out")),
        artifact=values["artifact"],
        changed=(bool(item["changed"]) if "changed" in item else None),
        test_framework=values["test_framework"],
        tests_passed=values["tests_passed"],
        tests_failed=values["tests_failed"],
        tests_skipped=values["tests_skipped"],
        content_type=values["content_type"],
        byte_count=values["byte_count"],
        sha256=values["sha256"],
    )


def _number(value, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)
