"""Bounded capture and cleanup of an acquired process scope.

POSIX process groups cover ordinary descendants, including a root which exits
before them. They cannot confine setsid/daemon escapes. A leaked inherited pipe
keeps cleanup unconfirmed; handles remain owned by the scope until EOF/reap.
No process table scan or persisted PID is used as authority to kill a process.
"""

from __future__ import annotations

import os
import signal
import subprocess
import threading
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable

from .records import CleanupReport


class BoundedCapture:
    def __init__(self, limit: int):
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 64:
            raise ValueError("capture limit must be an integer >= 64 bytes")
        self.limit = limit
        self.total = 0
        self.head = bytearray()
        self.tail = bytearray()
        self.lock = threading.Lock()

    def feed(self, chunk: bytes) -> None:
        with self.lock:
            self.total += len(chunk)
            take = min(len(chunk), self.limit // 2 - len(self.head))
            self.head.extend(chunk[:take])
            self.tail.extend(chunk[take:])
            del self.tail[:-((self.limit + 1) // 2)]

    def snapshot(self) -> dict:
        with self.lock:
            head, tail, total = bytes(self.head), bytes(self.tail), self.total
        truncated = total > self.limit
        separator = b"\n...[output truncated by ccb]...\n" if truncated else b""
        return {"text": (head + separator + tail).decode("utf-8", "replace"),
                "total_bytes": total, "retained_bytes": len(head) + len(tail),
                "truncated": truncated, "limit_bytes": self.limit}


@dataclass(frozen=True)
class ProcessRequest:
    argv: tuple[str, ...]
    cwd: Path
    env: dict[str, str] | None = None
    timeout: float = 120.0
    output_bytes: int = 16384
    producer: str = "process"
    terminate_grace: float = 0.35
    cleanup_timeout: float = 2.0

    def __post_init__(self):
        import math
        if not self.argv or any(not isinstance(x, str) or "\0" in x for x in self.argv):
            raise ValueError("argv must contain literal strings")
        for value in (self.timeout, self.terminate_grace, self.cleanup_timeout):
            if isinstance(value, bool) or not math.isfinite(value) or value <= 0:
                raise ValueError("process deadlines must be positive and finite")
        BoundedCapture(self.output_bytes)
        object.__setattr__(self, "argv", tuple(self.argv))
        object.__setattr__(self, "cwd", Path(self.cwd))
        if self.env is not None:
            object.__setattr__(self, "env", dict(self.env))


@dataclass(frozen=True)
class ProcessResult:
    returncode: int | None
    stdout: str
    stderr: str
    stopped: bool
    timed_out: bool
    elapsed: float
    output: dict
    cleanup: CleanupReport
    scope: "ProcessScope" = field(repr=False, compare=False)


class ProcessScope:
    def __init__(self, request: ProcessRequest, *, after_cleanup=None):
        self.request = request
        self.cancel_event = threading.Event()
        self.done = threading.Event()
        self.proc: subprocess.Popen | None = None
        self.pgid: int | None = None
        self._group_gone = False
        self._readers: list[threading.Thread] = []
        self._eof: dict[str, bool] = {"stdout": False, "stderr": False}
        self._captures = {label: BoundedCapture(request.output_bytes)
                          for label in self._eof}
        self._begun = False
        self._started = 0.0
        self._cleanup_started = 0.0
        self._cleaned_at: float | None = None
        self._issues: list[str] = []
        self._after_cleanup = after_cleanup
        self._finalized = after_cleanup is None
        self._finalize_attempted = False
        self._finalizer_failed = False
        self._interactive_lock = threading.Lock()
        self._close_started = False

    def cancel(self) -> None:
        self.cancel_event.set()
        if self._finalizer_failed and not self.done.is_set():
            self._finalizer_failed = False
            self._finalize_attempted = False

    def _group_exists(self) -> bool:
        if self._group_gone:
            return False
        if self.pgid is None:
            return self.proc is not None and self.proc.poll() is None
        try:
            os.killpg(self.pgid, 0)
            return True
        except ProcessLookupError:
            # Do not signal this numeric id again after its acquired scope ended.
            self._group_gone = True
            return False
        except OSError:
            return True  # Unverifiable is never reported as released.

    def _signal(self, sig: int) -> None:
        if self.proc is None or not self._group_exists():
            return
        try:
            if self.pgid is not None:
                os.killpg(self.pgid, sig)
            elif self.proc.poll() is None:
                self.proc.terminate() if sig == signal.SIGTERM else self.proc.kill()
        except ProcessLookupError:
            self._group_gone = True
        except OSError:
            if "signal_failed" not in self._issues:
                self._issues.append("signal_failed")

    def _drain(self, label: str, pipe, on_chunk) -> None:
        try:
            while True:
                chunk = os.read(pipe.fileno(), 8192)
                if not chunk:
                    self._eof[label] = True
                    break
                self._captures[label].feed(chunk)
                if on_chunk is not None:
                    try:
                        on_chunk(label, chunk)
                    except Exception:
                        pass  # Progress observers cannot poison process cleanup.
        except (OSError, ValueError):
            self._issues.append(label + "_read_failed")
        finally:
            try:
                pipe.close()
            except (OSError, ValueError):
                pass

    def cleanup_report(self) -> CleanupReport:
        proc = self.proc
        acquired = proc is not None
        direct_done = proc is None or proc.poll() is not None
        group_done = proc is None or not self._group_exists()
        return CleanupReport(
            producer=self.request.producer,
            scope="process-group" if os.name == "posix" else "direct-child",
            handles_released=(direct_done and group_done and (
                proc is None or proc.stdin is None or proc.stdin.closed)),
            pipes_drained=not acquired or all(self._eof.values()),
            threads_quiescent=all(not t.is_alive() for t in self._readers),
            worktree_released=self._finalized,
            acquired=acquired,
            elapsed_ms=(max(0.0, (self._cleaned_at or time.monotonic()) - self._cleanup_started) * 1000
                        if self._cleanup_started else 0.0),
            issues=tuple(self._issues),
            gaps=(("setsid-or-daemon-escape-not-contained",) if os.name == "posix"
                  else ("descendants-not-contained",)))

    def _wait_cleanup(self, deadline: float | None) -> bool:
        while True:
            report = self.cleanup_report()
            if (not self._finalize_attempted and not self._finalized
                    and replace(report, worktree_released=True).released):
                self._finalize_attempted = True
                try:
                    self._after_cleanup()
                    self._finalized = True
                except Exception:
                    self._finalizer_failed = True
                    self._issues.append("resource_finalizer_failed")
                report = self.cleanup_report()
            if report.released:
                if self._cleaned_at is None:
                    self._cleaned_at = time.monotonic()
                self.done.set()
                return True
            if deadline is not None and time.monotonic() >= deadline:
                return False
            # Only the reader owns and closes its pipe. Closing it here could
            # block on a buffered read held by an escaped descendant.
            time.sleep(.015)

    def _spawn(self, *, stdin, on_chunk=None) -> None:
        self.proc = subprocess.Popen(
            self.request.argv, cwd=str(self.request.cwd), env=self.request.env,
            stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            close_fds=True, bufsize=0, start_new_session=(os.name == "posix"))
        self.pgid = self.proc.pid if os.name == "posix" else None
        for label in self._eof:
            thread = threading.Thread(
                target=self._drain,
                args=(label, getattr(self.proc, label), on_chunk),
                name="ccb-process-" + label, daemon=True)
            self._readers.append(thread)
            thread.start()

    def _cleanup(self) -> None:
        self._cleanup_started = time.monotonic()
        # End the acquired scope even when the root already exited normally.
        self._signal(signal.SIGTERM)
        self._close_input()
        if not self._wait_cleanup(time.monotonic() + self.request.terminate_grace):
            self._signal(signal.SIGKILL)
            if not self._wait_cleanup(time.monotonic() + self.request.cleanup_timeout):
                threading.Thread(
                    target=self._wait_cleanup, args=(None,),
                    name="ccb-process-cleanup", daemon=True).start()

    def _close_input(self):
        if self.proc is not None and self.proc.stdin is not None:
            try:
                self.proc.stdin.close()
            except (OSError, ValueError):
                if "stdin_close_failed" not in self._issues:
                    self._issues.append("stdin_close_failed")

    def start_interactive(self, *, on_chunk=None) -> subprocess.Popen:
        """Acquire a stdio service; this scope remains the sole pipe reader.

        A protocol adapter consumes bounded callback messages and owns stdin.
        It must call close_interactive at disposal, including initialization
        failure. Cancellation of a call does not transfer service ownership.
        """
        with self._interactive_lock:
            if self._begun or self._close_started:
                raise RuntimeError("a process scope is single-use")
            self._begun = True
            self._started = time.monotonic()
            if self.cancel_event.is_set():
                raise RuntimeError("service cancelled before spawn")
            self._spawn(stdin=subprocess.PIPE, on_chunk=on_chunk)
            return self.proc

    def close_interactive(self) -> CleanupReport:
        self.cancel()
        with self._interactive_lock:
            if not self._close_started:
                self._close_started = True
                self._cleanup()
            elif not self.done.is_set():
                self._close_input()
                self._signal(signal.SIGKILL)
        return self.cleanup_report()

    def run(self, *, should_stop: Callable[[], bool] | None = None,
            on_chunk: Callable[[str, bytes], None] | None = None,
            on_tick: Callable[[float], None] | None = None) -> ProcessResult:
        if self._begun:
            raise RuntimeError("a process scope is single-use")
        self._begun = True
        self._started = time.monotonic()
        stopped = timed_out = False

        def stopping():
            return self.cancel_event.is_set() or bool(should_stop and should_stop())

        try:
            stopped = stopping()
            if not stopped:
                self._spawn(stdin=subprocess.DEVNULL, on_chunk=on_chunk)
                while self.proc.poll() is None:
                    elapsed = time.monotonic() - self._started
                    stopped = stopping()
                    timed_out = elapsed >= self.request.timeout
                    if stopped or timed_out:
                        break
                    if on_tick is not None:
                        on_tick(elapsed)
                    time.sleep(.02)
                stopped = stopping()
        finally:
            self._cleanup()
        captures = {label: cap.snapshot() for label, cap in self._captures.items()}
        return ProcessResult(
            returncode=self.proc.returncode if self.proc else None,
            stdout=captures["stdout"]["text"], stderr=captures["stderr"]["text"],
            stopped=stopped, timed_out=timed_out,
            elapsed=time.monotonic() - self._started,
            output={label: {k: v for k, v in data.items() if k != "text"}
                    for label, data in captures.items()},
            cleanup=self.cleanup_report(), scope=self)


def run_process(request: ProcessRequest, *, after_cleanup=None, **kwargs) -> ProcessResult:
    from .manager import ResourceLease, child_job
    scope = ProcessScope(request, after_cleanup=after_cleanup)
    try:
        with child_job(request.producer) as handle:
            if handle is not None:
                handle.attach(ResourceLease(request.producer, scope.cleanup_report, scope.cancel))
                if handle.cancelled:
                    scope.cancel()
            result = scope.run(**kwargs)
            if handle is not None and result.stopped and not handle.cancelled:
                handle.manager.cancel(handle.owner, handle.id)
            if handle is not None and (result.timed_out or result.returncode not in (0, None)):
                handle.finish(error=RuntimeError(
                    "process_timeout" if result.timed_out else "process_exit_failed"))
            return result
    finally:
        if not scope._begun:
            scope._wait_cleanup(time.monotonic() + request.cleanup_timeout)
