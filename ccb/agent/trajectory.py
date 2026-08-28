"""Durable, privacy-aware execution trajectories for the local Qwen harness.

The conversation JSON is a compact user-facing projection.  This module owns the
append-only causal record used for recovery, verification and diagnostic export.
It deliberately has no dependency on the model client or tool registry so its
format can be tested and migrated independently.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import secrets
import tempfile
import threading
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Iterable


SCHEMA_VERSION = 1
MAX_ID_CHARS = 128
MAX_KIND_CHARS = 80
MAX_TASK_CHARS = 256
MAX_EVENT_BYTES = 64 * 1024
MAX_EVIDENCE_META_BYTES = 16 * 1024
DEFAULT_INLINE_CHARS = 2000

_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_SECRET_KEY = re.compile(
    r"(?:authorization|proxy[_-]?authorization|api[_-]?key|access[_-]?token|"
    r"refresh[_-]?token|password|passwd|secret|cookie|private[_-]?key)",
    re.IGNORECASE,
)
_SECRET_TEXT_PATTERNS = (
    re.compile(r"\bBearer\s+[A-Za-z0-9._~+/-]+=*", re.IGNORECASE),
    re.compile(r"\b(?:sk|pk)-[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\bgh[opsu]_[A-Za-z0-9]{20,}\b"),
    re.compile(
        r"(?i)\b(api[_-]?key|access[_-]?token|password|passwd|secret)"
        r"(\s*[:=]\s*)([^\s,;]+)"
    ),
)
_USER_PATH = re.compile(r"(?<![A-Za-z0-9_])/(Users|home)/[^/\s]+")


class TrajectoryError(ValueError):
    """Base error for invalid or unsafe trajectory material."""


class TraceIntegrityError(TrajectoryError):
    """The durable record does not match its declared structure or digest."""


class TrajectoryValidationError(TraceIntegrityError):
    """A model-facing trajectory violates a causal or evidence invariant."""


class EventKind(str, Enum):
    TURN_STARTED = "turn_started"
    USER_EVENT = "user_event"
    MODEL_STARTED = "model_started"
    MODEL_MESSAGE = "model_message"
    TOOL_STARTED = "tool_started"
    TOOL_RESULT = "tool_result"
    TOOL_RESULT_LATE = "tool_result_late"
    WORKER_STARTED = "worker_started"
    WORKER_RESULT = "worker_result"
    STATUS = "status"
    COMPACTION = "compaction"
    FOLLOWUP_QUEUED = "followup_queued"
    CANCEL_REQUESTED = "cancel_requested"
    VERIFICATION = "verification"
    OUTCOME = "outcome"
    TURN_FINISHED = "turn_finished"


class EventState(str, Enum):
    STARTED = "started"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    PENDING = "pending"
    CANCELLED = "cancelled"
    UNKNOWN_AFTER_RESTART = "unknown-after-restart"


class EventSource(str, Enum):
    USER = "user"
    HARNESS = "harness"
    MODEL = "model"
    TOOL = "tool"
    WORKER = "worker"
    VERIFIER = "verifier"
    LEGACY = "legacy"


class TurnOutcome(str, Enum):
    RUNNING = "running"
    COMPLETE = "complete"
    PARTIAL = "partial"
    STOPPED = "stopped"
    BLOCKED = "blocked"
    FAILED = "failed"


class InterruptionState(str, Enum):
    """Legitimate reasons for a Harness-authored non-evidence result."""

    PENDING = EventState.PENDING.value
    CANCELLED = EventState.CANCELLED.value
    FAILED = EventState.FAILED.value
    UNKNOWN_AFTER_RESTART = EventState.UNKNOWN_AFTER_RESTART.value


class ControlEventKind(str, Enum):
    STOP = "stop"
    TIMEOUT = "timeout"
    FOLLOWUP = "followup"
    LATE_RESULT = "late-result"
    DESCENDANT_SETTLED = "descendant-settled"


@dataclass(frozen=True)
class ControlEvent:
    """An external event consumed only where the loop declares a safe point."""

    sequence: int
    event_id: str
    kind: str
    payload: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        if isinstance(self.sequence, bool) or not isinstance(self.sequence, int) \
                or self.sequence < 1:
            raise TrajectoryError("control event sequence must be positive")
        _require_id(self.event_id, "control event_id")
        object.__setattr__(self, "kind",
                           _enum_value(ControlEventKind, self.kind,
                                       "control event kind"))
        if not isinstance(self.payload, dict):
            raise TrajectoryError("control event payload must be an object")
        if len(stable_json(self.payload).encode("utf-8")) > MAX_EVIDENCE_META_BYTES:
            raise TrajectoryError("control event payload exceeds the hard limit")


class SafePointQueue:
    """Thread-safe, ordered event queue with idempotent cancellation.

    Producers may enqueue while a model or tool is running.  Consumers drain the
    queue only at explicit loop safe points, so follow-ups and late settlements
    cannot be spliced into the middle of model/tool history.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._next_sequence = 1
        self._pending: list[ControlEvent] = []
        self._stop_event: ControlEvent | None = None
        self._settled_descendants: set[str] = set()
        self._descendant_events: dict[str, ControlEvent] = {}

    def enqueue(self, kind: ControlEventKind | str,
                payload: dict | None = None) -> ControlEvent:
        kind_value = (kind.value if isinstance(kind, ControlEventKind)
                      else _enum_value(ControlEventKind, kind,
                                       "control event kind"))
        with self._lock:
            if kind_value == ControlEventKind.STOP.value \
                    and self._stop_event is not None:
                return self._stop_event
            if kind_value == ControlEventKind.DESCENDANT_SETTLED.value:
                descendant_id = str((payload or {}).get("descendant_id") or "")
                if descendant_id and descendant_id in self._settled_descendants:
                    return self._descendant_events[descendant_id]
                if descendant_id:
                    self._settled_descendants.add(descendant_id)
            event = ControlEvent(
                sequence=self._next_sequence,
                event_id=new_id("control"),
                kind=kind_value,
                payload=dict(payload or {}),
            )
            self._next_sequence += 1
            self._pending.append(event)
            if kind_value == ControlEventKind.STOP.value:
                self._stop_event = event
            if kind_value == ControlEventKind.DESCENDANT_SETTLED.value \
                    and descendant_id:
                self._descendant_events[descendant_id] = event
            return event

    def request_stop(self, reason: str = "user") -> ControlEvent:
        return self.enqueue(ControlEventKind.STOP, {"reason": str(reason)[:200]})

    def queue_followup(self, text: str) -> ControlEvent:
        return self.enqueue(
            ControlEventKind.FOLLOWUP,
            {"text": clip_preview(str(text), DEFAULT_INLINE_CHARS)},
        )

    def drain(self, safe_point: str) -> list[ControlEvent]:
        """Consume a stable snapshot; urgent stop/timeout events are first."""

        if not isinstance(safe_point, str) or not safe_point.strip():
            raise TrajectoryError("safe_point must be a non-empty string")
        with self._lock:
            events, self._pending = self._pending, []
        urgent = {ControlEventKind.STOP.value, ControlEventKind.TIMEOUT.value}
        return sorted(events, key=lambda event: (
            0 if event.kind in urgent else 1, event.sequence))

    def pending(self) -> tuple[ControlEvent, ...]:
        with self._lock:
            return tuple(self._pending)

    @property
    def stop_requested(self) -> bool:
        with self._lock:
            return self._stop_event is not None


