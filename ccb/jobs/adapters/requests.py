"""One HTTP request's handles and shared model lease."""

from __future__ import annotations

import socket
import threading

from ..records import CleanupReport
from ..services import ServiceLease


class RequestScope:
    def __init__(self):
        self.cancelled = threading.Event()
        self.active = True
        self._lock = threading.RLock()
        self._closing = threading.Lock()
        self._targets: list[object] = []
        self._lease = None
        self._acquired = False

    def acquire(self, endpoint, should_stop):
        self._lease = ServiceLease(
            endpoint, lambda: self.cancelled.is_set() or should_stop())
        self._acquired = True

    def add(self, target):
        with self._lock:
            self._targets.append(target)
        if self.cancelled.is_set():
            self.cancel()

    def cancel(self):
        self.cancelled.set()
        with self._lock:
            targets = list(self._targets)
        # Wake a read held by the request thread without blocking on the
        # buffered response's read lock. Only acquired client sockets are used.
        for target in targets:
            sock = getattr(target, "sock", None)
            if sock is None:
                sock = getattr(getattr(getattr(target, "fp", None), "raw", None),
                               "_sock", None)
            if sock is not None:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
        if not self.active:
            self._release()

    def _release(self):
        if not self._closing.acquire(blocking=False):
            return
        try:
            with self._lock:
                targets = list(reversed(self._targets))
            for target in targets:
                try:
                    target.close()
                except Exception:
                    continue  # Keep failed handles and the model lease for retry.
                with self._lock:
                    self._targets.remove(target)
            with self._lock:
                if not self._targets and self._lease is not None:
                    self._lease.release()
        finally:
            self._closing.release()

    def finish(self):
        self.active = False
        self._release()

    def cleanup_report(self):
        with self._lock:
            return CleanupReport(
                "qwen-request", scope="owned-http-request",
                handles_released=not self._targets,
                threads_quiescent=not self.active,
                leases_released=self._lease is None or self._lease.released,
                acquired=self._acquired,
                gaps=("external-server-requests-not-observable",))
