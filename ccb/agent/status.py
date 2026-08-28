"""Harness-owned, bounded status projection for Qwen model requests.

計數、證據、預算與工作區狀態都是從 journal 和環境推導出來的，模型講什麼都
搬不動它們。但有三個欄位不一樣：`current_subgoal`、`unresolved_questions`
與 `queued_followups` 裝的是模型自己寫的字（`loop.py` 從這一回合的 activities
和 blockers 取）。它們在這裡被截斷，分隔符在 `render()` 裡被中和——模型被
要求無條件相信這個區塊，那麼它自己寫得進去的欄位就絕對不能關掉這個區塊。
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import subprocess
from dataclasses import dataclass, field
from typing import Iterable, Sequence
from pathlib import Path

from .trajectory import (
    EvidenceRecord,
    EventKind,
    TrajectoryError,
    TrajectoryEvent,
    TurnOutcome,
    clip_preview,
    event_digest,
    stable_json,
)


STATUS_VERSION = 2
STATUS_START = "<agent_status version=\"2\">"
STATUS_END = "</agent_status>"
MAX_STATUS_CHARS = 8000
_STATUS_BLOCK = re.compile(
    re.escape(STATUS_START) + r".*?" + re.escape(STATUS_END), re.DOTALL)


def _bounded_strings(values, *, items=40, chars=300) -> tuple[str, ...]:
    if values is None:
        return ()
    if not isinstance(values, (list, tuple, set, frozenset)):
        raise TrajectoryError("status collection must be a sequence")
    return tuple(clip_preview(str(value), chars) for value in list(values)[:items])


def _bounded_mapping(value, *, items=40) -> dict:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise TrajectoryError("status mapping must be an object")
    out = {}
    for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))[:items]:
        name = clip_preview(str(key), 120)
        if item is None or isinstance(item, (bool, int, str)):
            out[name] = clip_preview(item, 500) if isinstance(item, str) else item
        elif isinstance(item, float) and math.isfinite(item):
            out[name] = item
        elif isinstance(item, (list, tuple, set, frozenset)):
            out[name] = list(_bounded_strings(item, items=20, chars=200))
        else:
            out[name] = f"[{type(item).__name__}]"
    return out


@dataclass(frozen=True)
class AgentStatus:
    """Lossy projection: counters are journal-derived, some text is model-authored.

    見模組 docstring：不要把這個類別當成「內容全部可信」，它保證的是
    邊界與界限，不是每個字的來源。
    """

    goal: str
    phase: str
    outcome: str
    trace_id: str | None = None
    turn_id: str | None = None
    scope: dict = field(default_factory=dict)
    current_subgoal: str = ""
    model_rounds: int = 0
    tool_calls: int = 0
    repeated_call_fingerprints: tuple[str, ...] = ()
    evidence: dict = field(default_factory=dict)
    pending_calls: tuple[str, ...] = ()
    pending_workers: tuple[str, ...] = ()
    budgets: dict = field(default_factory=dict)
    workspace: dict = field(default_factory=dict)
    missing_effects: tuple[str, ...] = ()
    unresolved_questions: tuple[str, ...] = ()
    queued_followups: tuple[str, ...] = ()
    trajectory_digest: str = ""
    status_version: int = STATUS_VERSION

    def __post_init__(self) -> None:
        if self.status_version != STATUS_VERSION:
            raise TrajectoryError("unsupported agent status version")
        object.__setattr__(self, "goal", clip_preview(str(self.goal), 1200))
        object.__setattr__(self, "current_subgoal",
                           clip_preview(str(self.current_subgoal), 500))
        try:
            outcome = TurnOutcome(self.outcome).value
        except (TypeError, ValueError) as exc:
            raise TrajectoryError("invalid semantic outcome") from exc
        object.__setattr__(self, "outcome", outcome)
        if not isinstance(self.phase, str) or not self.phase:
            raise TrajectoryError("status phase is required")
        for name in ("model_rounds", "tool_calls"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise TrajectoryError(f"{name} must be non-negative")
        object.__setattr__(self, "scope", _bounded_mapping(self.scope))
        object.__setattr__(self, "budgets", _bounded_mapping(self.budgets))
        object.__setattr__(self, "workspace", _bounded_mapping(self.workspace))
        object.__setattr__(self, "evidence", _bounded_mapping(self.evidence))
        for name in (
                "repeated_call_fingerprints", "pending_calls",
                "pending_workers", "missing_effects", "unresolved_questions",
                "queued_followups"):
            object.__setattr__(self, name,
                               _bounded_strings(getattr(self, name)))

    def to_dict(self) -> dict:
        return {
            "status_version": self.status_version,
            "goal": self.goal,
            "scope": self.scope,
            "current_subgoal": self.current_subgoal,
            "phase": self.phase,
            "outcome": self.outcome,
            "trace_id": self.trace_id,
            "turn_id": self.turn_id,
            "counters": {
                "model_rounds": self.model_rounds,
                "tool_calls": self.tool_calls,
                "repeated_call_fingerprints": list(
                    self.repeated_call_fingerprints),
            },
            "evidence": self.evidence,
            "pending": {
                "calls": list(self.pending_calls),
                "workers": list(self.pending_workers),
            },
            "budgets": self.budgets,
            "workspace": self.workspace,
            "missing_effects": list(self.missing_effects),
            "unresolved_questions": list(self.unresolved_questions),
            "queued_followups": list(self.queued_followups),
            "trajectory_digest": self.trajectory_digest,
        }

    def render(self) -> str:
        body = json.dumps(
            self.to_dict(), ensure_ascii=False, sort_keys=True, indent=2,
            allow_nan=False)
        # 容器邊界必須由 Harness 獨佔。`current_subgoal` 之類的欄位裝的是
        # 模型自己寫的字（loop.py 從 activities 取），而 JSON 不跳脫 '<'，
        # 所以模型只要寫出 </agent_status> 就能提前關掉狀態列，後面那段
        # 會被讀成 Harness 講的話——教材 ch2 說模型幾乎無條件相信狀態列，
        # 這就是「狀態列投毒」的入口。
        #
        # JSON 的結構字元不含 '<'，所以整段換成 \u003c 只會動到字串值裡的
        # 內容：解析回來完全等價，模型讀得懂，但那一份再也發不出結束標記。
        # 這裡敢做全域替換是因為狀態列裝的都是短字串（目標、路徑、指紋），
        # 不像工具輸出那樣需要原樣保留大量 '<'。
        body = body.replace("<", "\\u003c")
        rendered = f"{STATUS_START}\n{body}\n{STATUS_END}"
        if len(rendered) > MAX_STATUS_CHARS:
            raise TrajectoryError("agent status exceeds its hard prompt bound")
        # 跳脫是手段，這一條才是真正的不變式：寧可不送，也不送一個
        # 邊界不明的容器。呼叫端（loop.call_model）已經備好兩條路——
        # trajectory_enforce 開著就停回合，關著就只記一筆。
        if (rendered.count(STATUS_START) != 1
                or rendered.count(STATUS_END) != 1):
            raise TrajectoryError("agent status delimiters are not unique")
        return rendered


def project_status(events: Iterable[TrajectoryEvent], *, goal: str, phase: str,
                   outcome: str = TurnOutcome.RUNNING.value,
                   scope: dict | None = None, current_subgoal: str = "",
                   budgets: dict | None = None, workspace: dict | None = None,
                   missing_effects: Sequence[str] = (),
                   unresolved_questions: Sequence[str] = (),
                   queued_followups: Sequence[str] = (),
                   evidence_records: Iterable[EvidenceRecord] = ()) -> AgentStatus:
    ordered = list(events)
    calls: dict[str, dict] = {}
    results: set[str] = set()
    workers: dict[str, str] = {}
    settled_workers: set[str] = set()
    fingerprints: dict[str, int] = {}
    model_rounds = 0

    for event in ordered:
        if event.kind == EventKind.MODEL_MESSAGE.value:
            model_rounds += 1
            for raw_call in event.payload.get("tool_calls", []):
                if not isinstance(raw_call, dict):
                    continue
                call_id = str(raw_call.get("call_id") or raw_call.get("id") or "")
                if not call_id:
                    continue
                calls[call_id] = raw_call
                material = stable_json({
                    "tool": raw_call.get("tool") or raw_call.get("name"),
                    "arguments": raw_call.get("arguments") or {},
                })
                fingerprint = hashlib.sha256(material.encode("utf-8")).hexdigest()[:16]
                fingerprints[fingerprint] = fingerprints.get(fingerprint, 0) + 1
        elif event.kind == EventKind.TOOL_RESULT.value:
            call_id = str(event.payload.get("call_id") or "")
            if call_id:
                results.add(call_id)
        elif event.kind == EventKind.WORKER_STARTED.value:
            workers[event.span_id] = str(
                event.payload.get("worker_id") or event.span_id)
        elif event.kind == EventKind.WORKER_RESULT.value:
            settled_workers.add(str(
                event.payload.get("worker_span_id") or event.parent_span_id or ""))

    evidence = list(evidence_records)
    verified = sum(1 for record in evidence if record.verified)
    rejected = sum(1 for record in evidence
                   if not record.verified and record.metadata.get("rejected"))
    candidate = len(evidence) - rejected
    trace_id = ordered[0].trace_id if ordered else None
    turn_id = ordered[0].turn_id if ordered else None
    return AgentStatus(
        goal=goal,
        scope=scope or {},
        current_subgoal=current_subgoal,
        phase=phase,
        outcome=outcome,
        trace_id=trace_id,
        turn_id=turn_id,
        model_rounds=model_rounds,
        tool_calls=len(calls),
        repeated_call_fingerprints=tuple(
            fingerprint for fingerprint, count in sorted(fingerprints.items())
            if count > 1),
        evidence={"candidate": candidate, "verified": verified,
                  "rejected": rejected},
        pending_calls=tuple(sorted(set(calls) - results)),
        pending_workers=tuple(sorted(
            worker_id for span, worker_id in workers.items()
            if span not in settled_workers)),
        budgets=budgets or {},
        workspace=workspace or {},
        missing_effects=tuple(missing_effects),
        unresolved_questions=tuple(unresolved_questions),
        queued_followups=tuple(queued_followups),
        trajectory_digest=event_digest(ordered),
    )


def _status_text(content) -> str:
    """Flatten a message body to the text the model would actually read."""

    if isinstance(content, list):
        return "".join(part.get("text") or "" for part in content
                       if isinstance(part, dict))
    return str(content or "")


def _strip_status(text: str) -> str:
    """Remove any status block, including delimiters left without a pair."""

    cleaned = _STATUS_BLOCK.sub("", str(text))
    # 配對完整的區塊由上面那行拿掉。剩下的孤兒標記有兩種來源：升級前被
    # 提前閉合的注入留下的尾巴，以及壓縮把訊息切一半。這裡只剝掉「標記
    # 本身」而不刪內容——留下的字就只是普通文字，不會再被當成 Harness
    # 產生的狀態，也不會誤刪使用者自己寫的東西。
    cleaned = cleaned.replace(STATUS_START, "").replace(STATUS_END, "")
    return cleaned.rstrip()


def _replace_status(text: str, rendered: str) -> str:
    cleaned = _strip_status(text)
    return cleaned + ("\n\n" if cleaned else "") + rendered


def inject_status(messages: list[dict], status: AgentStatus) -> int:
    """Attach status to latest tool result, otherwise copied current request.

    Returns the modified message index.  Image content lists are cloned before
    modification so the caller's persistent history cannot acquire a fake turn.
    """

    target = next((index for index in range(len(messages) - 1, -1, -1)
                   if messages[index].get("role") == "tool"), None)
    if target is None:
        target = next((index for index in range(len(messages) - 1, -1, -1)
                       if messages[index].get("role") == "user"), None)
    if target is None:
        raise TrajectoryError("cannot inject status without user/tool message")
    message = dict(messages[target])
    rendered = status.render()
    content = message.get("content")
    if isinstance(content, list):
        parts = [dict(part) if isinstance(part, dict) else part for part in content]
        text_indexes = [index for index, part in enumerate(parts)
                        if isinstance(part, dict)
                        and part.get("type") in ("text", "input_text")]
        # 每一段文字都要先清乾淨，再只往最後一段接上新的狀態。只清最後一段
        # 的話，別段留下的孤兒標記會讓同一則訊息出現兩個邊界。
        for index in text_indexes:
            part = dict(parts[index])
            part["text"] = _strip_status(part.get("text") or "")
            parts[index] = part
        if text_indexes:
            last = text_indexes[-1]
            part = dict(parts[last])
            part["text"] = _replace_status(part["text"], rendered)
            parts[last] = part
        else:
            parts.append({"type": "text", "text": rendered})
        message["content"] = parts
    else:
        message["content"] = _replace_status(content or "", rendered)
    # 寫完再驗一次：render() 保證單一容器，這裡保證「注入之後這則訊息裡
    # 只有一個容器」。兩者分開檢查，是因為訊息本來就可能帶著上一輪或
    # 升級前留下的東西。
    probe = _status_text(message["content"])
    if probe.count(STATUS_START) != 1 or probe.count(STATUS_END) != 1:
        raise TrajectoryError("status injection did not leave a single block")
    messages[target] = message
    return target


def workspace_snapshot(root: Path, *, permission: str,
                       ownership_conflicts: Sequence[str] = ()) -> dict:
    """Collect a bounded, read-only workspace view once per turn."""

    root = Path(root)
    branch = "unavailable"
    dirty: bool | str = "unavailable"
    try:
        branch_run = subprocess.run(
            ["git", "-C", str(root), "branch", "--show-current"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True,
            timeout=1.0, check=False)
        status_run = subprocess.run(
            ["git", "-C", str(root), "status", "--porcelain"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True,
            timeout=1.0, check=False)
        if branch_run.returncode == 0:
            branch = branch_run.stdout.strip() or "detached"
        if status_run.returncode == 0:
            dirty = bool(status_run.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        pass
    return {
        "root": str(root),
        "permission": str(permission),
        "git_branch": branch,
        "git_dirty": dirty,
        "ownership_conflicts": list(ownership_conflicts)[:20],
    }
