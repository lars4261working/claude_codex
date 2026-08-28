"""Harness-owned evidence issuance and provenance validation."""

from __future__ import annotations

import hashlib
import threading
from dataclasses import dataclass
from typing import Iterable

from .completion import ToolEvent
from .trajectory import (
    EventKind,
    EventSource,
    EventState,
    EvidenceRecord,
    TrajectoryError,
    TrajectoryEvent,
    TrajectoryJournal,
    new_id,
)


READ_TOOLS = frozenset({
    "read_file", "read_document", "list_dir", "glob_files", "search_text",
})
MUTATION_TOOLS = frozenset({
    "write_file", "edit_file", "edit_document", "apply_patch",
})
TEST_TOOLS = frozenset({"run_tests"})
PROCESS_TOOLS = frozenset({"run_bash"})
IMAGE_TOOLS = frozenset({"generate_image"})
WEB_READ_TOOLS = frozenset({"web_search", "read_webpage"})
DOWNLOAD_TOOLS = frozenset({"download_file"})
WORKER_TOOLS = frozenset({"merge_worker_patches"})


def evidence_kind(tool: str) -> str:
    if tool in READ_TOOLS:
        return "file_observation"
    if tool in MUTATION_TOOLS:
        return "workspace_mutation"
    if tool in TEST_TOOLS:
        return "test_run"
    if tool in PROCESS_TOOLS:
        return "process_run"
    if tool in IMAGE_TOOLS:
        return "image_artifact"
    if tool in WEB_READ_TOOLS:
        return "web_observation"
    if tool in DOWNLOAD_TOOLS:
        return "download_artifact"
    if tool in WORKER_TOOLS:
        return "worker_publication"
    return "tool_observation"


@dataclass(frozen=True)
class EvidenceReferenceCheck:
    valid: tuple[str, ...]
    unknown: tuple[str, ...]
    unverified: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return not self.unknown and not self.unverified


class EvidenceLedger:
    """The only issuer of evidence IDs for a Qwen turn."""

    def __init__(self, journal: TrajectoryJournal | None = None):
        self.journal = journal
        self._records: dict[str, EvidenceRecord] = {}
        self._lock = threading.RLock()

    @property
    def records(self) -> tuple[EvidenceRecord, ...]:
        with self._lock:
            return tuple(self._records.values())

    def reserve_id(self) -> str:
        return new_id("evidence")

    def issue(self, *, evidence_id: str, tool_event: ToolEvent,
              source_event: TrajectoryEvent, output: str = "",
              placeholder: bool = False) -> EvidenceRecord:
        if placeholder:
            raise TrajectoryError("placeholder results cannot issue evidence")
        if source_event.kind not in (
                EventKind.TOOL_RESULT.value, EventKind.WORKER_RESULT.value):
            raise TrajectoryError("evidence source must be a settled tool/worker event")
        output_sha = hashlib.sha256(str(output).encode("utf-8")).hexdigest()
        verified = bool(tool_event.ok)
        if tool_event.tool in ("run_tests", "run_bash"):
            verified = verified and not tool_event.timed_out \
                and tool_event.returncode in (None, 0)
        if tool_event.tool in MUTATION_TOOLS:
            verified = verified and tool_event.changed is not False
        metadata = {
            "state": "verified" if verified else "rejected",
            "rejected": not verified,
            "source_span_id": source_event.span_id,
            "source_output_sha256": output_sha,
            "changed": tool_event.changed,
            "returncode": tool_event.returncode,
            "timed_out": bool(tool_event.timed_out),
            "artifact": tool_event.artifact,
            "source_id": tool_event.source_id,
            "url": tool_event.url,
            "content_type": tool_event.content_type,
            "byte_count": tool_event.byte_count,
        }
        metadata = {key: value for key, value in metadata.items()
                    if value is not None}
        record = EvidenceRecord(
            evidence_id=evidence_id,
            event_sequence=source_event.sequence,
            kind=evidence_kind(tool_event.tool),
            verified=verified,
            tool=tool_event.tool,
            path=tool_event.path,
            sha256=tool_event.sha256 or output_sha,
            metadata=metadata,
        )
        with self._lock:
            if evidence_id in self._records:
                raise TrajectoryError(f"duplicate evidence identifier {evidence_id}")
            self._records[evidence_id] = record
        if self.journal is not None:
            self.journal.append(
                EventKind.VERIFICATION,
                source=EventSource.VERIFIER,
                state=(EventState.SUCCEEDED if verified else EventState.FAILED),
                parent_span_id=source_event.span_id,
                payload={"evidence": record.to_dict()}, durable=True)
        return record

    def get(self, evidence_id: str) -> EvidenceRecord | None:
        with self._lock:
            return self._records.get(str(evidence_id))

    def check_references(self, evidence_ids: Iterable[str], *,
                         require_verified: bool = True) -> EvidenceReferenceCheck:
        valid, unknown, unverified = [], [], []
        seen = set()
        for raw in evidence_ids:
            evidence_id = str(raw)
            if evidence_id in seen:
                continue
            seen.add(evidence_id)
            record = self.get(evidence_id)
            if record is None:
                unknown.append(evidence_id)
            elif require_verified and not record.verified:
                unverified.append(evidence_id)
            else:
                valid.append(evidence_id)
        return EvidenceReferenceCheck(
            tuple(valid), tuple(unknown), tuple(unverified))