def new_id(prefix: str = "") -> str:
    """Return a filesystem/JSON-safe opaque identifier."""

    value = secrets.token_hex(16)
    return f"{prefix}-{value}" if prefix else value


def _require_id(value: Any, name: str, *, optional: bool = False) -> str | None:
    if value is None and optional:
        return None
    if not isinstance(value, str) or not _SAFE_ID.fullmatch(value):
        raise TrajectoryError(f"{name} must be a safe non-empty identifier")
    return value


def _enum_value(enum_type, value: Any, name: str) -> str:
    try:
        return enum_type(value).value
    except (TypeError, ValueError) as exc:
        raise TrajectoryError(f"invalid {name}: {value!r}") from exc


def _finite_timestamp(value: Any) -> float:
    if isinstance(value, bool):
        raise TrajectoryError("timestamp must be numeric")
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise TrajectoryError("timestamp must be numeric") from exc
    if not math.isfinite(parsed) or parsed < 0:
        raise TrajectoryError("timestamp must be finite and non-negative")
    return parsed


def stable_json(value: Any) -> str:
    """Canonical JSON used for journal lines, hashes and deterministic tests."""

    try:
        return json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError, OverflowError) as exc:
        raise TrajectoryError(f"value is not stable JSON: {exc}") from exc


@dataclass(frozen=True)
class BlobRef:
    sha256: str
    byte_count: int
    media_type: str = "application/octet-stream"

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[0-9a-f]{64}", self.sha256):
            raise TrajectoryError("blob sha256 must be 64 lowercase hex characters")
        if isinstance(self.byte_count, bool) or not isinstance(self.byte_count, int) \
                or self.byte_count < 0:
            raise TrajectoryError("blob byte_count must be a non-negative integer")
        if not isinstance(self.media_type, str) or not self.media_type \
                or len(self.media_type) > 200:
            raise TrajectoryError("blob media_type is invalid")

    def to_dict(self) -> dict:
        return {"sha256": self.sha256, "byte_count": self.byte_count,
                "media_type": self.media_type}

    @classmethod
    def from_dict(cls, raw: Any) -> "BlobRef":
        if not isinstance(raw, dict):
            raise TrajectoryError("payload_ref must be an object")
        return cls(sha256=raw.get("sha256"), byte_count=raw.get("byte_count"),
                   media_type=raw.get("media_type", "application/octet-stream"))


