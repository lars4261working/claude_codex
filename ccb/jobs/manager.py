"""Owner-scoped jobs with nonblocking cancellation and verified settlement."""

from __future__ import annotations

import contextvars
import hashlib
import threading
import time
import uuid
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable

from .journal import Journal, Receipt
from .records import (CleanupReport, JobOwner, JobRecord, JobState as State,
                      ResourceState as Resource, TERMINAL)

_CURRENT = contextvars.ContextVar("ccb_current_job", default=None)
MODES = frozenset({"legacy", "observe", "enforce"})


class JobError(RuntimeError):
    pass


@dataclass(frozen=True)
class ResourceLease:
    """Trusted adapter probes only its own acquired handles; never global state."""
    name: str
    report: Callable[[], CleanupReport]
    cancel: Callable[[], None] = lambda: None


@dataclass
class _Job:
    record: JobRecord
    runner: Callable | None = None
    token: threading.Event = field(default_factory=threading.Event)
    done: threading.Event = field(default_factory=threading.Event)
    ready: bool = False
    body_done: bool = False
    thread: threading.Thread | None = None
    cancel_threads: list[threading.Thread] = field(default_factory=list)
    cancel_pending: int = 0
    body_finished_at: float | None = None
    leases: list[ResourceLease] = field(default_factory=list)
    value: object = None
    error: BaseException | None = None
    desired: State = State.SUCCEEDED


class JobHandle:
    def __init__(self, manager: "JobManager", job: _Job):
        self.manager, self._job = manager, job
        self.id, self.owner = job.record.id, job.record.owner

    @property
    def cancelled(self) -> bool:
        return self._job.token.is_set()

    @property
    def value(self):
        if not self._job.done.is_set():
            raise JobError("result is not settled")
        if self._job.error:
            raise self._job.error
        return self._job.value

    def attach(self, lease: ResourceLease) -> None:
        callbacks = []
        with self.manager._lock:
            if self._job.body_done or self._job.record.state in TERMINAL:
                raise JobError("resources must register before the producer returns")
            self._job.leases.append(lease)
            self.manager._change(self._job, resource=Resource.HELD)
            if self.cancelled:
                callbacks.append(self.manager._cancel_thread(self._job, [lease.cancel]))
        for callback in callbacks:
            self.manager._start_callback(callback)

    def progress(self, step: int | None, total: int | None = None) -> None:
        for number in (step, total):
            if number is not None and (type(number) is not int or number < 0):
                raise ValueError("progress counts must be nonnegative integers")
        with self.manager._lock:
            record = self._job.record
            if record.state != State.RUNNING or record.progress == (step, total):
                return
            updates = {"progress": (step, total)}
            if step is not None and (record.progress[0] is None or step > record.progress[0]):
                updates["last_progress_at"] = time.time()
            self.manager._change(self._job, **updates)

    def correlate(self, **identifiers: str) -> None:
        allowed = {"trace_id", "turn_id", "call_id", "span_id", "assignment_id",
                   "registration_id", "source_id", "policy_digest", "sandbox_backend"}
        if set(identifiers) - allowed:
            raise ValueError("unknown correlation field")
        safe = {}
        for key, value in identifiers.items():
            if value is None:
                continue
            text = str(value)
            safe[key] = (text if 0 < len(text) <= 128 and all(
                c.isascii() and (c.isalnum() or c in "_.:-") for c in text)
                else "sha256:" + hashlib.sha256(text.encode()).hexdigest())
        with self.manager._lock:
            if self._job.record.state not in TERMINAL:
                combined = {**dict(self._job.record.correlation), **safe}
                self.manager._change(self._job, correlation=tuple(sorted(combined.items())))

    def children_ready(self) -> bool:
        with self.manager._lock:
            return all(child.done.is_set() for child in self.manager._jobs.values()
                       if child.record.parent_id == self.id)

    def cancellation_quiescent(self) -> bool:
        with self.manager._lock:
            return self._job.cancel_pending == 0 and all(
                not thread.is_alive() for thread in self._job.cancel_threads)

    def finish(self, value=None, *, error: BaseException | None = None) -> None:
        with self.manager._lock:
            if self._job.body_done:
                return
            self._job.value, self._job.error = value, error
            self._job.desired = State.FAILED if error else State.SUCCEEDED
            self._job.body_done = True
            self._job.body_finished_at = time.monotonic()
            if self._job.record.state not in TERMINAL:
                self.manager._change(self._job, resource=Resource.RELEASING)

    def wait(self, timeout: float | None = None) -> JobRecord | None:
        return self.manager.wait(self.owner, self.id, timeout)

    def resources_ready(self, *, exclude=(), include_callbacks=True) -> bool:
        with self.manager._lock:
            leases = tuple(lease for lease in self._job.leases if lease.name not in exclude)
            children = [c for c in self.manager._jobs.values()
                        if c.record.parent_id == self.id]
            callbacks_done = (not include_callbacks or (
                self._job.cancel_pending == 0 and all(
                    not t.is_alive() for t in self._job.cancel_threads)))
        try:
            return (callbacks_done and all(c.done.is_set() for c in children)
                    and all(lease.report().released for lease in leases))
        except Exception:
            return False

    def cleanup_pending(self) -> None:
        with self.manager._lock:
            if self._job.record.state not in TERMINAL | {State.CLEANUP_FAILED}:
                self.manager._change(self._job, state=State.CLEANUP_FAILED,
                                     resource=Resource.RELEASING)

    @contextmanager
    def activate(self):
        token = _CURRENT.set(self)
        try:
            yield self
        finally:
            _CURRENT.reset(token)


