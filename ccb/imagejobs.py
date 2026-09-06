"""Process-local FIFO scheduling for long-running image work.

The image runners in :mod:`ccb.imagegen` are intentionally synchronous.  This
module adds identity, queuing, progress, cancellation and bounded history around
those runners without teaching the scheduler anything about MLX or subprocesses.

``ImageRunner`` is the integration boundary.  A runner receives its own cancel
event and a structured progress callback, then returns the same ``(path, error)``
pair as ``imagegen.generate``/``imagegen.edit``::

    def runner(cancel_event, progress):
        return imagegen.generate(
            cfg,
            prompt,
            should_stop=cancel_event.is_set,
            on_progress=progress,
        )

Only one runner is invoked at a time in a process.  Public snapshots are frozen
copies; runner closures, callbacks and synchronization primitives never leak
into them.
"""

from __future__ import annotations

import re
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Protocol


QUEUED = "queued"
RUNNING = "running"
STOPPING = "stopping"
CLEANUP_FAILED = "cleanup_failed"
SUCCEEDED = "succeeded"
FAILED = "failed"
CANCELLED = "cancelled"
TERMINAL_STATES = frozenset({SUCCEEDED, FAILED, CANCELLED})

DEFAULT_HISTORY_LIMIT = 100
PROMPT_SUMMARY_LIMIT = 160
USER_STOPPED_ERROR = "已由使用者停止"
_PNG_HEADER = b"\x89PNG\r\n\x1a\n"
_PNG_END = b"\x00\x00\x00\x00IEND\xaeB\x60\x82"

_ALLOWED_TRANSITIONS = {
    QUEUED: frozenset({RUNNING, CANCELLED}),
    RUNNING: frozenset({STOPPING, CLEANUP_FAILED, SUCCEEDED, FAILED, CANCELLED}),
    STOPPING: frozenset({CLEANUP_FAILED, SUCCEEDED, FAILED, CANCELLED}),
    CLEANUP_FAILED: frozenset({STOPPING, SUCCEEDED, FAILED, CANCELLED}),
    SUCCEEDED: frozenset(),
    FAILED: frozenset(),
    CANCELLED: frozenset(),
}


class ProgressCallback(Protocol):
    """Structured progress reported by an image runner."""

    def __call__(self, step: int | None, total: int | None,
                 elapsed: float) -> None: ...

    def preview(self, path: Path | str, step: int, total: int | None,
                elapsed: float) -> None: ...


class ImageRunner(Protocol):
    """Synchronous work executed by the manager's sole worker thread."""

    def __call__(
        self,
        cancel_event: threading.Event,
        on_progress: ProgressCallback,
    ) -> tuple[Path | str | None, str | None]: ...


UpdateCallback = Callable[["ImageJobSnapshot"], None]


@dataclass(frozen=True)
class ImageJobSnapshot:
    """Immutable, JSON-friendly public view of an image job.

    ``queue_position`` is ``0`` while running, one-based while queued and
    ``None`` after the job becomes terminal.  ``elapsed`` measures runner time,
    not time spent waiting in the queue.
    """

    id: str
    mode: str
    prompt_summary: str
    source_count: int
    state: str
    queue_position: int | None
    submitted_at: float
    started_at: float | None
    finished_at: float | None
    updated_at: float
    elapsed: float
    step: int | None
    total: int | None
    output: str | None
    error: str | None
    cancel_requested: bool
    # Defaults keep direct snapshot fixtures/backwards integrations source-
    # compatible; manager-created snapshots always fill these explicitly.
    preview_path: str | None = None
    preview_step: int | None = None
    preview_total: int | None = None
    preview_seq: int = 0

    def as_dict(self) -> dict:
        """Return a plain mapping suitable for JSON/SSE responses."""
        return {
            "id": self.id,
            "mode": self.mode,
            "prompt_summary": self.prompt_summary,
            "source_count": self.source_count,
            "state": self.state,
            "queue_position": self.queue_position,
            "submitted_at": self.submitted_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "updated_at": self.updated_at,
            "elapsed": self.elapsed,
            "step": self.step,
            "total": self.total,
            # Absolute runner paths stay process-private.  Web/TUI consumers get
            # path-free metadata and retrieve by opaque job id + revision.
            "preview_available": bool(self.preview_path),
            "preview_step": self.preview_step,
            "preview_total": self.preview_total,
            "preview_seq": self.preview_seq,
            # Final delivery is performed by the trusted controller using the
            # private snapshot. Browser JSON/SSE only needs availability and
            # must not learn an absolute runner output path.
            "output_available": bool(self.output),
            "error": self.error,
            "cancel_requested": self.cancel_requested,
        }


