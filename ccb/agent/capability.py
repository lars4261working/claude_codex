"""Explicit path preflight and safe-boundary capability escalation."""

from __future__ import annotations

import json
import os
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from .sandbox import NEED_EXEC, NEED_READ, NEED_WRITE, ToolError, Workspace
from .tools import ToolSpec
from .trajectory import TrajectoryError, clip_preview


PATH_STATUSES = frozenset({
    "file", "directory", "not-found", "out-of-scope", "permission-denied",
    "invalid",
})

_QUOTED_PATH = re.compile(r"[`\"']([^`\"'\n]*/[^`\"'\n]*)[`\"']")
_ABSOLUTE_PATH = re.compile(
    r"(?<![A-Za-z0-9_])(/(?:Users|home|Volumes|private|tmp|var)/[^\s，。；：！？]+)")
_RELATIVE_PATH = re.compile(
    r"(?<![A-Za-z0-9_/])((?:\.{1,2}/)?[A-Za-z0-9_.-]+/"
    r"[A-Za-z0-9_./@+ -]{1,300})(?=$|[\s，。；：！？])")
_WRITE_INTENT = re.compile(
    r"(?:修改|修復|改寫|寫入|新增|刪除|下載|儲存|保存|"
    r"edit|modify|fix|write|create|delete|download|save)",
    re.IGNORECASE)


@dataclass(frozen=True)
class PathPreflight:
    raw: str
    path: str | None
    status: str
    readable: bool
    writable: bool
    in_scope: bool
    message: str

    def __post_init__(self) -> None:
        if self.status not in PATH_STATUSES:
            raise TrajectoryError("invalid path preflight status")

    @property
    def accessible(self) -> bool:
        return self.status in {"file", "directory"} and self.readable

    def to_dict(self) -> dict:
        return {
            "raw": self.raw, "path": self.path, "status": self.status,
            "readable": self.readable, "writable": self.writable,
            "in_scope": self.in_scope, "message": self.message,
        }


def extract_explicit_paths(text: str) -> tuple[str, ...]:
    body = str(text or "")
    found: list[str] = []
    claimed: list[tuple[int, int]] = [
        match.span() for match in re.finditer(r"https?://\S+", body,
                                              re.IGNORECASE)]
    for pattern in (_QUOTED_PATH, _ABSOLUTE_PATH, _RELATIVE_PATH):
        for match in pattern.finditer(body):
            if any(
                    match.start() < end and start < match.end()
                    for start, end in claimed):
                continue
            value = match.group(1).strip().rstrip(')]}">')
            if value.startswith(("http://", "https://")) or value in found:
                continue
            # A slash used as prose punctuation is not a filesystem target.
            if "/" not in value or len(value) > 1024:
                continue
            found.append(value)
            claimed.append(match.span())
    return tuple(found[:20])


def preflight_path(workspace: Workspace, raw: str, *,
                   write_requested: bool = False) -> PathPreflight:
    text = str(raw or "").strip()
    if not text or "\x00" in text:
        return PathPreflight(text, None, "invalid", False, False, False,
                             "路徑為空或含有非法字元")
    candidate = Path(text).expanduser()
    if not candidate.is_absolute():
        candidate = workspace.root / candidate
    try:
        lexical = candidate.resolve()
    except (OSError, RuntimeError, ValueError) as exc:
        return PathPreflight(text, None, "invalid", False, False, False,
                             f"無法解析路徑：{exc}")
    try:
        resolved = workspace.resolve(text, for_write=write_requested)
        in_scope = True
    except ToolError as exc:
        status = "out-of-scope"
        return PathPreflight(
            text, str(lexical), status, os.access(lexical, os.R_OK),
            False, False, str(exc))
    if not resolved.exists():
        return PathPreflight(
            text, str(resolved), "not-found", False,
            bool(write_requested and workspace.allows(NEED_WRITE)), True,
            f"找不到 {workspace.display(resolved)}")
    readable = os.access(resolved, os.R_OK)
    writable = bool(workspace.allows(NEED_WRITE)
                    and os.access(resolved, os.W_OK)
                    and (workspace.level >= 2
                         or resolved == workspace.root
                         or workspace.root in resolved.parents))
    if not readable:
        return PathPreflight(
            text, str(resolved), "permission-denied", False, writable,
            in_scope, f"目前程序沒有讀取 {workspace.display(resolved)} 的權限")
    status = "file" if resolved.is_file() else (
        "directory" if resolved.is_dir() else "invalid")
    message = (f"已確認{('檔案' if status == 'file' else '目錄')}："
               f"{workspace.display(resolved)}" if status != "invalid" else
               f"{workspace.display(resolved)} 不是一般檔案或目錄")
    return PathPreflight(text, str(resolved), status, readable, writable,
                         in_scope, message)


def preflight_explicit_paths(workspace: Workspace, text: str) \
        -> tuple[PathPreflight, ...]:
    write_requested = bool(_WRITE_INTENT.search(str(text or "")))
    return tuple(preflight_path(
        workspace, raw, write_requested=write_requested)
        for raw in extract_explicit_paths(text))


