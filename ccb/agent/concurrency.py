"""Qwen parent/worker cancellation and request-concurrency primitives.

The writable-worker harness creates fresh :class:`MlxClient` instances and
worker threads.  This module keeps their lifetime rules independent from the
tool implementation so the backend can stop every client even when creation
races with ``/stop``.

The process-wide worker gate has a non-configurable hard ceiling of two.  A
server manager may lower the effective cap to one (for example for an
externally managed MLX server whose native limit cannot be verified), but no
configuration value can raise it above two.
"""

from __future__ import annotations

import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Callable, Iterator


MAX_WORKER_REQUESTS = 2
DEFAULT_WORKER_JOIN_TIMEOUT = 5.0
_GATE_POLL_SECONDS = 0.05


def clamp_worker_concurrency(value, default: int = MAX_WORKER_REQUESTS) -> int:
    """Return an integer in ``[1, 2]`` for every input shape."""
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError):
        try:
            parsed = int(default)
        except (TypeError, ValueError, OverflowError):
            parsed = MAX_WORKER_REQUESTS
    return max(1, min(MAX_WORKER_REQUESTS, parsed))


def clamp_join_timeout(value, default: float = DEFAULT_WORKER_JOIN_TIMEOUT) -> float:
    """Bound stop joins so malformed configuration cannot block indefinitely."""
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        parsed = float(default)
    if parsed != parsed:  # NaN
        parsed = float(default)
    return max(0.05, min(30.0, parsed))


class RegistryStopped(RuntimeError):
    """Raised when work tries to cross the shared stop boundary."""


class _CleanupOnce:
    def __init__(self, callback: Callable[[], None] | None):
        self._callback = callback
        self._lock = threading.Lock()
        self._ran = False

    def run(self) -> bool:
        if not self._lock.acquire(blocking=False):
            return False
        try:
            if self._ran:
                return True
            try:
                if self._callback is not None:
                    self._callback()
            except Exception:
                return False  # Retain the lease; an explicit retry may release it.
            self._ran = True
            return True
        finally:
            self._lock.release()


@dataclass
class _ClientRecord:
    client: object
    role: str
    closing: bool = False
    closed: bool = False


@dataclass
class _WorkerRecord:
    thread: threading.Thread
    cleanup: _CleanupOnce
    worker_id: str
    owns_thread: bool = False
    finished: bool = False


@dataclass(frozen=True)
class StopReport:
    clients_closed: int
    workers_seen: int
    workers_alive: int