def current_job() -> JobHandle | None:
    return _CURRENT.get()


class JobManager:
    def __init__(self, workspace: Path, *, mode="legacy", directory: Path | None = None,
                 lanes: dict[str, int] | None = None, history_limit=100,
                 event_limit=256, cleanup_deadline=2.0):
        if mode not in MODES:
            raise ValueError("job_runtime_mode must be legacy, observe or enforce")
        self._mode = mode
        self.runtime = uuid.uuid4().hex
        self.workspace = hashlib.sha256(str(Path(workspace).resolve()).encode()).hexdigest()
        self._key = uuid.uuid4().hex
        self._lock = threading.RLock()
        self._jobs: dict[str, _Job] = {}
        self._public: dict[str, JobRecord] = {}
        self._pending = deque()
        self._events = deque(maxlen=max(8, event_limit))
        self._journal_events = deque(maxlen=max(8, event_limit))
        self._seq = self._watermark = 0
        self._closed = False
        self._history_limit = max(1, history_limit)
        self._cleanup_deadline = cleanup_deadline
        self._lanes = dict(lanes or {"image": 1, "worker": 2, "external": 1})
        if any(type(n) is not int or n < 1 for n in self._lanes.values()):
            raise ValueError("lane capacity must be a positive integer")
        self._journal = Journal(directory, self.runtime) if directory is not None else None
        self.history, self.rejected_journals = (
            Journal.recover(directory, self.workspace) if directory is not None else ([], 0))
        self._wake = threading.Event()
        self._dispatcher = threading.Thread(target=self._dispatch,
                                             name="ccb-job-runtime", daemon=True)
        self._dispatcher.start()

    @property
    def mode(self):
        return self._mode  # Startup snapshot; there is no live setter.

    def owner(self, conversation: str, turn: str | None = None) -> JobOwner:
        if not conversation or len(conversation) > 128 or (turn and len(turn) > 128):
            raise ValueError("invalid host owner identity")
        return JobOwner(self.workspace, self.runtime, conversation, turn, self._key)

    def _authorize(self, owner: JobOwner) -> None:
        if (not isinstance(owner, JobOwner) or owner._key != self._key
                or owner.workspace != self.workspace or owner.runtime != self.runtime):
            raise JobError("unknown owner capability")

    @staticmethod
    def _belongs(owner: JobOwner, record: JobRecord) -> bool:
        return (owner.conversation == record.owner.conversation
                and (owner.turn is None or owner.turn == record.owner.turn))

    def _change(self, job: _Job, **updates) -> Receipt:
        # State lock held, but never disk I/O, spawn, user callback or join.
        self._seq += 1
        job.record = replace(job.record, revision=self._seq, updated_at=time.time(), **updates)
        event = {"schema_version": 1, "type": "job_event", "runtime": self.runtime,
                 "sequence": self._seq, "job": job.record.as_dict()}
        self._journal_events.append(event)
        if self._journal:
            receipt = self._journal.enqueue({
                "schema_version": 1, "kind": "jobs-snapshot", "runtime": self.runtime,
                "watermark": self._seq,
                "records": [entry.record.as_dict() for entry in self._jobs.values()],
                "events": list(self._journal_events)})
        else:
            receipt = Receipt()
            receipt.done.set()
        self._pending.append((job.record, event, receipt))
        self._wake.set()
        return receipt

    def _publish(self):
        while self._pending and self._pending[0][2].done.is_set():
            record, event, receipt = self._pending.popleft()
            job = self._jobs.get(record.id)
            if receipt.error:
                updates = {"diagnostics_error": True}
                if record.state == State.SUCCEEDED:
                    updates.update(state=State.FAILED, cause="diagnostics_failure")
                record = replace(record, **updates)
                if job and job.record.revision == record.revision:
                    job.record = record
                event = {**event, "job": record.as_dict()}
            self._public[record.id] = record
            self._events.append(event)
            self._watermark = record.revision
            if job and record.state in TERMINAL:
                job.done.set()
                # Execution values stay on the handle, but callbacks and large
                # closed client graphs are no longer retained by the manager.
                job.runner = None
                job.leases.clear()

    def _register(self, owner, kind, parent_id, lane, runner, job_id=None) -> JobHandle:
        self._authorize(owner)
        if owner.turn is None:
            raise JobError("job admission requires a host turn identity")
        if not kind or len(kind) > 64 or not all(c.isalnum() or c in "_-" for c in kind):
            raise ValueError("job kind must be a static producer label")
        with self._lock:
            if self._closed:
                raise JobError("job admission is closed")
            if sum(j.record.state not in TERMINAL for j in self._jobs.values()) >= 128:
                raise JobError("active job admission limit reached")
            if parent_id:
                parent = self._jobs.get(parent_id)
                if (parent is None or parent.record.owner != owner
                        or parent.record.state in TERMINAL or parent.body_done):
                    raise JobError("invalid parent job")
                if parent.token.is_set():
                    raise JobError("parent job is stopping")
            if lane is not None and lane not in self._lanes:
                raise JobError("unknown execution lane")
            identifier = job_id or "job-" + uuid.uuid4().hex[:16]
            if identifier in self._jobs:
                raise JobError("job id already exists")
            correlation = self._jobs[parent_id].record.correlation if parent_id else ()
            job = _Job(JobRecord(identifier, owner, kind, parent_id=parent_id,
                                 correlation=correlation,
                                 lane=lane, submitted_at=time.time()), runner=runner)
            self._jobs[identifier] = job
            receipt = self._change(job)
        # Admission cannot execute until its durable registration is confirmed.
        receipt.done.wait()
        with self._lock:
            if receipt.error and self.mode == "enforce":
                self._change(job, state=State.FAILED, cause="admission_journal_failed",
                             diagnostics_error=True, finished_at=time.time())
                raise JobError("job journal unavailable; execution was not started")
            job.ready = True
            self._wake.set()
        return JobHandle(self, job)

    def submit(self, owner: JobOwner, kind: str, runner: Callable[[JobHandle], object],
               *, parent_id=None, lane=None, job_id=None) -> JobHandle:
        if not callable(runner):
            raise TypeError("runner must be callable")
        return self._register(owner, kind, parent_id, lane, runner, job_id)

    def begin(self, owner: JobOwner, kind: str, *, parent_id=None, job_id=None) -> JobHandle:
        handle = self.prepare(owner, kind, parent_id=parent_id, job_id=job_id)
        self.start(handle)
        return handle

    def prepare(self, owner: JobOwner, kind: str, *, parent_id=None, job_id=None) -> JobHandle:
        """Register an existing producer's queue without adding another executor."""
        return self._register(owner, kind, parent_id, None, None, job_id)

    def start(self, handle: JobHandle) -> bool:
        self._authorize(handle.owner)
        with self._lock:
            job = handle._job
            if not job.token.is_set() and job.record.state == State.QUEUED:
                self._change(job, state=State.RUNNING, started_at=time.time())
                return True
            return False

    def get(self, owner: JobOwner, job_id: str) -> JobRecord | None:
        self._authorize(owner)
        with self._lock:
            self._publish()
            record = self._public.get(job_id)
            return record if record and self._belongs(owner, record) else None

    def list(self, owner: JobOwner, *, active_only=False) -> list[JobRecord]:
        self._authorize(owner)
        with self._lock:
            self._publish()
            return [record for record in reversed(list(self._public.values()))
                    if self._belongs(owner, record)
                    and (not active_only or record.state not in TERMINAL)]

    def wait(self, owner: JobOwner, job_id: str, timeout=None) -> JobRecord | None:
        self._authorize(owner)
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or not self._belongs(owner, job.record):
                return None
            done = job.done
        done.wait(timeout)
        return self.get(owner, job_id)

    def _cancel_thread(self, job: _Job, callbacks) -> threading.Thread:
        def invoke():
            try:
                for callback in callbacks:
                    try:
                        callback()
                    except Exception:
                        pass  # A failed cancel still needs an affirmative release probe.
            finally:
                with self._lock:
                    job.cancel_pending -= 1
                self._wake.set()
        thread = threading.Thread(target=invoke, name="ccb-job-cancel", daemon=True)
        job.cancel_pending += 1
        job.cancel_threads.append(thread)
        return thread

    def _start_callback(self, thread) -> None:
        try:
            thread.start()
        except RuntimeError:
            # Admission of cancellation stays acknowledged. A callback which
            # never started must not permanently consume the retry slot.
            with self._lock:
                for job in self._jobs.values():
                    if thread in job.cancel_threads:
                        job.cancel_threads.remove(thread)
                        job.cancel_pending -= 1
                        self._change(job, cause="cancel_callback_start_failed")
                        break
            self._wake.set()

    def cancel(self, owner: JobOwner, job_id: str, *, descendants=True) -> bool:
        self._authorize(owner)
        callbacks = []
        with self._lock:
            target = self._jobs.get(job_id)
            if (target is None or not self._belongs(owner, target.record)
                    or target.record.state in TERMINAL or target.token.is_set()):
                return False
            selected = {job_id}
            if descendants:
                for child in self._jobs.values():
                    if child.record.parent_id in selected:
                        selected.add(child.record.id)
            for selected_id in selected:
                job = self._jobs[selected_id]
                if job.record.state in TERMINAL or job.token.is_set():
                    continue
                job.token.set()
                updates = {"cancel_requested_at": time.time(), "cause": "user_cancel"}
                if job.record.state == State.QUEUED:
                    job.body_done = True
                    if job.leases:
                        updates.update(state=State.STOPPING, resource=Resource.RELEASING)
                    else:
                        updates.update(state=State.CANCELLED, finished_at=time.time())
                else:
                    updates.update(state=State.STOPPING, resource=Resource.RELEASING)
                self._change(job, **updates)
                if job.leases:
                    callbacks.append(self._cancel_thread(job, [r.cancel for r in job.leases]))
        for callback in callbacks:
            self._start_callback(callback)
        return True

    def subscribe(self, owner: JobOwner, cursor: dict | None = None) -> dict:
        self._authorize(owner)
        scope = hashlib.sha256((owner.conversation + ":" + (owner.turn or "")).encode()).hexdigest()
        with self._lock:
            self._publish()
            floor = self._events[0]["sequence"] - 1 if self._events else self._watermark
            valid = (isinstance(cursor, dict) and cursor.get("runtime") == self.runtime
                     and cursor.get("owner") == scope and type(cursor.get("sequence")) is int
                     and floor <= cursor["sequence"] <= self._watermark)
            records = [r.as_dict() for r in self._public.values() if self._belongs(owner, r)]
            events = [e for e in self._events if valid and e["sequence"] > cursor["sequence"]
                      and e["job"]["owner"]["conversation"] == owner.conversation
                      and (owner.turn is None or e["job"]["owner"]["turn"] == owner.turn)]
            # Roundtrip through JSON prevents callers mutating stored nested events.
            import json
            return json.loads(json.dumps({
                "schema_version": 1, "reset_required": cursor is not None and not valid,
                "snapshot": records if not valid else None, "events": events,
                "cursor": {"runtime": self.runtime, "owner": scope,
                           "sequence": self._watermark}, "heartbeat_at": time.time()}))

    def retry_cleanup(self, owner: JobOwner, job_id: str) -> bool:
        self._authorize(owner)
        callbacks = []
        with self._lock:
            target = self._jobs.get(job_id)
            if (target is None or not self._belongs(owner, target.record)
                    or target.record.state != State.CLEANUP_FAILED):
                return False
            selected = {job_id}
            for job in self._jobs.values():
                if job.record.parent_id in selected:
                    selected.add(job.record.id)
            for identifier in selected:
                job = self._jobs[identifier]
                if (job.record.state in TERMINAL or job.cancel_pending
                        or any(t.is_alive() for t in job.cancel_threads)):
                    continue
                if job.leases:
                    callbacks.append(self._cancel_thread(job, [lease.cancel for lease in job.leases]))
            if callbacks:
                self._change(target, cause="cleanup_retry_requested")
        for callback in callbacks:
            self._start_callback(callback)
        return bool(callbacks)

    def _run(self, job: _Job):
        handle = JobHandle(self, job)
        value, error = None, None
        try:
            with handle.activate():
                if not handle.cancelled:
                    value = job.runner(handle)
        except BaseException as exc:
            error = exc
        finally:
            handle.finish(value, error=error)

    def _dispatch(self):
        while True:
            starts, probes = [], []
            with self._lock:
                self._publish()
                for job in list(self._jobs.values()):
                    record = job.record
                    if (record.state == State.QUEUED and job.ready and job.runner is not None):
                        used = sum(other.record.lane == record.lane
                                   and other.record.state not in TERMINAL | {State.QUEUED}
                                   for other in self._jobs.values())
                        if record.lane and used >= self._lanes[record.lane]:
                            continue
                        self._change(job, state=State.RUNNING, resource=Resource.HELD,
                                     started_at=time.time())
                        job.thread = threading.Thread(target=self._run, args=(job,),
                                                      name="ccb-job-" + record.kind, daemon=True)
                        starts.append(job.thread)
                    elif record.state not in TERMINAL | {State.QUEUED}:
                        probes.append((job, tuple(job.leases)))
                active = any(j.record.state not in TERMINAL for j in self._jobs.values())
                if self._closed and not active and not self._pending:
                    return
            for thread in starts:
                try:
                    thread.start()
                except RuntimeError as exc:
                    for job in self._jobs.values():
                        if job.thread is thread:
                            JobHandle(self, job).finish(error=exc)
                            break
            for job, leases in probes:
                reports = []
                for lease in leases:
                    try:
                        report = lease.report()
                        if not isinstance(report, CleanupReport):
                            raise TypeError("invalid cleanup receipt")
                        reports.append(report)
                    except Exception:
                        reports.append(CleanupReport(lease.name, handles_released=False,
                                                     issues=("release_probe_failed",)))
                with self._lock:
                    if tuple(job.leases) != leases or job.record.state in TERMINAL:
                        continue
                    children = [c for c in self._jobs.values() if c.record.parent_id == job.record.id]
                    body_done = job.body_done and (job.thread is None or not job.thread.is_alive())
                    threads_done = (job.cancel_pending == 0
                                    and all(not t.is_alive() for t in job.cancel_threads))
                    clean = CleanupReport(
                        job.record.kind, acquired=bool(job.thread or leases),
                        handles_released=all(r.released for r in reports),
                        children_released=all(c.done.is_set() for c in children),
                        threads_quiescent=body_done and threads_done,
                        issues=tuple(dict.fromkeys(x for r in reports for x in r.issues)),
                        gaps=tuple(dict.fromkeys(x for r in reports for x in r.gaps)))
                    if clean.released:
                        state = State.CANCELLED if job.token.is_set() else job.desired
                        self._change(job, state=state, resource=Resource.RELEASED,
                                     finished_at=time.time(), cleanup=clean,
                                     cause=(job.record.cause or ("producer_failed" if job.error else None)))
                    elif ((job.record.cancel_requested_at is not None
                           and time.time() - job.record.cancel_requested_at >= self._cleanup_deadline)
                          or (job.body_finished_at is not None
                              and time.monotonic() - job.body_finished_at >= .05)):
                        if job.record.state != State.CLEANUP_FAILED:
                            self._change(job, state=State.CLEANUP_FAILED,
                                         resource=Resource.RELEASING, cleanup=clean)
            with self._lock:
                finished = [j for j in self._jobs.values() if j.done.is_set()]
                for job in finished[:-self._history_limit]:
                    if any(c.record.parent_id == job.record.id and not c.done.is_set()
                           for c in self._jobs.values()):
                        continue
                    self._jobs.pop(job.record.id, None)
                    self._public.pop(job.record.id, None)
            self._wake.wait(.025)
            self._wake.clear()

    def shutdown(self, timeout=10.0) -> bool:
        with self._lock:
            self._closed = True
            jobs = list(self._jobs.values())
        for job in jobs:
            self.cancel(job.record.owner, job.record.id)
        self._wake.set()
        self._dispatcher.join(max(0, timeout))
        clean = not self._dispatcher.is_alive()
        if clean and self._journal:
            clean = self._journal.close()
        return clean


@contextmanager
def child_job(kind: str):
    parent = current_job()
    if parent is None or parent.manager.mode == "legacy":
        yield None
        return
    handle = parent.manager.begin(parent.owner, kind, parent_id=parent.id)
    error = None
    try:
        with handle.activate():
            if handle.cancelled:
                raise JobError("job cancelled before producer start")
            yield handle
    except BaseException as exc:
        error = exc
        raise
    finally:
        handle.finish(error=error)