@dataclass(frozen=True)
class TrajectoryEvent:
    sequence: int
    timestamp: float
    trace_id: str
    turn_id: str
    span_id: str
    kind: str
    source: str
    state: str
    task_id: str
    parent_span_id: str | None = None
    payload: dict = field(default_factory=dict)
    payload_ref: BlobRef | None = None
    schema_version: int = SCHEMA_VERSION

    def __post_init__(self) -> None:
        if self.schema_version != SCHEMA_VERSION:
            raise TrajectoryError(
                f"unsupported trajectory schema version {self.schema_version}")
        if isinstance(self.sequence, bool) or not isinstance(self.sequence, int) \
                or self.sequence < 1:
            raise TrajectoryError("sequence must be a positive integer")
        object.__setattr__(self, "timestamp", _finite_timestamp(self.timestamp))
        _require_id(self.trace_id, "trace_id")
        _require_id(self.turn_id, "turn_id")
        _require_id(self.span_id, "span_id")
        _require_id(self.parent_span_id, "parent_span_id", optional=True)
        _require_id(self.task_id, "task_id")
        object.__setattr__(self, "kind", _enum_value(EventKind, self.kind, "kind"))
        object.__setattr__(self, "source",
                           _enum_value(EventSource, self.source, "source"))
        object.__setattr__(self, "state",
                           _enum_value(EventState, self.state, "state"))
        if not isinstance(self.payload, dict):
            raise TrajectoryError("payload must be an object")
        encoded = stable_json(self.to_dict())
        if len(encoded.encode("utf-8")) > MAX_EVENT_BYTES:
            raise TrajectoryError(
                f"event exceeds {MAX_EVENT_BYTES} bytes; store payload as a blob")

    def to_dict(self) -> dict:
        data = {
            "schema_version": self.schema_version,
            "sequence": self.sequence,
            "timestamp": self.timestamp,
            "trace_id": self.trace_id,
            "turn_id": self.turn_id,
            "span_id": self.span_id,
            "parent_span_id": self.parent_span_id,
            "kind": self.kind,
            "source": self.source,
            "task_id": self.task_id,
            "state": self.state,
            "payload": self.payload,
        }
        if self.payload_ref is not None:
            data["payload_ref"] = self.payload_ref.to_dict()
        return data

    def to_json(self) -> str:
        return stable_json(self.to_dict())

    @classmethod
    def from_dict(cls, raw: Any) -> "TrajectoryEvent":
        if not isinstance(raw, dict):
            raise TrajectoryError("trajectory event must be an object")
        ref = raw.get("payload_ref")
        return cls(
            schema_version=raw.get("schema_version"),
            sequence=raw.get("sequence"),
            timestamp=raw.get("timestamp"),
            trace_id=raw.get("trace_id"),
            turn_id=raw.get("turn_id"),
            span_id=raw.get("span_id"),
            parent_span_id=raw.get("parent_span_id"),
            kind=raw.get("kind"),
            source=raw.get("source"),
            task_id=raw.get("task_id"),
            state=raw.get("state"),
            payload=raw.get("payload", {}),
            payload_ref=BlobRef.from_dict(ref) if ref is not None else None,
        )

    @classmethod
    def from_json(cls, raw: str) -> "TrajectoryEvent":
        try:
            value = json.loads(raw)
        except (json.JSONDecodeError, TypeError) as exc:
            raise TrajectoryError(f"invalid trajectory JSON: {exc}") from exc
        return cls.from_dict(value)


