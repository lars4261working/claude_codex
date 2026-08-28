"""Atomic Markdown conversation/audit export with explicit privacy modes."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shlex
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from .. import __version__
from ..agent.trajectory import (
    BlobStore,
    SCHEMA_VERSION,
    TrajectoryError,
    TrajectoryJournal,
    diagnostic_payload,
    redact_text,
)


MODES = frozenset({"concise", "diagnostic-redacted", "full-local"})
_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_OUTCOME_LABEL = {
    "complete": "complete / 完成",
    "partial": "partial / 部分完成",
    "stopped": "stopped / 已停止",
    "blocked": "blocked / 受阻",
    "failed": "failed / 失敗",
    "running": "running / 執行中",
}


@dataclass(frozen=True)
class ExportRequest:
    mode: str
    target: str = ""


@dataclass(frozen=True)
class ExportResult:
    path: Path
    mode: str
    warnings: tuple[str, ...] = ()


def parse_request(argument: str, *, default_mode: str = "concise") -> ExportRequest:
    default = default_mode if default_mode in MODES else "concise"
    raw = str(argument or "").strip()
    if not raw:
        return ExportRequest(default)
    if raw.startswith("--mode="):
        head, _, tail = raw.partition(" ")
        mode = head.removeprefix("--mode=").strip()
        if mode not in MODES:
            raise ValueError(f"不支援的匯出模式：{mode}")
        return ExportRequest(mode, _unquote_target(tail))
    try:
        pieces = shlex.split(raw)
    except ValueError as exc:
        raise ValueError(f"匯出參數格式錯誤：{exc}") from exc
    if pieces and pieces[0] in MODES:
        return ExportRequest(pieces[0], " ".join(pieces[1:]))
    # Legacy `/export [path]`: preserve the complete raw argument as the path.
    return ExportRequest(default, _unquote_target(raw))


def _unquote_target(raw: str) -> str:
    text = str(raw or "").strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in {'"', "'"}:
        return text[1:-1]
    return text


def export_conversation(conv, *, trace_root: Path, default_dir: Path,
                        request: ExportRequest) -> ExportResult:
    if request.mode not in MODES:
        raise ValueError(f"invalid export mode {request.mode}")
    path = _resolve_target(conv.id, request.target, default_dir)
    markdown, warnings = render_markdown(
        conv, trace_root=trace_root, mode=request.mode)
    _atomic_private_write(path, markdown)
    return ExportResult(path=path, mode=request.mode,
                        warnings=tuple(warnings))


def _resolve_target(conversation_id: str, raw: str, default_dir: Path) -> Path:
    if raw:
        target = Path(raw).expanduser()
        if target.is_dir():
            target = target / f"{conversation_id}.md"
        return target
    return Path(default_dir) / f"{conversation_id}.md"


def _atomic_private_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.",
                                     suffix=".tmp", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", closefd=False) as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.close(fd)
        fd = -1
        os.replace(temporary, path)
        try:
            path.chmod(0o600)
        except OSError:
            pass
    finally:
        if fd >= 0:
            os.close(fd)
        Path(temporary).unlink(missing_ok=True)


def render_markdown(conv, *, trace_root: Path, mode: str) \
        -> tuple[str, list[str]]:
    redact = mode == "diagnostic-redacted"
    full = mode == "full-local"
    warnings: list[str] = []
    if full:
        warnings.append(
            "full-local 包含未遮罩對話、工具活動與可用 raw blobs；"
            "只適合保存在受信任的本機。")
    export_title = _render_text(conv.title or "（新對話）", redact)
    lines = [
        f"# {export_title}", "",
        f"- Conversation: `{conv.id}`",
        f"- Exported: {time.strftime('%Y-%m-%d %H:%M:%S %z', time.localtime())}",
        f"- Mode: `{mode}`",
        f"- CCB: `{__version__}`",
        f"- Trajectory schema: `{SCHEMA_VERSION}`", "",
    ]
    if full:
        lines += [
            "> ⚠ Full-local export. This file may contain private paths, prompts,",
            "> credentials present in model/tool output, and raw local payloads.", "",
        ]

    omissions: set[str] = set()
    for index, message in enumerate(conv.messages, start=1):
        role = message.get("role")
        if role == "user":
            lines += ["## 你", "", _render_text(message.get("text"), redact), ""]
            continue
        if role == "summary":
            lines += [f"## ✅ 先前 {message.get('covers', '?')} 則對話的摘要",
                      "", _render_text(message.get("text"), redact), ""]
            omissions.add("更早對話已由應用內的 compaction 摘要取代。")
            continue
        if role != "assistant":
            omissions.add(f"未識別的 legacy role 在第 {index} 則被略過。")
            continue
        backend = str(message.get("backend") or "AI")
        model = f"·{message.get('model')}" if message.get("model") else ""
        lines += [f"## {backend.capitalize()}{model}", ""]
        _append_outcome(lines, message, redact=redact)
        text = _render_text(message.get("text"), redact)
        if text:
            lines += [text, ""]
        for image in message.get("images") or ():
            value = _render_text(image, redact)
            lines += [f"![{value}]({value})", ""]

        activities = message.get("activities") \
            if isinstance(message.get("activities"), list) else []
        thinking = [item for item in activities
                    if str(item).startswith("💭")]
        if mode == "concise":
            if activities:
                omissions.add("模式 concise 省略工具活動與 backend-emitted thinking。")
        else:
            lines += ["### Backend-emitted timeline", ""]
            if not activities:
                lines += [
                    "> Backend emitted no thinking/activity segments. Hidden internal",
                    "> reasoning is unavailable and was not reconstructed.", "",
                ]
            else:
                for activity in activities:
                    rendered = _render_text(activity, redact)
                    lines += [_quote(rendered), ""]
                if not thinking:
                    lines += [
                        "> No backend-emitted thinking was present; internal reasoning",
                        "> is unavailable and was not inferred from the answer.", "",
                    ]
            _append_evidence(lines, message, redact=redact)
            _append_prompt_reference(lines, message)
            trace_omissions = _append_trace(
                lines, conv.id, message, Path(trace_root),
                redact=redact, include_raw=full)
            omissions.update(trace_omissions)

    if mode == "concise":
        omissions.add("concise 不包含 causal spans、evidence provenance 或 raw blobs。")
    elif redact:
        omissions.add("diagnostic-redacted 不讀取 raw blobs，並會遮罩秘密、"
                      "私人家目錄與過大欄位。")
    lines += ["## Omissions and trust labels", ""]
    if not omissions:
        lines += ["- No additional application-level omissions were detected.", ""]
    else:
        lines += [f"- {item}" for item in sorted(omissions)] + [""]
    return "\n".join(lines).rstrip() + "\n", warnings


def _render_text(value, redact: bool) -> str:
    text = str(value or "")
    return redact_text(text, inline_chars=16_000) if redact else text


def _quote(text: str) -> str:
    rows = str(text).splitlines() or [""]
    return "\n".join("> " + row for row in rows)


def _append_outcome(lines: list[str], message: dict, *, redact: bool) -> None:
    outcome = message.get("outcome")
    if outcome not in _OUTCOME_LABEL:
        lines += [
            "> Trust: legacy/unverified record; no semantic outcome or causal trace",
            "> was persisted for this assistant message.", "",
        ]
        return
    evidence = message.get("evidence") if isinstance(message.get("evidence"), list) else []
    verified = sum(1 for item in evidence
                   if isinstance(item, dict) and item.get("verified"))
    lines += [
        f"- Outcome: `{_OUTCOME_LABEL[outcome]}`",
        f"- Trace: `{message.get('trace_id') or 'unavailable'}`",
        f"- Turn: `{message.get('turn_id') or 'unavailable'}`",
        f"- Evidence: {verified} verified / {len(evidence)} issued",
        f"- Pending work: {len(message.get('pending_work') or [])}", "",
    ]
    if message.get("durable_progress"):
        lines += ["### Durable progress", "",
                  _render_text(message["durable_progress"], redact), ""]
    if message.get("pending_work"):
        lines += ["### Pending work", ""]
        lines += [f"- {_render_text(item, redact)}"
                  for item in message["pending_work"]]
        lines.append("")


def _append_evidence(lines: list[str], message: dict, *, redact: bool) -> None:
    evidence = message.get("evidence") if isinstance(message.get("evidence"), list) else []
    lines += ["### Evidence provenance", ""]
    if not evidence:
        lines += ["- No Harness-issued evidence records were persisted.", ""]
        return
    for item in evidence:
        if not isinstance(item, dict):
            continue
        payload = diagnostic_payload(item, inline_chars=8_000) if redact else item
        lines += ["````json", json.dumps(payload, ensure_ascii=False,
                                           indent=2, sort_keys=True), "````", ""]


def _append_prompt_reference(lines: list[str], message: dict) -> None:
    reference = message.get("prompt_reference")
    lines += ["### Prompt/version reference", ""]
    if not isinstance(reference, dict) or not reference:
        lines += [
            "- Exact runtime prompt reference was not persisted (legacy/unverified).",
            "- Hidden system or model-internal reasoning cannot be reconstructed.", "",
        ]
        return
    for key in sorted(reference):
        lines.append(f"- {key}: `{reference[key]}`")
    lines.append("")


def _append_trace(lines: list[str], conversation_id: str, message: dict,
                  trace_root: Path, *, redact: bool,
                  include_raw: bool) -> set[str]:
    omissions: set[str] = set()
    turn_id = str(message.get("turn_id") or "")
    if _SAFE_ID.fullmatch(turn_id) is None:
        lines += ["### Causal trace", "",
                  "- No valid turn identifier was persisted.", ""]
        omissions.add("這則訊息無法對應到本機 trajectory journal。")
        return omissions
    expected = trace_root / conversation_id / f"{turn_id}.jsonl"
    candidates = [expected] if expected.is_file() else list(
        trace_root.glob(f"*/{turn_id}.jsonl"))[:2]
    if len(candidates) != 1:
        lines += ["### Causal trace", "",
                  "- Journal is missing or ambiguous on this machine.", ""]
        omissions.add(f"turn {turn_id} 的 trajectory journal 缺失或不唯一。")
        return omissions
    try:
        events = TrajectoryJournal.read_events(
            candidates[0], tolerate_truncated_final=True)
    except (OSError, TrajectoryError) as exc:
        lines += ["### Causal trace", "", f"- Journal unreadable: {exc}", ""]
        omissions.add(f"turn {turn_id} 的 trajectory journal 無法驗證。")
        return omissions
    lines += ["### Causal spans", "",
              "| seq | span | parent | kind | source | state |",
              "|---:|---|---|---|---|---|"]
    for event in events:
        lines.append(
            f"| {event.sequence} | `{event.span_id}` | "
            f"`{event.parent_span_id or '-'}` | `{event.kind}` | "
            f"`{event.source}` | `{event.state}` |")
    lines += ["", "### Trace records", ""]
    blob_store = BlobStore(candidates[0].parent / "blobs", max_bytes=256 * 1024 * 1024)
    for event in events:
        payload = diagnostic_payload(event.payload, inline_chars=16_000) \
            if redact else event.payload
        record = {
            "sequence": event.sequence,
            "timestamp": event.timestamp,
            "trace_id": event.trace_id,
            "turn_id": event.turn_id,
            "span_id": event.span_id,
            "parent_span_id": event.parent_span_id,
            "kind": event.kind,
            "source": event.source,
            "task_id": event.task_id,
            "state": event.state,
            "payload": payload,
            "payload_ref": (event.payload_ref.to_dict()
                            if event.payload_ref is not None else None),
        }
        lines += ["````json", json.dumps(record, ensure_ascii=False,
                                           indent=2, sort_keys=True), "````"]
        if event.payload_ref is not None:
            if not include_raw:
                omissions.add("raw trace blobs 依匯出模式省略。")
            else:
                try:
                    raw = blob_store.get(event.payload_ref)
                    digest = hashlib.sha256(raw).hexdigest()
                    lines.append(f"Raw blob `{digest}` ({len(raw)} bytes):")
                    if event.payload_ref.media_type.startswith("text/"):
                        lines += ["````text", raw.decode("utf-8", "replace"), "````"]
                    else:
                        lines += ["````base64",
                                  base64.b64encode(raw).decode("ascii"), "````"]
                except (OSError, TrajectoryError) as exc:
                    lines.append(f"Raw blob unavailable/integrity failure: {exc}")
                    omissions.add(f"raw blob {event.payload_ref.sha256} 無法驗證。")
        lines.append("")
    return omissions


__all__ = [
    "ExportRequest", "ExportResult", "MODES", "export_conversation",
    "parse_request", "render_markdown",
]
