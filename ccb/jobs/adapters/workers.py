"""Lifecycle adapter for the existing writable assignment executor."""

from __future__ import annotations

import contextvars
import threading
import time
from contextlib import contextmanager

from ..manager import ResourceLease
from ..records import CleanupReport

_GATE_HELD = contextvars.ContextVar("ccb_worker_assignment_gate", default=False)


def assignment_gate_held() -> bool:
    return _GATE_HELD.get()


class WorkerScope:
    def __init__(self, parent, assignment_id):
        self.handle = parent.manager.prepare(parent.owner, "worker", parent_id=parent.id)
        self.handle.correlate(assignment_id=assignment_id)
        self.worktree = None
        self.finished = False
        self.cancel_event = threading.Event()
        self._gate = None
        self._release_lock = threading.Lock()
        self.handle.attach(ResourceLease("worker-assignment", self.report, self.cancel))

    def cancel(self):
        self.cancel_event.set()
        if self.finished:
            self.cleanup()

    def report(self):
        return CleanupReport(
            "worker", scope="assignment-and-detached-worktree",
            handles_released=self.finished,
            children_released=self.handle.children_ready(),
            threads_quiescent=self.finished,
            worktree_released=self.worktree is None or self.worktree._cleaned,
            leases_released=self._gate is None,
            acquired=self.worktree is not None)

    @contextmanager
    def execute(self, should_stop):
        from ...agent.concurrency import worker_request_gate, RegistryStopped
        with self.handle.activate():
            if should_stop() or self.handle.cancelled:
                raise RegistryStopped("已由使用者停止")
            gate = worker_request_gate().slot(stop_event=self.cancel_event)
            gate.__enter__()
            self._gate = gate
            token = _GATE_HELD.set(True)
            try:
                if should_stop() or not self.handle.manager.start(self.handle):
                    raise RegistryStopped("已由使用者停止")
                yield
            finally:
                _GATE_HELD.reset(token)

    def wait_children(self):
        deadline = time.monotonic() + 2
        while not self.handle.resources_ready(exclude={"worker-assignment"}):
            if time.monotonic() >= deadline:
                self.handle.cleanup_pending()
            time.sleep(.025)

    def cleanup(self):
        if not self.finished or not self.handle.resources_ready(
                exclude={"worker-assignment"}, include_callbacks=False):
            return
        if not self._release_lock.acquire(blocking=False):
            return
        try:
            if self.worktree is not None:
                self.worktree.cleanup()
            if self._gate is not None:
                self._gate.__exit__(None, None, None)
                self._gate = None
        finally:
            self._release_lock.release()

    def finish(self, *, error=None):
        self.finished = True
        try:
            self.cleanup()
        except Exception as exc:
            error = error or exc
        self.handle.finish(error=error)
