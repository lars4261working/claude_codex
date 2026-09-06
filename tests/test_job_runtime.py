import json
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from ccb.jobs.journal import Journal
from ccb.jobs.manager import JobError, JobManager, ResourceLease, child_job, current_job
from ccb.jobs.records import CleanupReport, JobOwner, JobState, ResourceState


def eventually(predicate, timeout=2):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = predicate()
        if value:
            return value
        time.sleep(.01)
    raise AssertionError("condition did not become true")


class JobRuntimeTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ccb-job-runtime-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.manager = JobManager(self.root, mode="enforce", cleanup_deadline=.05)
        self.addCleanup(self.manager.shutdown, 2)
        self.owner = self.manager.owner("conversation-a", "turn-a")

    def test_ownership_and_forged_capabilities_cannot_cancel(self):
        hold = threading.Event()
        self.addCleanup(hold.set)
        handle = self.manager.submit(self.owner, "worker", lambda _: hold.wait())
        foreign = self.manager.owner("conversation-b", "turn-a")
        self.assertIsNone(self.manager.get(foreign, handle.id))
        self.assertFalse(self.manager.cancel(foreign, handle.id))
        forged = JobOwner(**self.owner.public())
        with self.assertRaises(JobError):
            self.manager.cancel(forged, handle.id)
        with self.assertRaises(JobError):
            self.manager.begin(foreign, "test", parent_id=handle.id)
        hold.set()
        self.assertEqual(handle.wait(2).state, JobState.SUCCEEDED)

    def test_fifo_lane_cancelled_queued_job_never_executes(self):
        hold, started = threading.Event(), threading.Event()
        self.addCleanup(hold.set)
        order = []
        def first(_):
            order.append(1)
            started.set()
            hold.wait()
        a = self.manager.submit(self.owner, "image", first, lane="image")
        self.assertTrue(started.wait(1))
        b = self.manager.submit(self.owner, "image", lambda _: order.append(2), lane="image")
        c = self.manager.submit(self.owner, "image", lambda _: order.append(3), lane="image")
        self.assertTrue(self.manager.cancel(self.owner, b.id))
        self.assertFalse(self.manager.cancel(self.owner, b.id))
        self.assertEqual(b.wait(1).resource, ResourceState.UNACQUIRED)
        hold.set()
        self.assertEqual(c.wait(2).state, JobState.SUCCEEDED)
        self.assertEqual(a.wait(1).state, JobState.SUCCEEDED)
        self.assertEqual(order, [1, 3])

    def test_uncooperative_thread_keeps_lane_until_released(self):
        hold, started = threading.Event(), threading.Event()
        self.addCleanup(hold.set)
        def run(_):
            started.set()
            hold.wait()
        a = self.manager.submit(self.owner, "image", run, lane="image")
        started.wait(1)
        b = self.manager.submit(self.owner, "image", lambda _: 2, lane="image")
        before = time.monotonic()
        self.assertTrue(self.manager.cancel(self.owner, a.id))
        self.assertLess(time.monotonic() - before, .1)
        eventually(lambda: self.manager.get(self.owner, a.id).state == JobState.CLEANUP_FAILED)
        self.assertEqual(self.manager.get(self.owner, b.id).state, JobState.QUEUED)
        self.assertFalse(a._job.done.is_set())
        hold.set()
        self.assertEqual(a.wait(2).state, JobState.CANCELLED)
        self.assertEqual(b.wait(2).state, JobState.SUCCEEDED)

    def test_runner_return_waits_for_resource_receipt(self):
        released = threading.Event()
        self.addCleanup(released.set)
        def run(handle):
            handle.attach(ResourceLease("service-lease", lambda: CleanupReport(
                "service-lease", leases_released=released.is_set(), acquired=True)))
            return "result"
        handle = self.manager.submit(self.owner, "mcp_call", run)
        eventually(lambda: self.manager.get(self.owner, handle.id).state == JobState.CLEANUP_FAILED)
        with self.assertRaises(JobError):
            _ = handle.value
        released.set()
        self.assertEqual(handle.wait(2).state, JobState.SUCCEEDED)
        self.assertEqual(handle.value, "result")

    def test_slow_cancel_callback_does_not_block_ack_or_early_settle(self):
        returned, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        handle = self.manager.begin(self.owner, "qwen")
        handle.attach(ResourceLease("request", lambda: CleanupReport("request"),
                                    lambda: (returned.set(), release.wait())))
        start = time.monotonic()
        self.assertTrue(self.manager.cancel(self.owner, handle.id))
        self.assertLess(time.monotonic() - start, .1)
        self.assertTrue(returned.wait(1))
        handle.finish()
        eventually(lambda: self.manager.get(self.owner, handle.id).state == JobState.CLEANUP_FAILED)
        release.set()
        self.assertEqual(handle.wait(2).state, JobState.CANCELLED)

    def test_parent_waits_for_children_and_context_does_not_leak(self):
        parent = self.manager.begin(self.owner, "turn")
        child = self.manager.begin(self.owner, "mcp_session", parent_id=parent.id)
        parent.finish()
        self.assertNotIn(parent.wait(.1).state, {JobState.SUCCEEDED, JobState.CANCELLED})
        child.finish()
        self.assertEqual(parent.wait(2).state, JobState.SUCCEEDED)
        self.assertIsNone(current_job())

    def test_stop_cascades_only_to_this_turn(self):
        root = self.manager.begin(self.owner, "turn")
        child = self.manager.begin(self.owner, "worker", parent_id=root.id)
        other = self.manager.begin(self.manager.owner("conversation-b", "turn-b"), "turn")
        self.assertTrue(self.manager.cancel(self.owner, root.id))
        self.assertTrue(child.cancelled)
        self.assertFalse(other.cancelled)
        child.finish()
        root.finish()
        other.finish()
        self.assertEqual(root.wait(2).state, JobState.CANCELLED)
        self.assertEqual(other.wait(2).state, JobState.SUCCEEDED)

    def test_cursor_watermark_reset_and_owner_filter(self):
        snap = self.manager.subscribe(self.owner)
        other_owner = self.manager.owner("conversation-b", "turn-b")
        other = self.manager.submit(other_owner, "test", lambda _: "private")
        other.wait(2)
        own = self.manager.submit(self.owner, "test", lambda _: 1)
        own.wait(2)
        delta = self.manager.subscribe(self.owner, snap["cursor"])
        self.assertFalse(delta["reset_required"])
        self.assertTrue(delta["events"])
        self.assertTrue(all(e["job"]["id"] == own.id for e in delta["events"]))
        again = self.manager.subscribe(self.owner, delta["cursor"])
        self.assertEqual(again["events"], [])
        for cursor in [dict(delta["cursor"], runtime="old"),
                       dict(delta["cursor"], owner="foreign"),
                       dict(delta["cursor"], sequence=-1)]:
            reset = self.manager.subscribe(self.owner, cursor)
            self.assertTrue(reset["reset_required"])
            self.assertEqual([r["id"] for r in reset["snapshot"]], [own.id])

    def test_child_job_closes_on_exception(self):
        parent = self.manager.begin(self.owner, "turn")
        with parent.activate():
            with self.assertRaisesRegex(ValueError, "failed"):
                with child_job("shell") as child:
                    self.assertIs(current_job(), child)
                    raise ValueError("failed")
            self.assertIs(current_job(), parent)
        parent.finish()
        self.assertEqual(child.wait(2).state, JobState.FAILED)
        self.assertEqual(parent.wait(2).state, JobState.SUCCEEDED)

    def test_journal_admission_failure_does_not_run_effect(self):
        with mock.patch.object(Journal, "_write", side_effect=OSError("disk full")):
            manager = JobManager(self.root, mode="enforce", directory=self.root / "journal")
            self.addCleanup(manager.shutdown, 2)
            effects = []
            with self.assertRaises(JobError):
                manager.submit(manager.owner("c", "t"), "shell", lambda _: effects.append(1))
            self.assertEqual(effects, [])

    def test_journal_failure_after_effect_cleans_without_retry(self):
        manager = JobManager(self.root, mode="enforce", directory=self.root / "journal")
        self.addCleanup(manager.shutdown, 2)
        owner = manager.owner("c", "t")
        handle = manager.begin(owner, "shell")
        eventually(lambda: manager.get(owner, handle.id).state == JobState.RUNNING)
        effect = self.root / "effect"
        effect.write_text("once")
        with mock.patch.object(manager._journal, "_write", side_effect=OSError("disk full")):
            handle.finish("done")
            record = handle.wait(2)
            self.assertEqual(record.state, JobState.FAILED)
            self.assertTrue(record.cleanup.released)
            self.assertTrue(record.diagnostics_error)
        self.assertEqual(effect.read_text(), "once")

    def test_atomic_journal_recovery_never_replays_or_trusts_pid(self):
        manager = JobManager(self.root, mode="enforce", directory=self.root / "journal")
        self.addCleanup(manager.shutdown, 2)
        owner = manager.owner("c", "t")
        handle = manager.begin(owner, "shell")
        eventually(lambda: manager.get(owner, handle.id).state == JobState.RUNNING)
        history, rejected = Journal.recover(self.root / "journal", manager.workspace)
        self.assertEqual(rejected, 0)
        self.assertEqual(history[0]["state"], "interrupted")
        self.assertEqual(history[0]["resource"], "unknown")
        self.assertNotIn("pid", json.dumps(history))
        handle.finish()
        self.assertEqual(handle.wait(2).state, JobState.SUCCEEDED)
        history, _ = Journal.recover(self.root / "journal", manager.workspace)
        self.assertEqual(history[0]["state"], "succeeded")
        bad = self.root / "journal/future.json"
        bad.write_text('{"schema_version":2,"kind":"jobs-snapshot","records":[]}')
        self.assertEqual(Journal.recover(self.root / "journal", manager.workspace)[1], 1)

    def test_mode_is_frozen_and_shutdown_keeps_unclean_runtime(self):
        with self.assertRaises(AttributeError):
            self.manager.mode = "legacy"
        handle = self.manager.begin(self.owner, "turn")
        self.assertFalse(self.manager.shutdown(.02))
        with self.assertRaises(JobError):
            self.manager.begin(self.owner, "turn")
        handle.finish()
        self.assertTrue(self.manager.shutdown(2))

    def test_retry_cleanup_reuses_lease_and_never_reexecutes_producer(self):
        release = threading.Event()
        self.addCleanup(release.set)
        executions, cancellations = [], []
        def cancel():
            cancellations.append(1)
            if len(cancellations) == 2:
                release.set()
        def run(handle):
            executions.append(1)
            handle.attach(ResourceLease("resource", lambda: CleanupReport(
                "resource", handles_released=release.is_set()), cancel))
        handle = self.manager.submit(self.owner, "test", run)
        eventually(lambda: self.manager.get(self.owner, handle.id).state == JobState.CLEANUP_FAILED)
        self.manager.cancel(self.owner, handle.id)
        eventually(lambda: len(cancellations) == 1)
        eventually(lambda: self.manager.get(self.owner, handle.id).state == JobState.CLEANUP_FAILED)
        self.assertTrue(self.manager.retry_cleanup(self.owner, handle.id))
        self.assertEqual(handle.wait(2).state, JobState.CANCELLED)
        self.assertEqual(executions, [1])
        self.assertEqual(len(cancellations), 2)

    def test_heartbeat_and_total_metadata_do_not_invent_progress(self):
        handle = self.manager.begin(self.owner, "image")
        handle.progress(None, 20)
        record = eventually(lambda: self.manager.get(self.owner, handle.id))
        self.assertIsNone(record.last_progress_at)
        cursor = self.manager.subscribe(self.owner)
        again = self.manager.subscribe(self.owner, cursor["cursor"])
        self.assertEqual(again["events"], [])
        self.assertIsNone(self.manager.get(self.owner, handle.id).last_progress_at)
        handle.progress(1, 20)
        self.assertIsNotNone(self.manager.get(self.owner, handle.id).last_progress_at)
        handle.finish()
        final = handle.wait(2)
        handle.progress(99, 100)
        self.assertEqual(self.manager.get(self.owner, handle.id), final)


if __name__ == "__main__":
    unittest.main()
