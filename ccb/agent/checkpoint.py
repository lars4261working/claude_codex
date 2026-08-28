"""Versioned, minimized checkpoints for resumable Qwen action turns.

Only trusted completion facts are persisted. Raw tool output, reasoning and generic
shell commands deliberately never enter the checkpoint.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Iterable, Any

from .completion import (CompletionContract, ToolEvent, derive_phase,
                         is_test_command, missing_effects, missing_labels)
from .trajectory import (EvidenceRecord, EventKind, EventState,
                         TrajectoryEvent, TurnOutcome)

VERSION = 2
LEGACY_VERSION = 1
MAX_EVENTS = 200
MAX_TODOS = 12
MAX_TEXT = 4096
MAX_PENDING = 40
MAX_EVIDENCE_IDS = 200


@dataclass(frozen=True)
class RestoredCheckpoint:
    question: str
    contract: CompletionContract
    events: tuple[ToolEvent, ...]
    todos: tuple[dict, ...]
    repair_attempts: int
    created_at: float
    outcome: str = TurnOutcome.RUNNING.value
    audit: dict | None = None
    coverage: tuple[str, ...] = ()
    evidence_ids: tuple[str, ...] = ()
    pending_calls: tuple[dict, ...] = ()
    cancelled_calls: tuple[dict, ...] = ()
    terminal_cause: str = ""
    missing_work: tuple[str, ...] = ()
    trace_id: str | None = None
    turn_id: str | None = None
    capability_denials: tuple[dict, ...] = ()
    restored_from_version: int = VERSION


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
                     previous: dict | None = None,
                     trajectory_events: Iterable[TrajectoryEvent] = (),
                     evidence_records: Iterable[EvidenceRecord] = (),
                     audit: dict | None = None,
                     coverage: Iterable[str] = (),
                     outcome: str = TurnOutcome.RUNNING.value,
                     terminal_cause: str = "",
                     missing_work: Iterable[str] = (),
                     capability_denials: Iterable[dict] = ()) -> dict:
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
    trajectory = list(trajectory_events)
    pending_calls, cancelled_calls = _call_projection(trajectory)
    evidence_ids = [record.evidence_id for record in evidence_records
                    if record.verified][-MAX_EVIDENCE_IDS:]
    trace_id = trajectory[0].trace_id if trajectory else None
    turn_id = trajectory[0].turn_id if trajectory else None
    try:
        semantic_outcome = TurnOutcome(outcome).value
    except (TypeError, ValueError):
        semantic_outcome = TurnOutcome.RUNNING.value
    safe_audit = _safe_audit(audit)
    safe_denials = []
    for item in list(capability_denials)[:20]:
        if not isinstance(item, dict):
            continue
        safe_denials.append({
            "reason": str(item.get("reason") or "")[:500],
            "denied": [str(value)[:200]
                       for value in (item.get("denied") or [])[:20]],
        })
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
        "outcome": semantic_outcome,
        "audit": safe_audit,
        "coverage": [str(value)[:MAX_TEXT]
                     for value in list(coverage)[:MAX_EVENTS]],
        "evidence_ids": evidence_ids,
        "pending_calls": pending_calls,
        "cancelled_calls": cancelled_calls,
        "terminal_cause": str(terminal_cause or "")[:1000],
        "missing_work": [str(value)[:500]
                         for value in list(missing_work)[:MAX_PENDING]],
        "trace": {"trace_id": trace_id, "turn_id": turn_id},
        "capability_denials": safe_denials,
        "created_at": created,
        "updated_at": now,
    }


def _call_projection(events: list[TrajectoryEvent]) -> tuple[list[dict], list[dict]]:
    calls: dict[str, dict] = {}
    settled: set[str] = set()
    cancelled: list[dict] = []
    for event in events:
        if event.kind == EventKind.MODEL_MESSAGE.value:
            for item in event.payload.get("tool_calls", []):
                if not isinstance(item, dict):
                    continue
                call_id = str(item.get("call_id") or item.get("id") or "")[:128]
                tool = str(item.get("tool") or item.get("name") or "")[:100]
                if call_id:
                    calls[call_id] = {"call_id": call_id, "tool": tool,
                                      "state": EventState.PENDING.value}
        elif event.kind == EventKind.TOOL_RESULT.value:
            call_id = str(event.payload.get("call_id") or "")[:128]
            if not call_id:
                continue
            settled.add(call_id)
            if event.payload.get("placeholder") and event.state in {
                    EventState.CANCELLED.value,
                    EventState.UNKNOWN_AFTER_RESTART.value}:
                cancelled.append({
                    "call_id": call_id,
                    "tool": str(event.payload.get("tool") or "")[:100],
                    "state": event.state,
                })
    pending = [calls[call_id] for call_id in sorted(set(calls) - settled)]
    return pending[:MAX_PENDING], cancelled[-MAX_PENDING:]


def _safe_audit(raw: dict | None) -> dict | None:
    if not isinstance(raw, dict):
        return None
    scopes = raw.get("declared_scope") or []
    if not isinstance(scopes, (list, tuple)) or not scopes:
        return None
    budgets = raw.get("budgets") if isinstance(raw.get("budgets"), dict) else {}
    return {
        "target_id": str(raw.get("target_id") or "")[:MAX_TEXT],
        "target_kind": str(raw.get("target_kind") or "")[:100],
        "declared_scope": [str(value)[:MAX_TEXT]
                           for value in list(scopes)[:MAX_EVENTS]],
        "exclusions": [str(value)[:MAX_TEXT]
                       for value in list(raw.get("exclusions") or [])[:MAX_EVENTS]],
        "budgets": {
            key: max(0, min(1_000_000, int(budgets.get(key) or 0)))
            for key in ("max_files", "max_seconds", "max_findings")
        },
    }


def restore_checkpoint(raw) -> RestoredCheckpoint | None:
    if not isinstance(raw, dict) or raw.get("version") not in {
            LEGACY_VERSION, VERSION}:
        return None
    source_version = int(raw["version"])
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
    audit = _safe_audit(raw.get("audit")) if source_version >= 2 else None
    if not contract.is_action and audit is None:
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
    if source_version >= 2:
        try:
            outcome = TurnOutcome(raw.get("outcome") or "running").value
        except (TypeError, ValueError):
            return None
        coverage = _string_tuple(raw.get("coverage"), MAX_EVENTS)
        evidence_ids = _string_tuple(raw.get("evidence_ids"), MAX_EVIDENCE_IDS)
        pending = _call_list(raw.get("pending_calls"), unknown_on_restore=True)
        cancelled = _call_list(raw.get("cancelled_calls"), unknown_on_restore=False)
        missing_work_values = _string_tuple(raw.get("missing_work"), MAX_PENDING)
        if None in (coverage, evidence_ids, pending, cancelled, missing_work_values):
            return None
        trace = raw.get("trace") if isinstance(raw.get("trace"), dict) else {}
        denials = _denial_list(raw.get("capability_denials"))
        if denials is None:
            return None
    else:
        outcome = TurnOutcome.RUNNING.value
        coverage = evidence_ids = pending = cancelled = missing_work_values = ()
        trace, denials = {}, ()
    return RestoredCheckpoint(
        question=question, contract=contract, events=tuple(events),
        todos=tuple(todos), repair_attempts=repairs,
        created_at=_number(raw.get("created_at"), time.time()),
        outcome=outcome, audit=audit, coverage=coverage,
        evidence_ids=evidence_ids, pending_calls=pending,
        cancelled_calls=cancelled,
        terminal_cause=str(raw.get("terminal_cause") or "")[:1000],
        missing_work=missing_work_values,
        trace_id=(str(trace.get("trace_id"))[:128]
                  if trace.get("trace_id") else None),
        turn_id=(str(trace.get("turn_id"))[:128]
                 if trace.get("turn_id") else None),
        capability_denials=denials,
        restored_from_version=source_version)


def _string_tuple(raw: Any, limit: int) -> tuple[str, ...] | None:
    if raw is None:
        return ()
    if not isinstance(raw, list) or len(raw) > limit:
        return None
    values = []
    for item in raw:
        if not isinstance(item, str):
            return None
        values.append(item[:MAX_TEXT])
    return tuple(values)


def _call_list(raw: Any, *, unknown_on_restore: bool) -> tuple[dict, ...] | None:
    if raw is None:
        return ()
    if not isinstance(raw, list) or len(raw) > MAX_PENDING:
        return None
    values = []
    for item in raw:
        if not isinstance(item, dict):
            return None
        call_id, tool = item.get("call_id"), item.get("tool")
        if not isinstance(call_id, str) or not call_id:
            return None
        state = (EventState.UNKNOWN_AFTER_RESTART.value if unknown_on_restore
                 else str(item.get("state") or EventState.CANCELLED.value))
        if state not in {EventState.CANCELLED.value,
                         EventState.UNKNOWN_AFTER_RESTART.value}:
            return None
        values.append({"call_id": call_id[:128],
                       "tool": str(tool or "")[:100], "state": state})
    return tuple(values)


def _denial_list(raw: Any) -> tuple[dict, ...] | None:
    if raw is None:
        return ()
    if not isinstance(raw, list) or len(raw) > 20:
        return None
    values = []
    for item in raw:
        if not isinstance(item, dict):
            return None
        denied = item.get("denied") or []
        if not isinstance(denied, list):
            return None
        values.append({"reason": str(item.get("reason") or "")[:500],
                       "denied": [str(value)[:200] for value in denied[:20]]})
    return tuple(values)


def summary(restored: RestoredCheckpoint) -> str:
    missing = missing_labels(missing_effects(restored.contract, restored.events))
    changed = []
    for event in restored.events:
        if event.ok and event.changed and event.path and event.path not in changed:
            changed.append(event.path)
    lines = ["【可信任的未完成任務 checkpoint】",
             "原始任務：" + restored.question,
             "語意結果：" + restored.outcome,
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
    if restored.audit:
        lines.append(
            f"唯讀稽核範圍：{len(restored.audit['declared_scope'])}；"
            f"已覆蓋：{len(restored.coverage)}")
    if restored.evidence_ids:
        lines.append(f"已驗證 evidence IDs：{len(restored.evidence_ids)}")
    if restored.pending_calls:
        lines.append(
            "重啟後狀態不明、必須重新觀察或重做：" + "、".join(
                f"{item['tool']}({item['call_id']})"
                for item in restored.pending_calls[:12]))
    if restored.cancelled_calls:
        lines.append(f"已取消 calls：{len(restored.cancelled_calls)}")
    if restored.missing_work:
        lines.append("尚缺工作：" + "；".join(restored.missing_work[:12]))
    if restored.capability_denials:
        lines.append("能力阻擋：" + "；".join(
            item["reason"] for item in restored.capability_denials[:6]))
    lines.append("請先確認必要檔案現況，再只完成尚缺效果；不要重播舊 shell 指令。")
    return "\n".join(lines)


def public_summary(raw) -> str | None:
    restored = restore_checkpoint(raw)
    if restored is None:
        return None
    missing = missing_labels(missing_effects(restored.contract, restored.events))
    phase = derive_phase(restored.contract, restored.events).value
    scope = (f"；audit_scope={len(restored.audit['declared_scope'])}"
             if restored.audit else "")
    pending = (f"；unknown_calls={len(restored.pending_calls)}"
               if restored.pending_calls else "")
    blocked = (f"；capability_denials={len(restored.capability_denials)}"
               if restored.capability_denials else "")
    return (f"未完成 Qwen 任務：outcome={restored.outcome}；phase={phase}"
            f"{scope}{pending}{blocked}；"
            + ("；".join(missing) if missing else "待收尾"))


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
