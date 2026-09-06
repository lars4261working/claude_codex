"""Trusted, restrictive tool hooks and Job-owned per-call cleanup.

Callbacks are synchronous shipped Python code. Budgets measure overruns; they
cannot kill a Python callback. A callback that does not return keeps its Job
active while the independent control thread continues acknowledging cancel.
"""

from __future__ import annotations

import contextvars
import json
import math
import threading
import time
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Callable

from ..jobs.manager import ResourceLease
from ..jobs.records import CleanupReport
from .tool_registry import wire_bytes

_HOOK = contextvars.ContextVar("ccb_running_tool_hook", default=None)
MAX_ARGUMENT_BYTES = 1024 * 1024


class LifecycleError(RuntimeError):
    pass


def freeze(value):
    if isinstance(value, dict):
        return MappingProxyType({key: freeze(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(freeze(item) for item in value)
    return value


def checked_arguments(arguments):
    if not isinstance(arguments, dict) or any(not isinstance(key, str) for key in arguments):
        raise LifecycleError("工具參數必須是 JSON 物件")
    try:
        raw = wire_bytes(arguments)
    except (TypeError, ValueError, RecursionError) as exc:
        raise LifecycleError("工具參數不是可序列化的有限 JSON 資料") from exc
    if len(raw) > MAX_ARGUMENT_BYTES:
        raise LifecycleError("工具參數超過 1 MiB 上限")
    return raw.decode("utf-8")


def reject_hook_reentry():
    active = _HOOK.get()
    if active is not None:
        active.reentered = True
        raise LifecycleError("lifecycle hook 不得重入工具分派")


@dataclass(frozen=True)
class HookDecision:
    action: str = "abstain"
    reason: str = ""

    def __post_init__(self):
        if self.action not in {"abstain", "deny"}:
            raise ValueError("pre hooks can only abstain or deny")
        object.__setattr__(self, "reason", str(self.reason)[:1000])


@dataclass(frozen=True)
class Hook:
    name: str
    callback: Callable = field(repr=False)
    budget_ms: float = 25.0

    def __post_init__(self):
        if not self.name or len(self.name) > 64 or not callable(self.callback):
            raise ValueError("hook requires a bounded name and callback")
        if not math.isfinite(self.budget_ms) or not 0 < self.budget_ms <= 1000:
            raise ValueError("hook observation budget must be between 0 and 1000 ms")


@dataclass(frozen=True)
class ToolLifecycle:
    before: tuple[Hook, ...] = ()
    after: tuple[Hook, ...] = ()
    on_cancel: tuple[Hook, ...] = ()
    cleanup: tuple[Hook, ...] = ()

    def __post_init__(self):
        for name in ("before", "after", "on_cancel", "cleanup"):
            hooks = tuple(getattr(self, name))
            if len(hooks) > 16 or any(not isinstance(hook, Hook) for hook in hooks):
                raise ValueError("lifecycle stages require at most 16 trusted Hooks")
            object.__setattr__(self, name, hooks)


@dataclass(frozen=True)
class CallView:
    id: str
    tool: str
    registration_id: str
    source_id: str
    generation: int
    arguments_json: str = field(repr=False)
    policy_json: str = field(repr=False)
    owner_json: str = field(repr=False)

    @property
    def arguments(self):
        return freeze(json.loads(self.arguments_json))

    @property
    def policy(self):
        return freeze(json.loads(self.policy_json))

    @property
    def owner(self):
        return freeze(json.loads(self.owner_json))


@dataclass(frozen=True)
class ToolOutcome:
    output: str
    handler_error: bool
    event_ok: bool
    details_json: str = field(repr=False)
    error_kind: str | None = None
    truncated: bool = False

    @property
    def details(self):
        return freeze(json.loads(self.details_json))

    def legacy(self):
        return self.output, self.handler_error


@dataclass
class _Invocation:
    hook: Hook
    attempted: bool = False
    running: bool = False
    complete: bool = False
    reentered: bool = False
    report: CleanupReport | None = None


class CallLifetime:
    def __init__(self, job, lease, view: CallView, lifecycle: ToolLifecycle,
                 diagnostics: list):
        self.job, self.lease, self.view, self.lifecycle = job, lease, view, lifecycle
        self.diagnostics = diagnostics
        self.active = True
        self._lock = threading.RLock()
        self._dispose_lock = threading.Lock()
        self._retry = threading.Event()
        self._cancellations = [_Invocation(hook) for hook in lifecycle.on_cancel]
        self._cleanup = [_Invocation(hook) for hook in reversed(lifecycle.cleanup)]
        self._source_released = False
        job.attach(ResourceLease("tool-lifecycle", self.report, self.cancel))
        lease.bind_cancel(lambda: job.manager.cancel(job.owner, job.id))

    def diagnostic(self, stage, hook, code, elapsed=0.0, message=""):
        # Diagnostics never mutate the canonical outcome or evidence issuer.
        with self._lock:
            self.diagnostics.append({
                "call_id": self.view.id, "stage": stage, "hook": hook.name,
                "code": code, "elapsed_ms": round(elapsed, 3),
                "message": str(message)[:1000]})
            del self.diagnostics[:-64]

    def _invoke(self, stage, invocation, *arguments):
        hook = invocation.hook
        with self._lock:
            if invocation.running:
                return None, "callback_still_running"
            invocation.running = invocation.attempted = True
            invocation.reentered = False
        token = _HOOK.set(invocation)
        started = time.monotonic()
        value, error = None, None
        try:
            value = hook.callback(*arguments)
        except Exception as exc:
            error = "hook_exception:" + type(exc).__name__
        finally:
            elapsed = (time.monotonic() - started) * 1000
            _HOOK.reset(token)
            with self._lock:
                invocation.running = False
        if invocation.reentered:
            error = "hook_reentry"
        if elapsed > hook.budget_ms:
            self.diagnostic(stage, hook, "budget_exceeded", elapsed)
            if stage == "before":
                error = error or "hook_budget_exceeded"
        if error:
            self.diagnostic(stage, hook, error, elapsed)
        return value, error

    def before(self):
        for hook in self.lifecycle.before:
            decision, error = self._invoke("before", _Invocation(hook), self.view)
            if error:
                raise LifecycleError("工具執行前 hook 失敗：" + error)
            if not isinstance(decision, HookDecision):
                self.diagnostic("before", hook, "invalid_pre_decision")
                raise LifecycleError("執行前 hook 只能 deny 或 abstain")
            if decision.action == "deny":
                raise LifecycleError(decision.reason or "工具已被執行前 hook 拒絕")

    def after(self, outcome: ToolOutcome):
        for hook in self.lifecycle.after:
            value, error = self._invoke("after", _Invocation(hook), self.view, outcome)
            if error:
                continue
            if value is not None and not isinstance(value, str):
                self.diagnostic("after", hook, "invalid_post_diagnostic")
            elif value:
                self.diagnostic("after", hook, "diagnostic", message=value)

    def cancel(self):
        for invocation in self._cancellations:
            with self._lock:
                if invocation.attempted:
                    continue
                invocation.attempted = True
            self._invoke("cancel", invocation, self.view)
            invocation.complete = True
        # The producer performs cleanup only after this callback physically
        # returns. Releasing a source from its own cancellation thread is early.
        self._retry.set()

    def _ready(self, *, include_callbacks=True):
        return (not self.active and self.job.children_ready()
                and (not include_callbacks or self.job.cancellation_quiescent())
                and all(not item.running for item in self._cancellations))

    def dispose(self, *, retry=False, include_callbacks=True):
        if not self._ready(include_callbacks=include_callbacks) or not self._dispose_lock.acquire(blocking=False):
            return
        try:
            for invocation in self._cleanup:
                if invocation.complete or (invocation.attempted and not retry):
                    continue
                value, error = self._invoke("cleanup", invocation, self.view)
                if error or not isinstance(value, CleanupReport):
                    value = CleanupReport("tool-cleanup", handles_released=False,
                                          issues=(error or "invalid_cleanup_receipt",))
                invocation.report = value
                invocation.complete = value.released
            report = self.report()
            if report.released:
                self._source_released = self.lease.release(report)
        finally:
            self._dispose_lock.release()

    def finish(self):
        self.active = False
        deadline = time.monotonic() + 2
        # A call cannot dispose a handle still in use by its descendants or a
        # cancellation callback. Failed cleanup remains queryable and retryable;
        # the independent control thread stays available while delivery waits.
        while not self._source_released:
            if self._ready():
                retry = self._retry.is_set()
                self._retry.clear()
                self.dispose(retry=retry)
            if self._source_released:
                break
            if time.monotonic() >= deadline:
                self.job.cleanup_pending()
            time.sleep(.025)

    def report(self):
        with self._lock:
            reports = [item.report for item in self._cleanup if item.report is not None]
            return CleanupReport(
                "tool-lifecycle", acquired=bool(self.lifecycle.cleanup or self.lifecycle.on_cancel),
                handles_released=all(item.complete for item in self._cleanup),
                children_released=self.job.children_ready(),
                threads_quiescent=not self.active and all(
                    not item.running for item in (*self._cancellations, *self._cleanup)),
                issues=tuple(issue for report in reports for issue in report.issues))