class ClientRegistry:
    """Thread-safe parent/worker client, thread, and cleanup registry.

    Registration and setting the shared stop event are serialized by one lock:
    a client is therefore either included in ``stop()``'s snapshot, or rejected
    and closed before it can issue a request.  Potentially blocking close/join
    and cleanup operations deliberately happen outside that lock.
    """

    def __init__(self, *, join_timeout: float = DEFAULT_WORKER_JOIN_TIMEOUT):
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._clients: dict[str, _ClientRecord] = {}
        self._workers: dict[int, _WorkerRecord] = {}
        self._join_timeout = clamp_join_timeout(join_timeout)
        self._rearm_allowed = False
        self._turn_active = False

    @property
    def stop_event(self) -> threading.Event:
        return self._stop_event

    @property
    def stopped(self) -> bool:
        return self._stop_event.is_set()

    def begin_turn(self) -> bool:
        """Re-arm cancellation only after the previous turn fully quiesced.

        ``/stop`` is a turn boundary, not a permanent backend shutdown.  Replacing
        the event while an old client/worker still exists would let that old work
        miss cancellation, so a new turn is admitted only when both registries are
        empty.
        """
        self._reap()
        with self._lock:
            if self._turn_active or self._clients or self._workers:
                return False
            if self._stop_event.is_set():
                if not self._rearm_allowed:
                    # Preserve a stop which raced ahead of turn startup for one
                    # admission attempt, but never poison the backend forever.
                    self._rearm_allowed = True
                    return False
                self._stop_event = threading.Event()
                self._rearm_allowed = False
            self._turn_active = True
            return True

    def end_turn(self) -> None:
        """Release the turn lease and make a completed cancellation re-armable."""

        with self._lock:
            self._turn_active = False
            if (self._stop_event.is_set()
                    and not self._clients and not self._workers):
                self._rearm_allowed = True

    def set_join_timeout(self, value) -> None:
        timeout = clamp_join_timeout(value)
        with self._lock:
            self._join_timeout = timeout

    def _close_token(self, token: str) -> None:
        with self._lock:
            record = self._clients.get(token)
            if record is None or record.closing or record.closed:
                return
            record.closing = True
        succeeded = False
        try:
            close = getattr(record.client, "close", None)
            if callable(close):
                close()
            succeeded = True
        except Exception:
            pass  # A failed close remains owned and visible for retry.
        finally:
            with self._lock:
                record.closing = False
                record.closed = succeeded
        self._reap()

    def _reap(self) -> None:
        with self._lock:
            clients, workers = list(self._clients.items()), list(self._workers.items())
        closed, finished = [], []
        for token, record in clients:
            if not record.closed or record.closing:
                continue
            probe = getattr(record.client, "cleanup_report", None)
            try:
                if not callable(probe) or probe().released:
                    closed.append((token, record))
            except Exception:
                pass
        for key, record in workers:
            if (record.finished and record.cleanup._ran
                    and (not record.owns_thread or not record.thread.is_alive())):
                finished.append((key, record))
        with self._lock:
            for token, record in closed:
                if self._clients.get(token) is record:
                    self._clients.pop(token)
            for key, record in finished:
                if self._workers.get(key) is record:
                    self._workers.pop(key)

    def cleanup_report(self):
        from ..jobs.records import CleanupReport
        self._reap()
        with self._lock:
            return CleanupReport(
                "qwen-registry", handles_released=not self._clients,
                threads_quiescent=not self._workers and not self._turn_active,
                worktree_released=all(r.cleanup._ran for r in self._workers.values()),
                acquired=True)

    def register_client(self, client: object, *, role: str = "worker") -> str | None:
        """Register before requests, retaining even rejected clients until close."""
        token = uuid.uuid4().hex
        with self._lock:
            rejected = self._stop_event.is_set()
            self._clients[token] = _ClientRecord(client=client, role=str(role))
        if rejected:
            self._close_token(token)
            return None
        return token

    def unregister_client(self, token: str, *, close: bool = True) -> None:
        if close:
            self._close_token(token)
        else:
            with self._lock:
                self._clients.pop(token, None)

    @contextmanager
    def client(self, client: object, *, role: str = "worker") -> Iterator[object]:
        token = self.register_client(client, role=role)
        if token is None:
            raise RegistryStopped("已由使用者停止")
        try:
            yield client
        finally:
            self.unregister_client(token)

    def start_worker(self, thread: threading.Thread, *, worker_id: str = "",
                     cleanup: Callable[[], None] | None = None) -> bool:
        """Register and start ``thread`` atomically with respect to ``stop()``.

        Worker targets should call :meth:`finish_worker` in ``finally``.  When
        stop won before registration, the thread is never started and cleanup
        runs immediately.
        """
        cleanup_once = _CleanupOnce(cleanup)
        key = id(thread)
        with self._lock:
            if self._stop_event.is_set():
                rejected = True
            else:
                rejected = False
                self._workers[key] = _WorkerRecord(
                    thread=thread, cleanup=cleanup_once,
                    worker_id=str(worker_id or thread.name), owns_thread=True)
                try:
                    thread.start()
                except Exception:
                    self._workers.pop(key, None)
                    rejected = True
        if rejected:
            cleanup_once.run()
            return False
        return True

    def register_worker(self, thread: threading.Thread | None = None, *,
                        worker_id: str = "",
                        cleanup: Callable[[], None] | None = None) -> bool:
        """Register an already-running executor thread before model access.

        ``ThreadPoolExecutor`` owns thread startup, so it cannot use
        :meth:`start_worker`.  Its task calls this method as its first action and
        MUST call :meth:`finish_worker` in ``finally``.  A task that loses the
        stop race is rejected and cleaned without issuing a model request.
        """
        thread = thread or threading.current_thread()
        cleanup_once = _CleanupOnce(cleanup)
        key = id(thread)
        with self._lock:
            rejected = self._stop_event.is_set() or key in self._workers
            if not rejected:
                self._workers[key] = _WorkerRecord(
                    thread=thread, cleanup=cleanup_once,
                    worker_id=str(worker_id or thread.name))
        if rejected:
            cleanup_once.run()
            return False
        return True

    def finish_worker(self, thread: threading.Thread | None = None) -> None:
        thread = thread or threading.current_thread()
        with self._lock:
            record = self._workers.get(id(thread))
            if record is not None:
                record.finished = True
        if record is not None:
            record.cleanup.run()
        self._reap()

    def stop(self, *, join_timeout: float | None = None) -> StopReport:
        """Cancel and join; never reclaim a worktree still used by a worker."""
        with self._lock:
            self._stop_event.set()
            clients = list(self._clients)
            workers = list(self._workers.values())
            if clients or workers:
                self._rearm_allowed = True
            timeout = (self._join_timeout if join_timeout is None
                       else clamp_join_timeout(join_timeout))
        for token in clients:
            self._close_token(token)
        deadline = time.monotonic() + timeout
        for record in workers:
            thread = record.thread
            if thread is threading.current_thread() or not thread.is_alive():
                continue
            remaining = max(0.0, deadline - time.monotonic())
            if remaining <= 0:
                break
            try:
                thread.join(remaining)
            except RuntimeError:
                pass
        for record in workers:
            if not record.thread.is_alive():
                record.finished = True
            if record.finished:
                record.cleanup.run()
        self._reap()
        return StopReport(clients_closed=len(clients), workers_seen=len(workers),
                          workers_alive=sum(r.thread.is_alive() for r in workers))

    def snapshot(self) -> dict:
        self._reap()
        with self._lock:
            roles: dict[str, int] = {}
            for record in self._clients.values():
                roles[record.role] = roles.get(record.role, 0) + 1
            return {
                "stopped": self._stop_event.is_set(),
                "clients": len(self._clients),
                "client_roles": roles,
                "workers": len(self._workers),
                "turn_active": self._turn_active,
                "join_timeout": self._join_timeout,
            }