@dataclass
class ImageJob:
    """Mutable private record; callers receive manager-created snapshots only."""

    id: str
    mode: str
    prompt_summary: str
    source_count: int
    runner: ImageRunner | None = field(repr=False)
    on_update: UpdateCallback | None = field(default=None, repr=False)
    state: str = QUEUED
    submitted_at: float = 0.0
    started_at: float | None = None
    finished_at: float | None = None
    updated_at: float = 0.0
    reported_elapsed: float = 0.0
    step: int | None = None
    total: int | None = None
    preview_path: str | None = None
    preview_step: int | None = None
    preview_total: int | None = None
    preview_seq: int = 0
    output: str | None = None
    error: str | None = None
    cancel_requested: bool = False
    cancel_reason: str = USER_STOPPED_ERROR
    cancel_event: threading.Event = field(default_factory=threading.Event,
                                          repr=False)
    done_event: threading.Event = field(default_factory=threading.Event,
                                        repr=False)
    # submit() publishes the initial queued callback before allowing the worker
    # to start.  This keeps one subscriber's lifecycle causally ordered.
    announced: bool = field(default=False, repr=False)
    runtime_adapter: object | None = field(default=None, repr=False)


class _JobReporter:
    """Backwards-compatible callable progress channel with optional previews."""

    def __init__(self, manager: "ImageJobManager", job_id: str):
        self._manager = manager
        self._job_id = job_id

    def __call__(self, step: int | None = None, total: int | None = None,
                 elapsed: float = 0.0) -> None:
        self._manager._report_progress(
            self._job_id, step=step, total=total, elapsed=elapsed)

    def preview(self, path: Path | str, step: int, total: int | None = None,
                elapsed: float = 0.0) -> None:
        self._manager._report_preview(
            self._job_id, path=path, step=step, total=total, elapsed=elapsed)


