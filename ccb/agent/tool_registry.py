"""Scoped tool definitions, immutable request snapshots and source revocation.

Only trusted host code registers definitions. This module has no filesystem
plugin discovery or module loader. Execution policy remains in the tool facade;
registration and a model-visible schema never grant execution authority.
"""

from __future__ import annotations

import hashlib
import json
import threading
import uuid
from dataclasses import dataclass, field
from typing import Callable

from ..jobs.records import CleanupReport


class RegistryError(RuntimeError):
    pass


def wire_bytes(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


@dataclass(frozen=True)
class ToolDefinition:
    name: str
    description: str
    parameters_json: str = field(repr=False)
    need: int
    handler: Callable = field(repr=False, compare=False)
    summary: Callable = field(repr=False, compare=False)
    requires_web: bool = False

    @classmethod
    def capture(cls, spec):
        if (not spec.name or len(spec.name) > 128
                or not all(c.isascii() and (c.isalnum() or c in "_-") for c in spec.name)):
            raise RegistryError("invalid tool name")
        if not callable(spec.handler) or not callable(spec.summary):
            raise RegistryError("tool handler and summary must be callable")
        if type(spec.need) is not int or spec.need not in {0, 1, 2}:
            raise RegistryError("invalid permission requirement")
        if not isinstance(spec.parameters, dict):
            raise RegistryError("tool parameters must be an object schema")
        return cls(spec.name, str(spec.description), wire_bytes(spec.parameters).decode(),
                   spec.need, spec.handler, spec.summary, bool(spec.requires_web))

    @property
    def parameters(self):
        return json.loads(self.parameters_json)  # No mutable definition escapes.

    def to_spec(self):
        from .tools import ToolSpec
        return ToolSpec(self.name, self.description, self.parameters, self.need,
                        self.handler, self.summary, self.requires_web)

    def schema(self):
        from .tools import openai_schema
        return openai_schema([self.to_spec()])[0]


@dataclass(frozen=True)
class ToolRegistration:
    id: str
    scope: str
    source_id: str
    source_version: str
    generation: int
    schema_digest: str
    definition: ToolDefinition
    lifecycle: object = field(default=None, repr=False, compare=False)

    @property
    def name(self):
        return self.definition.name

    def metadata(self):
        return {key: getattr(self, key) for key in
                ("id", "scope", "source_id", "source_version", "generation", "schema_digest", "name")}


@dataclass
class _Source:
    id: str
    version: str
    generation: int
    active: bool = True
    snapshots: int = 0
    calls: dict = field(default_factory=dict)
    disposer: Callable | None = None
    disposing: bool = False
    disposed: bool = False
    cleanup: CleanupReport | None = None
    attempted: bool = False


class _SnapshotLease:
    def __init__(self, registry, sources):
        self.registry, self.sources = registry, sources
        self.closed = False
        self.snapshot = None

    def close(self):
        with self.registry._lock:
            if self.closed:
                return
            self.closed = True
            for source in self.sources:
                source.snapshots -= 1
        self.registry.collect()


@dataclass(frozen=True)
class ToolSnapshot:
    id: str
    scope: str
    registrations: tuple[ToolRegistration, ...]
    shown: frozenset[str]
    executable: frozenset[str]
    _lease: _SnapshotLease = field(repr=False, compare=False)

    @property
    def discovered(self):
        return tuple(reg.name for reg in self.registrations)

    def lookup(self, name):
        return next((reg for reg in self.registrations if reg.name == name), None)

    def schema(self):
        return [reg.definition.schema() for reg in self.registrations if reg.name in self.shown]

    def close(self):
        self._lease.close()


class CallLease:
    def __init__(self, registry, source, registration):
        self.registry, self.source, self.registration = registry, source, registration
        self.id = "tool-call-" + uuid.uuid4().hex[:16]
        self.cancelled = threading.Event()
        self.dispatched = self.released = False
        self._cancel = None

    def bind_cancel(self, callback):
        with self.registry._lock:
            if self._cancel is not None:
                raise RegistryError("a call has one host cancellation owner")
            self._cancel = callback
            cancelled = self.cancelled.is_set()
        if cancelled:
            callback()

    def cancel(self):
        with self.registry._lock:
            if self.cancelled.is_set() or self.released:
                return
            self.cancelled.set()
            callback = self._cancel
        if callback is not None:
            callback()

    def release(self, report: CleanupReport):
        with self.registry._lock:
            if self.released:
                return True
            if not isinstance(report, CleanupReport) or not report.released:
                return False
            self.released = True
            self.source.calls.pop(self.id, None)
        self.registry.collect()
        return True


class ToolRegistry:
    def __init__(self, *, scope: str | None = None):
        self.scope = scope or "tool-scope-" + uuid.uuid4().hex
        self._lock = threading.RLock()
        self._sources: dict[str, _Source] = {}
        self._bindings: dict[str, ToolRegistration] = {}
        self._generations: dict[str, int] = {}
        self._closed = False

    def register(self, specs, *, source_id="builtin", source_version="1",
                 lifecycle=None, disposer=None):
        if (not source_id or len(source_id) > 128 or len(source_version) > 128
                or not all(c.isascii() and (c.isalnum() or c in "_.:-") for c in source_id)):
            raise RegistryError("invalid source identity")
        specs = tuple(specs)
        definitions = tuple(ToolDefinition.capture(spec) for spec in specs)
        lifecycles = {spec.name: lifecycle if lifecycle is not None else getattr(spec, "lifecycle", None)
                      for spec in specs}
        if len({item.name for item in definitions}) != len(definitions):
            raise RegistryError("duplicate tool in registration batch")
        # JSON/schema material is prepared outside the authority lock.
        digests = {item.name: hashlib.sha256(wire_bytes(item.schema())).hexdigest()
                   for item in definitions}
        with self._lock:
            if self._closed:
                raise RegistryError("registry admission is closed")
            source = self._sources.get(source_id)
            if source and not source.active:
                if not source.disposed:
                    raise RegistryError("source disposal is still pending")
                source = None
            if source and (source.version != source_version or source.disposer is not disposer):
                raise RegistryError("source version/disposer changed without revocation")
            for definition in definitions:
                old = self._bindings.get(definition.name)
                if old is not None and not self._sources[old.source_id].disposed:
                    raise RegistryError("tool name collision: " + definition.name)
            if source is None:
                self._bindings = {name: reg for name, reg in self._bindings.items()
                                  if reg.source_id != source_id}
                generation = self._generations.get(source_id, 0) + 1
                self._generations[source_id] = generation
                source = _Source(source_id, source_version, generation, disposer=disposer)
                self._sources[source_id] = source
            added = tuple(ToolRegistration(
                "registration-" + uuid.uuid4().hex, self.scope, source_id, source_version,
                source.generation, digests[item.name], item, lifecycles[item.name]) for item in definitions)
            self._bindings.update((reg.name, reg) for reg in added)
            return added

    def snapshot(self, *, shown=None, allowed=None) -> ToolSnapshot:
        with self._lock:
            if self._closed:
                raise RegistryError("registry admission is closed")
            registrations = tuple(reg for reg in self._bindings.values()
                                  if self._sources[reg.source_id].active)
            discovered = frozenset(reg.name for reg in registrations)
            shown = discovered if shown is None else frozenset(shown)
            if shown - discovered:
                raise RegistryError("schema references an unregistered tool")
            executable = shown if allowed is None else shown & frozenset(allowed)
            sources = tuple(self._sources[name] for name in dict.fromkeys(
                reg.source_id for reg in registrations))
            for source in sources:
                source.snapshots += 1
            lease = _SnapshotLease(self, sources)
            snapshot = ToolSnapshot("tool-snapshot-" + uuid.uuid4().hex, self.scope,
                                    registrations, shown, executable, lease)
            lease.snapshot = snapshot
            return snapshot

    def admit(self, snapshot: ToolSnapshot, name: str) -> CallLease:
        with self._lock:
            if (self._closed or snapshot._lease.registry is not self
                    or snapshot._lease.snapshot is not snapshot
                    or snapshot._lease.closed or snapshot.scope != self.scope):
                raise RegistryError("snapshot is closed or belongs to another scope")
            registration = snapshot.lookup(name)
            if registration is None or name not in snapshot.executable or name not in snapshot.shown:
                raise RegistryError("tool was not shown and authorized for this model request")
            source = self._sources.get(registration.source_id)
            if source is None or not source.active or source.generation != registration.generation:
                raise RegistryError("tool source has been revoked")
            lease = CallLease(self, source, registration)
            source.calls[lease.id] = lease
            return lease

    def dispatch(self, lease: CallLease):
        """Last atomic source/stop check immediately before the handler."""
        with self._lock:
            if (lease.registry is not self or lease.released or lease.dispatched
                    or lease.source.calls.get(lease.id) is not lease
                    or lease.cancelled.is_set() or not lease.source.active):
                raise RegistryError("call stopped, revoked or already dispatched")
            lease.dispatched = True
            return lease.registration.definition

    def revoke(self, source_id: str, *, cancel_active=True):
        with self._lock:
            source = self._sources.get(source_id)
            if source is None:
                return False
            source.active = False
            calls = tuple(source.calls.values())
        if cancel_active:
            for call in calls:
                call.cancel()
        self.collect()
        return True

    def collect(self, *, retry=False):
        """Dispose only after all snapshot/call leases affirmatively release."""
        with self._lock:
            ready = [source for source in self._sources.values()
                     if not source.active and not source.disposed and not source.disposing
                     and (retry or not source.attempted)
                     and source.snapshots == 0 and not source.calls]
            for source in ready:
                source.disposing = True
                source.attempted = True
        for source in ready:
            try:
                report = source.disposer() if source.disposer else CleanupReport("tool-source")
                if not isinstance(report, CleanupReport):
                    report = CleanupReport("tool-source", handles_released=False,
                                           issues=("invalid_disposal_receipt",))
            except Exception:
                report = CleanupReport("tool-source", handles_released=False,
                                       issues=("source_disposal_failed",))
            with self._lock:
                source.cleanup = report
                source.disposed = report.released
                source.disposing = False

    def cleanup_report(self):
        with self._lock:
            sources = tuple(self._sources.values())
            return CleanupReport(
                "tool-registry", acquired=bool(sources),
                handles_released=self._closed and all(s.disposed for s in sources),
                leases_released=all(not s.calls and s.snapshots == 0 for s in sources),
                threads_quiescent=all(not s.disposing for s in sources),
                issues=tuple(issue for s in sources if s.cleanup for issue in s.cleanup.issues))

    def close(self, *, cancel_active=True):
        with self._lock:
            self._closed = True
            sources = tuple(self._sources)
        for source_id in sources:
            self.revoke(source_id, cancel_active=cancel_active)
        self.collect()
        return self.cleanup_report()