@dataclass(frozen=True)
class EvidenceRecord:
    evidence_id: str
    event_sequence: int
    kind: str
    verified: bool
    tool: str
    path: str | None = None
    sha256: str | None = None
    line_start: int | None = None
    line_end: int | None = None
    metadata: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        _require_id(self.evidence_id, "evidence_id")
        if isinstance(self.event_sequence, bool) or not isinstance(
                self.event_sequence, int) or self.event_sequence < 1:
            raise TrajectoryError("event_sequence must be positive")
        if not isinstance(self.kind, str) or not self.kind \
                or len(self.kind) > MAX_KIND_CHARS:
            raise TrajectoryError("evidence kind is invalid")
        if not isinstance(self.verified, bool):
            raise TrajectoryError("evidence verified must be boolean")
        if not isinstance(self.tool, str) or not self.tool \
                or len(self.tool) > MAX_KIND_CHARS:
            raise TrajectoryError("evidence tool is invalid")
        if self.sha256 is not None and not re.fullmatch(r"[0-9a-f]{64}", self.sha256):
            raise TrajectoryError("evidence sha256 is invalid")
        if (self.line_start is None) != (self.line_end is None):
            raise TrajectoryError("evidence line range must provide both endpoints")
        if self.line_start is not None:
            if self.line_start < 1 or self.line_end < self.line_start:
                raise TrajectoryError("evidence line range is invalid")
        if not isinstance(self.metadata, dict):
            raise TrajectoryError("evidence metadata must be an object")
        if len(stable_json(self.metadata).encode("utf-8")) > MAX_EVIDENCE_META_BYTES:
            raise TrajectoryError("evidence metadata exceeds the hard limit")

    def to_dict(self) -> dict:
        return {
            "evidence_id": self.evidence_id,
            "event_sequence": self.event_sequence,
            "kind": self.kind,
            "verified": self.verified,
            "tool": self.tool,
            "path": self.path,
            "sha256": self.sha256,
            "line_start": self.line_start,
            "line_end": self.line_end,
            "metadata": self.metadata,
        }

    @classmethod
    def from_dict(cls, raw: Any) -> "EvidenceRecord":
        if not isinstance(raw, dict):
            raise TrajectoryError("evidence record must be an object")
        return cls(**{name: raw.get(name) for name in (
            "evidence_id", "event_sequence", "kind", "verified", "tool",
            "path", "sha256", "line_start", "line_end", "metadata")})


@dataclass(frozen=True)
class ValidationIssue:
    code: str
    message: str
    sequence: int | None = None
    call_id: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.code, str) or not self.code:
            raise TrajectoryError("validation issue code is required")
        if not isinstance(self.message, str) or not self.message:
            raise TrajectoryError("validation issue message is required")


@dataclass(frozen=True)
class PlaceholderResult:
    """Harness-authored model-facing settlement for a genuine interruption."""

    call_id: str
    tool: str
    state: str
    reason: str
    parent_span_id: str

    def __post_init__(self) -> None:
        if not isinstance(self.call_id, str) or not self.call_id \
                or len(self.call_id) > MAX_ID_CHARS:
            raise TrajectoryError("placeholder call_id is invalid")
        if not isinstance(self.tool, str) or not self.tool \
                or len(self.tool) > MAX_KIND_CHARS:
            raise TrajectoryError("placeholder tool is invalid")
        object.__setattr__(
            self, "state", _enum_value(InterruptionState, self.state,
                                        "placeholder state"))
        if not isinstance(self.reason, str) or not self.reason:
            raise TrajectoryError("placeholder reason is required")
        _require_id(self.parent_span_id, "placeholder parent_span_id")

    def payload(self) -> dict:
        return {
            "call_id": self.call_id,
            "tool": self.tool,
            "placeholder": True,
            "reason": clip_preview(self.reason, 500),
            "effect_satisfied": False,
            "evidence_ids": [],
        }

    def model_message(self) -> dict:
        return {
            "role": "tool",
            "name": self.tool,
            "tool_call_id": self.call_id,
            "content": stable_json({
                "ok": False,
                "state": self.state,
                "reason": clip_preview(self.reason, 500),
                "evidence": [],
            }),
        }

    def append_to(self, journal: "TrajectoryJournal", *, durable: bool = True) \
            -> TrajectoryEvent:
        return journal.append(
            EventKind.TOOL_RESULT,
            source=EventSource.HARNESS,
            state=self.state,
            parent_span_id=self.parent_span_id,
            payload=self.payload(),
            durable=durable,
        )


@dataclass(frozen=True)
class ValidationReport:
    valid: bool
    issues: tuple[ValidationIssue, ...] = ()
    placeholders: tuple[PlaceholderResult, ...] = ()
    event_count: int = 0
    digest: str = ""