class ImageJobManager:
    """A process-local, single-worker FIFO image scheduler.

    Active jobs are always retained.  At most ``history_limit`` terminal jobs
    are retained, and :meth:`list` returns newest submissions first by default.
    """

    def __init__(self, *, history_limit: int = DEFAULT_HISTORY_LIMIT,
                 on_update: UpdateCallback | None = None):
        try:
            limit = int(history_limit)
        except (TypeError, ValueError) as exc:
            raise ValueError("history_limit 必須是正整數") from exc
        if limit < 1:
            raise ValueError("history_limit 必須至少為 1")

        self.history_limit = limit
        self._on_update = on_update
        self._lock = threading.RLock()
        self._condition = threading.Condition(self._lock)
        self._jobs: dict[str, ImageJob] = {}
        self._queue: deque[str] = deque()
        self._terminal_order: deque[str] = deque()
        self._closed = False
        self._worker = threading.Thread(
            target=self._worker_loop,
            name="ccb-image-job-worker",
            daemon=True,
        )
        self._worker.start()

    @property
    def closed(self) -> bool:
        with self._lock:
            return self._closed

    @property
    def terminated(self) -> bool:
        """單一 worker 是否已真正離開（與「不再接件」分開）。"""
        return not self._worker.is_alive()

    def submit(self, *, mode: str, prompt: str, source_count: int = 0,
               runner: ImageRunner,
               on_update: UpdateCallback | None = None,
               job_manager=None, job_owner=None) -> ImageJobSnapshot:
        """Queue one image runner and return its initial frozen snapshot."""
        normalized_mode = str(mode or "").strip().lower()
        if normalized_mode not in {"generate", "edit", "fill"}:
            raise ValueError("mode 必須是 generate、edit 或 fill")
        if not callable(runner):
            raise TypeError("runner 必須可呼叫")
        try:
            sources = int(source_count)
        except (TypeError, ValueError) as exc:
            raise ValueError("source_count 必須是非負整數") from exc
        if sources < 0:
            raise ValueError("source_count 必須是非負整數")

        now = time.time()
        job = ImageJob(
            id=self._new_id(),
            mode=normalized_mode,
            prompt_summary=_summarize_prompt(prompt),
            source_count=sources,
            runner=runner,
            on_update=on_update,
            submitted_at=now,
            updated_at=now,
        )
        from .jobs.adapters.images import ImageAdapter
        job.runtime_adapter = ImageAdapter(self, job.id, job_manager, job_owner)
        try:
            with self._condition:
                if self._closed:
                    raise RuntimeError("圖片工作管理器已關閉")
                self._jobs[job.id] = job
                self._queue.append(job.id)
                snapshot = self._snapshot_locked(job)
        except Exception:
            job.runtime_adapter.announced.set()
            job.runtime_adapter.cancel()
            raise

        # Deliver queued before the worker may deliver running.  Callback
        # failures are swallowed by _notify and cannot poison the queue.
        self._notify(job, snapshot)
        job.runtime_adapter.announced.set()
        with self._condition:
            job.announced = True
            self._condition.notify_all()
        return snapshot

    def get(self, job_id: str) -> ImageJobSnapshot | None:
        """Return the latest snapshot, or ``None`` for an unknown/pruned id."""
        with self._lock:
            job = self._jobs.get(str(job_id))
            return self._snapshot_locked(job) if job is not None else None

    def list(self, *, include_terminal: bool = True,
             newest_first: bool = True) -> list[ImageJobSnapshot]:
        """List active plus recent jobs; newest submissions come first.

        Set ``newest_first=False`` for submission/FIFO order.  Terminal history
        is capped by ``history_limit`` while active jobs are never evicted.
        """
        with self._lock:
            jobs = [job for job in self._jobs.values()
                    if include_terminal or job.state not in TERMINAL_STATES]
            # dict preserves insertion order, which is a stronger ordering
            # guarantee than wall-clock timestamps with finite resolution.
            if newest_first:
                jobs.reverse()
            return [self._snapshot_locked(job) for job in jobs]

    def list_jobs(self, *, include_terminal: bool = True,
                  newest_first: bool = True) -> list[ImageJobSnapshot]:
        """Readable alias for :meth:`list`."""
        return self.list(include_terminal=include_terminal,
                         newest_first=newest_first)

    def wait(self, job_id: str,
             timeout: float | None = None) -> ImageJobSnapshot | None:
        """Wait up to ``timeout`` and return the then-current snapshot.

        With no timeout this returns only after the job is terminal.  On a
        timeout the queued/running snapshot is returned so callers can show
        progress without a second lookup.  Unknown/pruned ids return ``None``.
        """
        with self._lock:
            job = self._jobs.get(str(job_id))
            if job is None:
                return None
            done = job.done_event
        wait_for = None if timeout is None else max(0.0, float(timeout))
        done.wait(wait_for)
        return self.get(job_id)

    def cancel(self, job_id: str, *, reason: str = USER_STOPPED_ERROR) -> bool:
        """Cancel exactly one queued/running job.

        Queued jobs become terminal immediately and never invoke their runner.
        Running jobs expose ``cancel_requested=True`` immediately but only
        become ``cancelled`` after their runner returns (and therefore after its
        subprocess cleanup).  Unknown, terminal and already-cancelling ids are
        clear no-ops and return ``False``.
        """
        with self._lock:
            entry = self._jobs.get(str(job_id))
            adapter = entry.runtime_adapter if entry is not None else None
        if adapter is not None and adapter.cancel():
            return True
        notifications: list[tuple[ImageJob, ImageJobSnapshot]] = []
        terminal_jobs: list[ImageJob] = []
        with self._condition:
            job = self._jobs.get(str(job_id))
            if (job is None or job.state in TERMINAL_STATES
                    or job.cancel_requested):
                return False
            job.cancel_requested = True
            job.cancel_reason = str(reason or USER_STOPPED_ERROR)
            job.cancel_event.set()
            job.updated_at = time.time()
            if job.state == QUEUED:
                snapshot = self._transition_locked(
                    job, CANCELLED, error=job.cancel_reason)
                notifications.append((job, snapshot))
                terminal_jobs.append(job)
                # Removing one logical queue entry shifts every later queued
                # position even though the deque entry is lazily skipped.
                notifications.extend(self._queued_notifications_locked())
            else:
                notifications.append((job, self._snapshot_locked(job)))
            self._condition.notify_all()

        self._notify_many(notifications)
        self._drop_terminal_callbacks(terminal_jobs)
        return True

    def shutdown(self, timeout: float = 10.0) -> bool:
        """Stop accepting work, cancel non-terminal jobs and bounded-join.

        Returns whether the worker exited before ``timeout``.  A cooperative
        image runner observes its cancel event, performs subprocess cleanup and
        then lets the manager publish ``cancelled``.  A non-cooperative runner
        is never falsely declared terminal merely because the join timed out.
        """
        notifications: list[tuple[ImageJob, ImageJobSnapshot]] = []
        terminal_jobs: list[ImageJob] = []
        with self._condition:
            self._closed = True
            for job in list(self._jobs.values()):
                if job.state in TERMINAL_STATES:
                    continue
                if not job.cancel_requested:
                    job.cancel_requested = True
                    job.cancel_reason = "程式關閉，圖片工作已取消"
                    job.cancel_event.set()
                    job.updated_at = time.time()
                if job.state == QUEUED:
                    snapshot = self._transition_locked(
                        job, CANCELLED, error=job.cancel_reason)
                    notifications.append((job, snapshot))
                    terminal_jobs.append(job)
                else:
                    notifications.append((job, self._snapshot_locked(job)))
            self._condition.notify_all()

        self._notify_many(notifications)
        self._drop_terminal_callbacks(terminal_jobs)
        for entry in list(self._jobs.values()):
            if entry.runtime_adapter is not None:
                entry.runtime_adapter.cancel()
        if threading.current_thread() is self._worker:
            return False
        self._worker.join(max(0.0, float(timeout)))
        return not self._worker.is_alive()

    def _new_id(self) -> str:
        while True:
            candidate = f"img-{uuid.uuid4().hex[:12]}"
            with self._lock:
                if candidate not in self._jobs:
                    return candidate

    def _worker_loop(self) -> None:
        while True:
            notifications: list[tuple[ImageJob, ImageJobSnapshot]] = []
            with self._condition:
                job: ImageJob | None = None
                while job is None:
                    if not self._queue:
                        if self._closed:
                            return
                        self._condition.wait()
                        continue
                    candidate = self._jobs.get(self._queue[0])
                    if candidate is not None and not candidate.announced:
                        self._condition.wait()
                        continue
                    self._queue.popleft()
                    if candidate is None or candidate.state != QUEUED:
                        continue
                    job = candidate

                running = self._transition_locked(job, RUNNING)
                notifications.append((job, running))
                # A queued job moved to running: every later position shifts.
                notifications.extend(self._queued_notifications_locked())
                runner = job.runner

            self._notify_many(notifications)
            if runner is None:  # Defensive: a queued job must retain its runner.
                output, error = None, "圖片工作沒有可執行的 runner"
            else:
                progress = self._progress_callback(job.id)
                try:
                    def pending(state):
                        with self._condition:
                            if job.state == state or job.state in TERMINAL_STATES:
                                return
                            update = self._transition_locked(job, state)
                        self._notify(job, update)
                    output, error = job.runtime_adapter.run(
                        runner, job.cancel_event, progress, pending)
                except Exception as exc:  # noqa: BLE001 — runner is a boundary
                    output = None
                    error = f"圖片工作執行器發生例外：{type(exc).__name__}: {exc}"

            with self._condition:
                terminal = self._finish_runner_locked(job, output, error)
                self._condition.notify_all()
            self._notify(job, terminal)
            self._drop_terminal_callbacks([job])

    def _finish_runner_locked(
        self,
        job: ImageJob,
        output: Path | str | None,
        error: str | None,
    ) -> ImageJobSnapshot:
        if job.state in TERMINAL_STATES:
            return self._snapshot_locked(job)

        clean_error = str(error).strip() if error is not None else None
        if job.cancel_requested or clean_error == USER_STOPPED_ERROR:
            reason = (job.cancel_reason if job.cancel_requested
                      else USER_STOPPED_ERROR)
            return self._transition_locked(job, CANCELLED, error=reason)
        if clean_error:
            return self._transition_locked(job, FAILED, error=clean_error)
        if output is None:
            return self._transition_locked(
                job, FAILED,
                error="圖片工作執行器沒有回傳輸出檔")

        try:
            path = Path(output).expanduser()
            exists = path.is_file()
        except (OSError, TypeError, ValueError) as exc:
            return self._transition_locked(
                job, FAILED, error=f"圖片工作輸出路徑無效：{exc}")
        if not exists:
            return self._transition_locked(
                job, FAILED, error=f"圖片工作完成但找不到輸出檔：{path}")
        return self._transition_locked(job, SUCCEEDED, output=str(path))

    def _progress_callback(self, job_id: str) -> ProgressCallback:
        return _JobReporter(self, job_id)

    def _report_progress(self, job_id: str, *, step=None, total=None,
                         elapsed=0.0) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.state != RUNNING:
                return

            changed = False
            next_step = _non_negative_int(step)
            if next_step is not None and (
                    job.step is None or next_step > job.step):
                job.step = next_step
                changed = True
            next_total = _positive_int(total)
            if next_total is not None and (
                    job.total is None or next_total > job.total):
                job.total = next_total
                changed = True
            if job.step is not None and job.total is not None \
                    and job.total < job.step:
                job.total = job.step
                changed = True
            next_elapsed = _elapsed_value(elapsed, job.reported_elapsed)
            if next_elapsed > job.reported_elapsed:
                job.reported_elapsed = next_elapsed
                changed = True
            if not changed:
                return
            job.updated_at = time.time()
            snapshot = self._snapshot_locked(job)
        if job.runtime_adapter is not None and job.runtime_adapter.handle is not None:
            job.runtime_adapter.handle.progress(snapshot.step, snapshot.total)
        self._notify(job, snapshot)

    def _report_preview(self, job_id: str, *, path, step, total=None,
                        elapsed=0.0) -> None:
        """Publish one verified, strictly newer PNG preview for a running job."""
        next_step = _non_negative_int(step)
        if next_step is None:
            return
        try:
            candidate = Path(path).expanduser().resolve()
            valid = _complete_png(candidate)
        except (OSError, TypeError, ValueError):
            return
        if not valid:
            return
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.state != RUNNING or job.cancel_requested:
                return
            if job.preview_step is not None and next_step <= job.preview_step:
                return
            next_total = _positive_int(total)
            if next_total is not None and next_total < next_step:
                next_total = next_step
            job.preview_path = str(candidate)
            job.preview_step = next_step
            if next_total is not None and (
                    job.preview_total is None or next_total > job.preview_total):
                job.preview_total = next_total
            job.preview_seq += 1
            next_elapsed = _elapsed_value(elapsed, job.reported_elapsed)
            if next_elapsed > job.reported_elapsed:
                job.reported_elapsed = next_elapsed
            job.updated_at = time.time()
            snapshot = self._snapshot_locked(job)
        self._notify(job, snapshot)

    def _transition_locked(self, job: ImageJob, state: str, *,
                           output: str | None = None,
                           error: str | None = None) -> ImageJobSnapshot:
        if state not in _ALLOWED_TRANSITIONS.get(job.state, frozenset()):
            raise RuntimeError(f"非法圖片工作狀態轉移：{job.state} → {state}")
        now = time.time()
        job.state = state
        job.updated_at = now
        if state == RUNNING:
            job.started_at = now
        if state in TERMINAL_STATES:
            job.finished_at = now
            job.output = output
            job.error = error
            job.runner = None       # Do not retain heavyweight closures in history.
            job.done_event.set()
            self._terminal_order.append(job.id)
            self._prune_history_locked()
        return self._snapshot_locked(job)

    def _snapshot_locked(self, job: ImageJob) -> ImageJobSnapshot:
        elapsed = job.reported_elapsed
        if job.started_at is not None:
            end = job.finished_at if job.finished_at is not None else time.time()
            elapsed = max(elapsed, max(0.0, end - job.started_at))
        return ImageJobSnapshot(
            id=job.id,
            mode=job.mode,
            prompt_summary=job.prompt_summary,
            source_count=job.source_count,
            state=job.state,
            queue_position=self._queue_position_locked(job),
            submitted_at=job.submitted_at,
            started_at=job.started_at,
            finished_at=job.finished_at,
            updated_at=job.updated_at,
            elapsed=elapsed,
            step=job.step,
            total=job.total,
            preview_path=job.preview_path,
            preview_step=job.preview_step,
            preview_total=job.preview_total,
            preview_seq=job.preview_seq,
            output=job.output,
            error=job.error,
            cancel_requested=job.cancel_requested,
        )

    def _queue_position_locked(self, job: ImageJob) -> int | None:
        if job.state in {RUNNING, STOPPING, CLEANUP_FAILED}:
            return 0
        if job.state != QUEUED:
            return None
        position = 0
        for queued_id in self._queue:
            queued = self._jobs.get(queued_id)
            if queued is None or queued.state != QUEUED:
                continue
            position += 1
            if queued.id == job.id:
                return position
        return None

    def _queued_notifications_locked(
        self,
    ) -> list[tuple[ImageJob, ImageJobSnapshot]]:
        notifications = []
        seen: set[str] = set()
        for job_id in self._queue:
            if job_id in seen:
                continue
            seen.add(job_id)
            job = self._jobs.get(job_id)
            if job is not None and job.state == QUEUED:
                notifications.append((job, self._snapshot_locked(job)))
        return notifications

    def _prune_history_locked(self) -> None:
        while len(self._terminal_order) > self.history_limit:
            old_id = self._terminal_order.popleft()
            old = self._jobs.get(old_id)
            if old is not None and old.state in TERMINAL_STATES:
                self._jobs.pop(old_id, None)

    def _notify_many(
        self,
        notifications: list[tuple[ImageJob, ImageJobSnapshot]],
    ) -> None:
        for job, snapshot in notifications:
            self._notify(job, snapshot)

    def _notify(self, job: ImageJob, snapshot: ImageJobSnapshot) -> None:
        callbacks = [self._on_update, job.on_update]
        seen: set[int] = set()
        for callback in callbacks:
            if callback is None or id(callback) in seen:
                continue
            seen.add(id(callback))
            try:
                callback(snapshot)
            except Exception:  # noqa: BLE001 — observers never own job outcome
                pass

    def _drop_terminal_callbacks(self, jobs: list[ImageJob]) -> None:
        with self._lock:
            for job in jobs:
                if job.state in TERMINAL_STATES:
                    job.on_update = None