class WorkerRequestGate:
    """Process-wide request gate with a hard ceiling of two worker streams."""

    def __init__(self, effective_cap: int = MAX_WORKER_REQUESTS):
        self._semaphore = threading.BoundedSemaphore(MAX_WORKER_REQUESTS)
        self._condition = threading.Condition()
        self._effective_cap = clamp_worker_concurrency(effective_cap)
        self._in_flight = 0
        self._peak = 0
        self._total = 0

    def configure(self, effective_cap) -> int:
        cap = clamp_worker_concurrency(effective_cap)
        with self._condition:
            self._effective_cap = cap
            self._condition.notify_all()
        return cap

    def _acquire(self, stop_event: threading.Event | None,
                 timeout: float | None) -> None:
        started = time.monotonic()

        def remaining() -> float | None:
            if timeout is None:
                return None
            return max(0.0, float(timeout) - (time.monotonic() - started))

        while True:
            if stop_event is not None and stop_event.is_set():
                raise RegistryStopped("已由使用者停止")
            left = remaining()
            if left is not None and left <= 0:
                raise TimeoutError("等待 Qwen worker request slot 逾時")
            wait = _GATE_POLL_SECONDS if left is None else min(_GATE_POLL_SECONDS, left)
            if self._semaphore.acquire(timeout=wait):
                break

        admitted = False
        try:
            with self._condition:
                while self._in_flight >= self._effective_cap:
                    if stop_event is not None and stop_event.is_set():
                        raise RegistryStopped("已由使用者停止")
                    left = remaining()
                    if left is not None and left <= 0:
                        raise TimeoutError("等待 Qwen worker request slot 逾時")
                    self._condition.wait(
                        _GATE_POLL_SECONDS if left is None
                        else min(_GATE_POLL_SECONDS, left))
                if stop_event is not None and stop_event.is_set():
                    raise RegistryStopped("已由使用者停止")
                self._in_flight += 1
                self._total += 1
                self._peak = max(self._peak, self._in_flight)
                admitted = True
        finally:
            if not admitted:
                self._semaphore.release()

    def _release(self) -> None:
        with self._condition:
            self._in_flight -= 1
            self._condition.notify_all()
        self._semaphore.release()

    @contextmanager
    def slot(self, *, stop_event: threading.Event | None = None,
             timeout: float | None = None) -> Iterator[None]:
        self._acquire(stop_event, timeout)
        try:
            yield
        finally:
            self._release()

    def snapshot(self) -> dict:
        with self._condition:
            return {
                "hard_cap": MAX_WORKER_REQUESTS,
                "effective_cap": self._effective_cap,
                "in_flight": self._in_flight,
                "peak_in_flight": self._peak,
                "total_acquired": self._total,
            }


_PROCESS_WORKER_REQUEST_GATE = WorkerRequestGate()


def worker_request_gate() -> WorkerRequestGate:
    """Return the one process-wide gate shared by every Qwen backend."""
    return _PROCESS_WORKER_REQUEST_GATE