class TrajectoryValidator:
    """Validate causal/model-facing history before model calls or settlement.

    ``product`` mode may propose an explicit placeholder only when the caller
    supplies a genuine interruption state.  ``strict`` mode (used by replay and
    evaluation) never repairs malformed data.
    """

    MODES = frozenset({"product", "strict"})
    _TERMINAL_OUTCOMES = frozenset(
        outcome.value for outcome in TurnOutcome if outcome != TurnOutcome.RUNNING)
    _PLACEHOLDER_STATES = frozenset(state.value for state in InterruptionState)
    _INTERRUPTION_ONLY_STATES = frozenset({
        EventState.PENDING.value,
        EventState.CANCELLED.value,
        EventState.UNKNOWN_AFTER_RESTART.value,
    })

    def __init__(self, mode: str = "product") -> None:
        if mode not in self.MODES:
            raise TrajectoryError("validator mode must be product or strict")
        self.mode = mode

    @staticmethod
    def _call_id(payload: dict) -> str:
        value = payload.get("call_id", payload.get("id", ""))
        return value if isinstance(value, str) else ""

    @staticmethod
    def _tool_name(payload: dict) -> str:
        value = payload.get("tool", payload.get("name", ""))
        return value if isinstance(value, str) else ""

    def validate(self, events: Iterable[TrajectoryEvent], *,
                 interruption_state: InterruptionState | EventState | str | None = None,
                 interruption_reason: str = "execution was interrupted",
                 raise_on_error: bool = True) -> ValidationReport:
        ordered = list(events)
        issues: list[ValidationIssue] = []
        placeholders: list[PlaceholderResult] = []
        spans: dict[str, TrajectoryEvent] = {}
        calls: dict[str, tuple[str, TrajectoryEvent]] = {}
        starts: dict[str, TrajectoryEvent] = {}
        results: dict[str, list[TrajectoryEvent]] = {}
        live_workers: set[str] = set()
        prior_sequence = 0

        def problem(code: str, message: str, event: TrajectoryEvent | None = None,
                    call_id: str | None = None) -> None:
            issues.append(ValidationIssue(
                code, message, event.sequence if event else None, call_id))

        for event in ordered:
            if event.sequence <= prior_sequence:
                problem("sequence", "event sequence is not strictly increasing", event)
            prior_sequence = event.sequence
            if event.span_id in spans:
                problem("duplicate-span", "span identifier is not unique", event)
            if event.parent_span_id is not None:
                parent = spans.get(event.parent_span_id)
                if parent is None:
                    problem("missing-parent", "parent span does not precede child", event)
                elif parent.task_id != event.task_id \
                        and parent.kind != EventKind.WORKER_STARTED.value:
                    problem("task-parent", "cross-task parent is not a worker boundary",
                            event)
            spans.setdefault(event.span_id, event)

            if event.kind == EventKind.MODEL_MESSAGE.value:
                raw_calls = event.payload.get("tool_calls", [])
                if not isinstance(raw_calls, list):
                    problem("tool-calls-shape", "model tool_calls must be a list", event)
                    raw_calls = []
                for raw_call in raw_calls:
                    if not isinstance(raw_call, dict):
                        problem("tool-call-shape", "model tool call must be an object",
                                event)
                        continue
                    call_id = self._call_id(raw_call)
                    tool = self._tool_name(raw_call)
                    if not call_id or len(call_id) > MAX_ID_CHARS or not tool:
                        problem("tool-call-identity",
                                "model tool call needs bounded call_id and tool", event)
                    elif call_id in calls:
                        problem("duplicate-call", "tool call identifier is not unique",
                                event, call_id)
                    else:
                        calls[call_id] = (tool, event)

            if event.kind == EventKind.TOOL_STARTED.value:
                call_id = self._call_id(event.payload)
                if call_id not in calls:
                    problem("orphan-tool-start", "tool start has no model call", event,
                            call_id or None)
                elif call_id in starts:
                    problem("duplicate-tool-start", "tool call started more than once",
                            event, call_id)
                else:
                    starts[call_id] = event
                    model_event = calls[call_id][1]
                    if event.parent_span_id != model_event.span_id:
                        problem("tool-start-parent",
                                "tool start is not a child of its model message",
                                event, call_id)

            if event.kind in (EventKind.TOOL_RESULT.value,
                              EventKind.TOOL_RESULT_LATE.value):
                call_id = self._call_id(event.payload)
                if call_id not in calls:
                    problem("orphan-tool-result", "tool result has no model call", event,
                            call_id or None)
                else:
                    results.setdefault(call_id, []).append(event)
                    valid_parents = {calls[call_id][1].span_id}
                    if call_id in starts:
                        valid_parents.add(starts[call_id].span_id)
                    if event.parent_span_id not in valid_parents:
                        problem("tool-result-parent",
                                "tool result is not linked to its call/start", event,
                                call_id)

                placeholder = bool(event.payload.get("placeholder", False))
                evidence_ids = event.payload.get("evidence_ids", [])
                if placeholder:
                    if event.state not in self._PLACEHOLDER_STATES:
                        problem("placeholder-state",
                                "placeholder has a non-interruption state", event,
                                call_id or None)
                    if evidence_ids or event.payload.get("verified") is True \
                            or event.payload.get("effect_satisfied") is True:
                        problem("placeholder-evidence",
                                "placeholder cannot satisfy effects or evidence", event,
                                call_id or None)
                elif event.state in self._INTERRUPTION_ONLY_STATES:
                    problem("implicit-placeholder",
                            "interruption result must be explicitly marked placeholder",
                            event, call_id or None)

            if event.kind == EventKind.WORKER_STARTED.value:
                live_workers.add(event.span_id)
            elif event.kind == EventKind.WORKER_RESULT.value:
                worker_span = str(event.payload.get("worker_span_id") or
                                  event.parent_span_id or "")
                live_workers.discard(worker_span)

            terminal = (event.kind == EventKind.TURN_FINISHED.value or
                        (event.kind == EventKind.OUTCOME.value and
                         event.payload.get("outcome") in self._TERMINAL_OUTCOMES))
            if terminal:
                unresolved_at_terminal = [
                    call_id for call_id in calls if not results.get(call_id)]
                if unresolved_at_terminal or live_workers:
                    problem("live-terminal-descendant",
                            "terminal event has unsettled tool/worker descendants",
                            event)

        for call_id, (tool, model_event) in calls.items():
            settlements = [event for event in results.get(call_id, [])
                           if event.kind == EventKind.TOOL_RESULT.value]
            late = [event for event in results.get(call_id, [])
                    if event.kind == EventKind.TOOL_RESULT_LATE.value]
            if len(settlements) > 1:
                problem("multiple-tool-results",
                        "tool call has more than one model-facing result",
                        settlements[-1], call_id)
            if late:
                placeholder_settlement = bool(
                    settlements and settlements[0].payload.get("placeholder"))
                if not placeholder_settlement:
                    problem("unexpected-late-result",
                            "late result requires an earlier placeholder",
                            late[0], call_id)
                if len(late) > 1:
                    problem("multiple-late-results",
                            "tool call has more than one late settlement",
                            late[-1], call_id)
            if not settlements:
                state: str | None = None
                if interruption_state is not None:
                    raw_state = (interruption_state.value
                                 if isinstance(interruption_state, Enum)
                                 else interruption_state)
                    try:
                        state = InterruptionState(raw_state).value
                    except (TypeError, ValueError):
                        problem("interruption-state",
                                "invalid interruption state supplied to validator",
                                model_event, call_id)
                if self.mode == "product" and state is not None:
                    parent = (starts[call_id].span_id if call_id in starts
                              else model_event.span_id)
                    placeholders.append(PlaceholderResult(
                        call_id=call_id, tool=tool, state=state,
                        reason=interruption_reason, parent_span_id=parent))
                else:
                    problem("missing-tool-result",
                            "tool call has no model-facing result", model_event,
                            call_id)

        report = ValidationReport(
            valid=not issues,
            issues=tuple(issues),
            placeholders=tuple(placeholders),
            event_count=len(ordered),
            digest=event_digest(ordered),
        )
        if issues and raise_on_error:
            detail = "; ".join(
                f"{issue.code}@{issue.sequence or '?'}: {issue.message}"
                for issue in issues[:8])
            raise TrajectoryValidationError(detail)
        return report