def _summarize_prompt(prompt: str) -> str:
    text = re.sub(r"\s+", " ", str(prompt or "")).strip()
    if len(text) <= PROMPT_SUMMARY_LIMIT:
        return text
    return text[:PROMPT_SUMMARY_LIMIT - 1].rstrip() + "…"


def _non_negative_int(value) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = int(value)
    except (TypeError, ValueError):
        return None
    return result if result >= 0 else None


def _positive_int(value) -> int | None:
    result = _non_negative_int(value)
    return result if result is not None and result > 0 else None


def _elapsed_value(value, fallback: float) -> float:
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        return fallback


def _complete_png(path: Path) -> bool:
    """Cheaply reject bogus/partial preview callbacks at the manager boundary."""
    try:
        if path.is_symlink() or not path.is_file() or path.suffix.lower() != ".png":
            return False
        stat = path.stat()
        if stat.st_size < len(_PNG_HEADER) + len(_PNG_END):
            return False
        with path.open("rb") as handle:
            if handle.read(len(_PNG_HEADER)) != _PNG_HEADER:
                return False
            handle.seek(-len(_PNG_END), 2)
            return handle.read(len(_PNG_END)) == _PNG_END
    except (OSError, ValueError):
        return False


_default_lock = threading.Lock()
_default_instance: ImageJobManager | None = None


