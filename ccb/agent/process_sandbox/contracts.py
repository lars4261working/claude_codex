"""Host-owned sandbox requests and explicit, immutable enforcement receipts."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from enum import StrEnum
from pathlib import Path

from ..sandbox import ToolError


class Strength(StrEnum):
    FULL = "full"
    PARTIAL = "partial"
    UNAVAILABLE = "unavailable"
    NOT_REQUESTED = "not_requested"


class ErrorCode(StrEnum):
    DEPENDENCY = "misconfigured-dependency"
    DENIED = "denied-before-spawn"
    UNAVAILABLE = "policy-unavailable"
    PARTIAL = "policy-partial"
    START = "sandbox-start-failed"
    COMMAND = "command-failed"
    CLEANUP = "cleanup-unconfirmed"


@dataclass(frozen=True)
class Axis:
    name: str
    strength: Strength
    scope: str
    gaps: tuple[str, ...] = ()

    def __post_init__(self):
        object.__setattr__(self, "strength", Strength(self.strength))
        object.__setattr__(self, "gaps", tuple(self.gaps))


@dataclass(frozen=True)
class EnforcementReport:
    backend: str
    version: str
    mode: str
    axes: tuple[Axis, ...]
    required: tuple[str, ...] = ()
    policy_digest: str | None = None
    status: str = "planned"
    issues: tuple[str, ...] = ()

    def __post_init__(self):
        names = {axis.name for axis in self.axes}
        if names != {"fs_read", "fs_write", "network", "process_visibility", "descendant_cleanup"}:
            raise ValueError("sandbox receipt requires all five distinct axes")
        if len(self.axes) != len(names) or set(self.required) - names:
            raise ValueError("invalid required sandbox axes")
        for field in ("axes", "required", "issues"):
            object.__setattr__(self, field, tuple(getattr(self, field)))

    @property
    def admitted(self):
        return self.status == "bypassed" or all(
            axis.strength == Strength.FULL for axis in self.axes if axis.name in self.required)

    def as_dict(self):
        return {"schema_version": 1, **asdict(self), "admitted": self.admitted}


class SandboxError(ToolError):
    def __init__(self, code, message, report=None):
        self.code = ErrorCode(code)
        self.report = report
        super().__init__(f"{self.code}：{message}")


def policy_digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":"), allow_nan=False).encode()).hexdigest()


@dataclass(frozen=True)
class SandboxRequest:
    workspace: Path
    scratch: Path
    argv: tuple[str, ...]
    read_roots: tuple[Path, ...]
    runtime_roots: tuple[Path, ...]
    protected: tuple[Path, ...]
    environment: tuple[tuple[str, str], ...]
    owner: tuple[tuple[str, str], ...]
    allow_network: bool = False
    required: tuple[str, ...] = ("fs_read", "fs_write", "network")

    def __post_init__(self):
        if not self.argv or any(not isinstance(a, str) or "\0" in a for a in self.argv):
            raise SandboxError(ErrorCode.DENIED, "命令 argv 無效")
        for field in ("argv", "read_roots", "runtime_roots", "protected", "environment", "owner", "required"):
            object.__setattr__(self, field, tuple(getattr(self, field)))


@dataclass(frozen=True)
class SandboxPlan:
    request: SandboxRequest
    argv: tuple[str, ...]
    report: EnforcementReport
    identities: tuple[tuple[str, tuple[int, ...]], ...]
    startup_marker: Path | None = None

    def admit(self):
        if not self.report.admitted:
            missing = [axis.name for axis in self.report.axes
                       if axis.name in self.report.required and axis.strength != Strength.FULL]
            unavailable = any(axis.strength == Strength.UNAVAILABLE for axis in self.report.axes
                              if axis.name in self.report.required)
            code = ErrorCode.UNAVAILABLE if unavailable else ErrorCode.PARTIAL
            detail = "; ".join(self.report.issues)
            raise SandboxError(code, "無法完整限制 " + ", ".join(missing) +
                               ("；" + detail if detail else ""), self.report)
        for path, expected in self.identities:
            if identity(Path(path)) != expected:
                raise SandboxError(ErrorCode.DENIED, "sandbox root/executable 在驗證後改變", self.report)
        return self


def identity(path):
    try:
        stat = Path(path).stat()
        directory = Path(path).is_dir()
        return (stat.st_dev, stat.st_ino, stat.st_mode, stat.st_uid, stat.st_nlink,
                0 if directory else stat.st_size, 0 if directory else stat.st_mtime_ns)
    except OSError as exc:
        raise SandboxError(ErrorCode.DENIED, "無法驗證 sandbox 路徑") from exc
