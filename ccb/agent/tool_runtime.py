"""Per-loop registry authority, request snapshots and Job-owned source drain."""

from __future__ import annotations

from ..jobs.manager import ResourceLease, current_job
from .tool_registry import RegistryError, ToolRegistry

MODES = frozenset({"legacy", "observe", "enforce"})


def validate_mode(mode):
    if not isinstance(mode, str) or mode not in MODES:
        raise RegistryError("qwen_tool_registry_mode 必須是 legacy、observe 或 enforce")
    parent = current_job()
    if mode == "enforce" and (parent is None or parent.manager.mode != "enforce"):
        raise RegistryError("工具註冊表 enforce 需要先啟用 job_runtime_mode=enforce")
    return mode


class ToolRuntime:
    def __init__(self, mode="legacy"):
        self.mode = validate_mode(mode)
        self.registry = ToolRegistry()
        self.snapshot = None
        self.ctx = None
        self.job = None
        self._known = {}
        self._closed = False
        if self.mode == "enforce":
            parent = current_job()
            self.job = parent.manager.begin(parent.owner, "tool-registry", parent_id=parent.id)
            self.job.attach(ResourceLease("tool-sources", self.registry.cleanup_report,
                                          self._cancel))

    def bind(self, ctx, specs):
        self.ctx = ctx
        ctx.registry_runtime = self
        self.add(specs)

    def add(self, specs):
        if self.mode == "legacy":
            return
        groups = {}
        for spec in specs:
            if spec.name in self._known:
                if self._known[spec.name] is not spec:
                    raise RegistryError("tool definition changed within the loop")
                continue
            groups.setdefault((spec.source_id, spec.source_version), []).append(spec)
        for (source_id, version), group in groups.items():
            disposer = group[0].source_disposer if self.mode == "enforce" else None
            if self.mode == "enforce" and any(spec.source_disposer is not disposer for spec in group):
                raise RegistryError("one source must have one host disposer")
            self.registry.register(group, source_id=source_id, source_version=version,
                                   disposer=disposer)
            self._known.update((spec.name, spec) for spec in group)

    def begin_request(self, specs, *, with_tools):
        if self.mode == "legacy":
            return None
        self.add(specs)
        if self.snapshot is not None:
            self.snapshot.close()
        self.snapshot = self.registry.snapshot(
            shown=(spec.name for spec in specs) if with_tools else (),
            allowed=self.ctx.allowed_tools)
        return self.snapshot.schema() or None

    def observe(self, name):
        try:
            if self.snapshot is None:
                raise RegistryError("no model request snapshot")
            lease = self.registry.admit(self.snapshot, name)
            from ..jobs.records import CleanupReport
            lease.release(CleanupReport("observer", acquired=False))
        except RegistryError as exc:
            self.ctx.hook_diagnostics.append({"stage": "observe", "tool": name,
                                              "code": "decision_difference", "message": str(exc)})
            del self.ctx.hook_diagnostics[:-64]

    def _cancel(self):
        # Revoke admission immediately, but retain the current model-request
        # lease until its producer returns. collect() never unloads an active call.
        self.registry.close()
        self.registry.collect(retry=True)

    def close(self):
        if self._closed:
            return
        self._closed = True
        try:
            if self.snapshot is not None:
                self.snapshot.close()
            self.registry.close(cancel_active=False)
        finally:
            if self.job is not None:
                self.job.finish()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