def default_manager() -> ImageJobManager:
    """Lazily return the one image manager shared by this process."""
    global _default_instance
    with _default_lock:
        if _default_instance is None:
            _default_instance = ImageJobManager()
        elif _default_instance.closed:
            # shutdown(timeout) 可能遇到不合作的 runner 而逾時。舊 worker
            # 還活著時若新開 manager，就會同時跑兩個 MLX 推論，
            # 直接破壞 process-global concurrency=1 的核心保證。
            if not _default_instance.terminated:
                raise RuntimeError("圖片工作管理器正在關閉，舊 runner 尚未結束")
            _default_instance = ImageJobManager()
        return _default_instance


def control_manager() -> ImageJobManager:
    """Read/cancel the existing coordinator while it is draining shutdown."""
    with _default_lock:
        instance = _default_instance
    return instance if instance is not None else default_manager()


def shutdown_default_manager(*, timeout: float = 10.0) -> bool:
    """關閉已建立的 process-global manager，但不為了關機新開 worker。

    保留 closed instance 作為可觀測的終態；若同一 Python 行程之後又需要
    圖片工作，:func:`default_manager` 會 lazy 建立全新 manager。
    """
    with _default_lock:
        manager = _default_instance
    if manager is None:
        return True
    return manager.shutdown(timeout=timeout)


def reset_default_manager_for_tests(
    replacement: ImageJobManager | None = None,
    *,
    timeout: float = 2.0,
) -> None:
    """Replace/reset the process singleton; intended for deterministic tests."""
    global _default_instance
    with _default_lock:
        previous = _default_instance
        _default_instance = replacement
    if previous is not None and previous is not replacement:
        previous.shutdown(timeout=timeout)


# Keep a private spelling for tests/integrations that prefer an explicit marker.
_reset_default_manager_for_tests = reset_default_manager_for_tests