class BlobStore:
    """Content-addressed local payload storage with integrity verification."""

    def __init__(self, root: Path, *, max_bytes: int = 256 * 1024 * 1024):
        self.root = Path(root)
        if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) \
                or max_bytes < 1:
            raise TrajectoryError("blob max_bytes must be positive")
        self.max_bytes = max_bytes
        self._lock = threading.RLock()

    def _path(self, sha256: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{64}", sha256):
            raise TrajectoryError("invalid blob digest")
        return self.root / sha256[:2] / sha256[2:]

    def put(self, data: bytes | str, *, media_type: str = "text/plain; charset=utf-8") \
            -> BlobRef:
        raw = data.encode("utf-8") if isinstance(data, str) else data
        if not isinstance(raw, bytes):
            raise TrajectoryError("blob data must be bytes or text")
        if len(raw) > self.max_bytes:
            raise TrajectoryError(f"blob exceeds {self.max_bytes} byte limit")
        digest = hashlib.sha256(raw).hexdigest()
        ref = BlobRef(digest, len(raw), media_type)
        target = self._path(digest)
        with self._lock:
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            try:
                target.parent.chmod(0o700)
            except OSError:
                pass
            if target.exists():
                self._verify_path(target, ref)
                return ref
            fd, temporary = tempfile.mkstemp(prefix=".blob-", dir=target.parent)
            try:
                os.fchmod(fd, 0o600)
                view = memoryview(raw)
                while view:
                    written = os.write(fd, view)
                    if written <= 0:
                        raise OSError("short blob write")
                    view = view[written:]
                os.fsync(fd)
                os.close(fd)
                fd = -1
                os.replace(temporary, target)
                try:
                    target.chmod(0o600)
                except OSError:
                    pass
            finally:
                if fd >= 0:
                    os.close(fd)
                try:
                    Path(temporary).unlink(missing_ok=True)
                except OSError:
                    pass
            self._verify_path(target, ref)
        return ref

    def get(self, ref: BlobRef) -> bytes:
        target = self._path(ref.sha256)
        with self._lock:
            return self._verify_path(target, ref)

    @staticmethod
    def _verify_path(path: Path, ref: BlobRef) -> bytes:
        try:
            raw = path.read_bytes()
        except OSError as exc:
            raise TraceIntegrityError(f"blob unavailable: {ref.sha256}") from exc
        if len(raw) != ref.byte_count or hashlib.sha256(raw).hexdigest() != ref.sha256:
            raise TraceIntegrityError(f"blob digest/size mismatch: {ref.sha256}")
        return raw


class TrajectoryJournal:
    """Thread-safe single writer for one turn's append-only JSONL journal."""

    def __init__(self, path: Path, *, trace_id: str, turn_id: str,
                 task_id: str | None = None):
        self.path = Path(path)
        self.trace_id = _require_id(trace_id, "trace_id")
        self.turn_id = _require_id(turn_id, "turn_id")
        self.task_id = _require_id(task_id or turn_id, "task_id")
        self._lock = threading.RLock()
        existing = self.read_events(self.path, tolerate_truncated_final=True)
        if any(event.trace_id != trace_id or event.turn_id != turn_id
               for event in existing):
            raise TraceIntegrityError("journal identity does not match existing events")
        self._next_sequence = (existing[-1].sequence + 1) if existing else 1

    def append(self, kind: EventKind | str, *, source: EventSource | str,
               state: EventState | str, payload: dict | None = None,
               span_id: str | None = None, parent_span_id: str | None = None,
               payload_ref: BlobRef | None = None, timestamp: float | None = None,
               durable: bool = False) -> TrajectoryEvent:
        with self._lock:
            event = TrajectoryEvent(
                sequence=self._next_sequence,
                timestamp=time.time() if timestamp is None else timestamp,
                trace_id=self.trace_id,
                turn_id=self.turn_id,
                span_id=span_id or new_id("span"),
                parent_span_id=parent_span_id,
                kind=kind.value if isinstance(kind, EventKind) else kind,
                source=source.value if isinstance(source, EventSource) else source,
                task_id=self.task_id,
                state=state.value if isinstance(state, EventState) else state,
                payload=dict(payload or {}),
                payload_ref=payload_ref,
            )
            raw = (event.to_json() + "\n").encode("utf-8")
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            try:
                self.path.parent.chmod(0o700)
            except OSError:
                pass
            flags = os.O_APPEND | os.O_CREAT | os.O_WRONLY
            fd = os.open(self.path, flags, 0o600)
            try:
                try:
                    os.fchmod(fd, 0o600)
                except OSError:
                    pass
                view = memoryview(raw)
                while view:
                    written = os.write(fd, view)
                    if written <= 0:
                        raise OSError("short journal write")
                    view = view[written:]
                if durable:
                    os.fsync(fd)
            finally:
                os.close(fd)
            self._next_sequence += 1
            return event

    def events(self) -> list[TrajectoryEvent]:
        return self.read_events(self.path, tolerate_truncated_final=True)

    @staticmethod
    def read_events(path: Path, *, tolerate_truncated_final: bool = False) \
            -> list[TrajectoryEvent]:
        path = Path(path)
        try:
            raw = path.read_bytes()
        except FileNotFoundError:
            return []
        except OSError as exc:
            raise TraceIntegrityError(f"cannot read journal: {path}") from exc
        if not raw:
            return []
        lines = raw.splitlines(keepends=True)
        events: list[TrajectoryEvent] = []
        prior_sequence = 0
        for index, line in enumerate(lines):
            complete_line = line.endswith((b"\n", b"\r"))
            try:
                text = line.decode("utf-8").rstrip("\r\n")
                event = TrajectoryEvent.from_json(text)
            except (UnicodeDecodeError, TrajectoryError) as exc:
                is_final = index == len(lines) - 1
                if tolerate_truncated_final and is_final and not complete_line:
                    break
                raise TraceIntegrityError(
                    f"invalid journal record {index + 1}: {exc}") from exc
            if event.sequence <= prior_sequence:
                raise TraceIntegrityError("journal sequence is not strictly increasing")
            prior_sequence = event.sequence
            events.append(event)
        return events


class TraceStore:
    """Resolve safe per-conversation journals and blob stores."""

    def __init__(self, root: Path):
        self.root = Path(root)

    def conversation_dir(self, conversation_id: str) -> Path:
        _require_id(conversation_id, "conversation_id")
        return self.root / conversation_id

    def journal(self, conversation_id: str, *, trace_id: str | None = None,
                turn_id: str | None = None, task_id: str | None = None) \
            -> TrajectoryJournal:
        trace = trace_id or new_id("trace")
        turn = turn_id or new_id("turn")
        path = self.conversation_dir(conversation_id) / f"{turn}.jsonl"
        return TrajectoryJournal(path, trace_id=trace, turn_id=turn,
                                 task_id=task_id)

    def blobs(self, conversation_id: str, *, max_bytes: int) -> BlobStore:
        return BlobStore(self.conversation_dir(conversation_id) / "blobs",
                         max_bytes=max_bytes)


def clip_preview(text: str, limit: int = DEFAULT_INLINE_CHARS) -> str:
    """Bound a diagnostic string while making the omitted size explicit."""

    value = str(text)
    limit = max(64, int(limit))
    if len(value) <= limit:
        return value
    marker_budget = min(80, max(24, limit // 4))
    head = max(16, (limit - marker_budget) * 2 // 3)
    tail = max(8, limit - marker_budget - head)
    omitted = len(value) - head - tail
    marker = f"…[REDACTED/OMITTED {omitted} chars]…"
    # Keep the hard bound even when the decimal count grows unexpectedly large.
    result = value[:head] + marker + value[-tail:]
    return result[:limit]


def redact_text(text: str, *, inline_chars: int = DEFAULT_INLINE_CHARS) -> str:
    value = str(text)
    for pattern in _SECRET_TEXT_PATTERNS:
        if pattern.groups >= 3:
            value = pattern.sub(lambda m: m.group(1) + m.group(2) + "[REDACTED]",
                                value)
        else:
            value = pattern.sub("[REDACTED]", value)
    value = _USER_PATH.sub(lambda m: f"/{m.group(1)}/<redacted>", value)
    return clip_preview(value, inline_chars)


def redact_value(value: Any, *, inline_chars: int = DEFAULT_INLINE_CHARS,
                 _depth: int = 0) -> Any:
    """Produce deterministic, JSON-safe diagnostic material.

    Unknown objects are represented by type rather than invoking an arbitrary
    potentially-secret ``repr``.  Depth/item bounds stop hostile tool payloads
    from turning redaction itself into an availability problem.
    """

    if _depth > 8:
        return "[REDACTED/DEPTH-LIMIT]"
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else "[NON-FINITE]"
    if isinstance(value, str):
        return redact_text(value, inline_chars=inline_chars)
    if isinstance(value, bytes):
        return f"[BYTES {len(value)} sha256={hashlib.sha256(value).hexdigest()}]"
    if isinstance(value, dict):
        out = {}
        items = sorted(value.items(), key=lambda item: str(item[0]))
        for key, item in items[:200]:
            name = str(key)
            out[name] = ("[REDACTED]" if _SECRET_KEY.search(name) else
                         redact_value(item, inline_chars=inline_chars,
                                      _depth=_depth + 1))
        if len(items) > 200:
            out["[OMITTED_KEYS]"] = len(items) - 200
        return out
    if isinstance(value, (list, tuple)):
        result = [redact_value(item, inline_chars=inline_chars, _depth=_depth + 1)
                  for item in value[:200]]
        if len(value) > 200:
            result.append(f"[OMITTED_ITEMS {len(value) - 200}]")
        return result
    return f"[UNSUPPORTED {type(value).__name__}]"


def diagnostic_payload(payload: dict, *, inline_chars: int = DEFAULT_INLINE_CHARS) \
        -> dict:
    if not isinstance(payload, dict):
        raise TrajectoryError("diagnostic payload must be an object")
    redacted = redact_value(payload, inline_chars=inline_chars)
    if not isinstance(redacted, dict):  # defense in depth for future changes
        raise TrajectoryError("redactor did not return an object")
    return redacted


def event_digest(events: Iterable[TrajectoryEvent]) -> str:
    """Stable digest for prompt/export manifests without copying payload text."""

    digest = hashlib.sha256()
    for event in events:
        digest.update(event.to_json().encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()


def durable_progress_summary(events: Iterable[TrajectoryEvent], *,
                             max_items: int = 10,
                             max_chars: int = 4000) -> str:
    """Render honest bounded facts from settled events for stopped-turn history."""

    lines: list[str] = []
    pending: dict[str, str] = {}
    settled: set[str] = set()
    for event in events:
        if event.kind == EventKind.MODEL_MESSAGE.value:
            for raw in event.payload.get("tool_calls", []):
                if isinstance(raw, dict):
                    call_id = str(raw.get("call_id") or raw.get("id") or "")
                    tool = str(raw.get("tool") or raw.get("name") or "tool")
                    if call_id:
                        pending[call_id] = tool
        elif event.kind == EventKind.TOOL_RESULT.value:
            call_id = str(event.payload.get("call_id") or "")
            if call_id:
                settled.add(call_id)
            tool = str(event.payload.get("tool") or pending.get(call_id) or "tool")
            if event.payload.get("placeholder"):
                lines.append(f"- {tool}：{event.state}（未產生證據或效果）")
                continue
            preview = str(event.payload.get("output_preview") or "").strip()
            headline = next((line.strip() for line in preview.splitlines()
                             if line.strip()), "已結算，無文字預覽")
            label = "失敗" if event.state == EventState.FAILED.value else "完成"
            lines.append(f"- {tool} {label}：{clip_preview(headline, 500)}")
    for call_id in sorted(set(pending) - settled):
        lines.append(f"- {pending[call_id]}：尚未結算（call_id={call_id}）")
    if not lines:
        return ""
    selected = lines[-max(1, int(max_items)):]
    return clip_preview("\n".join(selected), max_chars)