CAPABILITY_TOOLS = {
    "read": frozenset({"read_file", "read_document", "list_dir",
                       "glob_files", "search_text", "git_status", "git_diff"}),
    "write": frozenset({"write_file", "edit_file", "edit_document",
                        "apply_patch"}),
    "execute": frozenset({"run_bash", "run_tests"}),
    "web": frozenset({"web_search", "read_webpage", "download_file"}),
    "image": frozenset({"generate_image"}),
}


@dataclass(frozen=True)
class CapabilityDecision:
    approved: bool
    requested: tuple[str, ...]
    added: tuple[str, ...]
    denied: tuple[str, ...]
    reason: str

    def to_dict(self) -> dict:
        return {"approved": self.approved, "requested": list(self.requested),
                "added": list(self.added), "denied": list(self.denied),
                "reason": self.reason}


class CapabilityBroker:
    """Filter escalation against original availability and hard policy."""

    def __init__(self, workspace: Workspace, catalog: Iterable[ToolSpec], *,
                 initial: Iterable[ToolSpec] = (),
                 explicit_allowlist: Iterable[str] | None = None):
        self.workspace = workspace
        self.catalog = {spec.name: spec for spec in catalog}
        self.active = {spec.name: spec for spec in initial}
        self.allowlist = (frozenset(str(name) for name in explicit_allowlist)
                          if explicit_allowlist is not None else None)
        self._pending: dict[str, ToolSpec] = {}
        self._decisions: list[CapabilityDecision] = []
        self._lock = threading.RLock()

    @property
    def decisions(self) -> tuple[CapabilityDecision, ...]:
        with self._lock:
            return tuple(self._decisions)

    def request(self, arguments: dict) -> CapabilityDecision:
        if not isinstance(arguments, dict):
            raise TrajectoryError("request_capability arguments must be an object")
        capability = str(arguments.get("capability") or "").strip().lower()
        exact = arguments.get("tool_names") or []
        if isinstance(exact, str):
            exact = [exact]
        requested = set(str(name) for name in exact if str(name))
        if capability:
            requested.update(CAPABILITY_TOOLS.get(capability, ()))
        if not requested:
            decision = CapabilityDecision(
                False, (), (), (),
                "請提供 capability=read/write/execute/web/image 或 tool_names")
            with self._lock:
                self._decisions.append(decision)
            return decision
        added, denied = [], []
        with self._lock:
            for name in sorted(requested):
                spec = self.catalog.get(name)
                if spec is None:
                    required_need = (
                        NEED_WRITE if name in CAPABILITY_TOOLS["write"]
                        or name == "download_file" else
                        NEED_EXEC if name in CAPABILITY_TOOLS["execute"] else
                        NEED_READ)
                    if not self.workspace.allows(required_need):
                        denied.append(
                            f"{name}: permission {self.workspace.permission} is insufficient")
                        continue
                    if name in CAPABILITY_TOOLS["web"] \
                            and not self.workspace.allow_web:
                        denied.append(f"{name}: qwen_web_access is disabled")
                        continue
                    denied.append(f"{name}: runtime unavailable")
                    continue
                if self.allowlist is not None and name not in self.allowlist:
                    denied.append(f"{name}: excluded by qwen_tool_names")
                    continue
                if not self.workspace.allows(spec.need):
                    denied.append(
                        f"{name}: permission {self.workspace.permission} is insufficient")
                    continue
                if spec.requires_web and not self.workspace.allow_web:
                    denied.append(f"{name}: qwen_web_access is disabled")
                    continue
                if name not in self.active:
                    self._pending[name] = spec
                    added.append(name)
            decision = CapabilityDecision(
                approved=bool(added), requested=tuple(sorted(requested)),
                added=tuple(added), denied=tuple(denied),
                reason=("approved for next safe model boundary" if added else
                        "no requested capability could be added"))
            self._decisions.append(decision)
            return decision

    def activate_pending(self) -> tuple[ToolSpec, ...]:
        with self._lock:
            specs = tuple(self._pending[name] for name in sorted(self._pending))
            self.active.update(self._pending)
            self._pending.clear()
            return specs

    def tool_spec(self) -> ToolSpec:
        def handler(_ctx, args):
            return json.dumps(self.request(args).to_dict(), ensure_ascii=False,
                              sort_keys=True)

        return ToolSpec(
            name="request_capability",
            description=(
                "Request additional tools at the next safe model boundary. Use when "
                "the current schema lacks a required read/write/execute/web/image "
                "capability. This cannot bypass qwen_tool_names, workspace permission, "
                "network/Web policy, or runtime availability. A denial is final until "
                "the user changes configuration. Example: "
                '{"capability":"read","tool_names":["read_file"]}.'),
            parameters={
                "type": "object",
                "properties": {
                    "capability": {
                        "type": "string",
                        "enum": ["read", "write", "execute", "web", "image"],
                        "description": "Capability family needed for the next step."},
                    "tool_names": {
                        "type": "array", "items": {"type": "string"},
                        "description": "Optional exact tool names; hard policy still applies."},
                    "reason": {"type": "string",
                               "description": "Short task-specific reason."},
                },
                "additionalProperties": False,
            },
            need=NEED_READ,
            handler=handler,
            summary=lambda args: "request_capability " + clip_preview(
                str(args.get("capability") or args.get("tool_names") or ""), 120),
        )
