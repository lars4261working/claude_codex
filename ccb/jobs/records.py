"""Immutable lifecycle facts. A result is separate from resource release."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import StrEnum


class JobState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    STOPPING = "stopping"
    CLEANUP_FAILED = "cleanup_failed"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"


class ResourceState(StrEnum):
    UNACQUIRED = "unacquired"
    HELD = "held"
    RELEASING = "releasing"
    RELEASED = "released"
    UNKNOWN = "unknown"


ORDERLY = frozenset({JobState.SUCCEEDED, JobState.FAILED, JobState.CANCELLED})
TERMINAL = ORDERLY | {JobState.INTERRUPTED}


@dataclass(frozen=True)
class JobOwner:
    workspace: str
    runtime: str
    conversation: str
    turn: str | None = None
    # Issued by the host manager, never deserialized from an HTTP/model field.
    _key: str = field(default="", repr=False, compare=False)

    def public(self) -> dict:
        return {name: getattr(self, name) for name in
                ("workspace", "runtime", "conversation", "turn")}


@dataclass(frozen=True)
class CleanupReport:
    producer: str
    scope: str = "registered-resources"
    handles_released: bool = True
    children_released: bool = True
    leases_released: bool = True
    pipes_drained: bool = True
    threads_quiescent: bool = True
    worktree_released: bool = True
    acquired: bool = False
    elapsed_ms: float = 0.0
    issues: tuple[str, ...] = ()
    gaps: tuple[str, ...] = ()

    @property
    def released(self) -> bool:
        return all((self.handles_released, self.children_released,
                    self.leases_released, self.pipes_drained,
                    self.threads_quiescent, self.worktree_released))

    def as_dict(self) -> dict:
        return {**asdict(self), "released": self.released}


@dataclass(frozen=True)
class JobRecord:
    id: str
    owner: JobOwner
    kind: str
    state: JobState = JobState.QUEUED
    resource: ResourceState = ResourceState.UNACQUIRED
    parent_id: str | None = None
    lane: str | None = None
    revision: int = 0
    submitted_at: float = 0.0
    updated_at: float = 0.0
    started_at: float | None = None
    finished_at: float | None = None
    cancel_requested_at: float | None = None
    last_progress_at: float | None = None
    progress: tuple[int | None, int | None] = (None, None)
    cause: str | None = None
    diagnostics_error: bool = False
    correlation: tuple[tuple[str, str], ...] = ()
    cleanup: CleanupReport | None = None

    def __post_init__(self):
        object.__setattr__(self, "state", JobState(self.state))
        object.__setattr__(self, "resource", ResourceState(self.resource))
        if self.state in ORDERLY and self.resource not in {
                ResourceState.RELEASED, ResourceState.UNACQUIRED}:
            raise ValueError("orderly settlement requires confirmed resource release")
        if self.state == JobState.INTERRUPTED and self.resource != ResourceState.UNKNOWN:
            raise ValueError("interrupted history has unknown resources")
        if self.state in ORDERLY and self.cleanup and not self.cleanup.released:
            raise ValueError("an incomplete cleanup report cannot be terminal")

    def as_dict(self) -> dict:
        data = asdict(self)
        data.update(schema_version=1, owner=self.owner.public(),
                    state=str(self.state), resource=str(self.resource),
                    correlation=dict(self.correlation),
                    cleanup=self.cleanup.as_dict() if self.cleanup else None)
        return data
