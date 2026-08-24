"""Deterministic tests for the process-local image job scheduler.

All runners are fakes.  No MLX model, subprocess or network call is involved.
"""

from __future__ import annotations

import sys
import tempfile
import threading
import time
import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ccb import imagejobs


PREVIEW_PNG = (b"\x89PNG\r\n\x1a\npreview"
               b"\x00\x00\x00\x00IEND\xaeB\x60\x82")


def _wait_for_state(manager: imagejobs.ImageJobManager, job_id: str,
                    states: str | set[str], timeout: float = 3.0):
    wanted = {states} if isinstance(states, str) else set(states)
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = manager.get(job_id)
        if last is not None and last.state in wanted:
            return last
        time.sleep(0.005)
    raise AssertionError(
        f"job {job_id} did not reach {sorted(wanted)}; last={last!r}")


class ManagerCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="ccb-imagejobs-")
        self.root = Path(self.tmp.name)
        self.managers: list[imagejobs.ImageJobManager] = []

    def tearDown(self):
        for manager in reversed(self.managers):
            manager.shutdown(timeout=2)
        self.tmp.cleanup()

    def manager(self, **kwargs) -> imagejobs.ImageJobManager:
        manager = imagejobs.ImageJobManager(**kwargs)
        self.managers.append(manager)
        return manager


class FifoAndIdentityTest(ManagerCase):
    def test_fifo_queue_positions_and_max_concurrency_one(self):
        manager = self.manager()
        releases = {name: threading.Event() for name in ("one", "two", "three")}
        starts: list[str] = []
        active = 0
        maximum = 0
        lock = threading.Lock()

        def make_runner(name: str):
            output = self.root / f"{name}.png"

            def run(cancel_event, progress):
                nonlocal active, maximum
                with lock:
                    starts.append(name)
                    active += 1
                    maximum = max(maximum, active)
                try:
                    while not releases[name].wait(0.01):
                        if cancel_event.is_set():
                            return None, imagejobs.USER_STOPPED_ERROR
                    output.write_bytes(name.encode())
                    return output, None
                finally:
                    with lock:
                        active -= 1

            return run

        first = manager.submit(mode="generate", prompt="first",
                               runner=make_runner("one"))
        _wait_for_state(manager, first.id, imagejobs.RUNNING)
        second = manager.submit(mode="fill", prompt="second", source_count=1,
                                runner=make_runner("two"))
        third = manager.submit(mode="generate", prompt="third",
                               runner=make_runner("three"))

        self.assertRegex(first.id, r"^img-[0-9a-f]{12}$")
        self.assertEqual(len({first.id, second.id, third.id}), 3)
        self.assertEqual(manager.get(first.id).queue_position, 0)
        self.assertEqual(manager.get(second.id).queue_position, 1)
        self.assertEqual(manager.get(third.id).queue_position, 2)
        self.assertEqual(starts, ["one"])

        releases["one"].set()
        self.assertEqual(manager.wait(first.id, 2).state, imagejobs.SUCCEEDED)
        _wait_for_state(manager, second.id, imagejobs.RUNNING)
        self.assertEqual(starts, ["one", "two"])
        self.assertEqual(manager.get(third.id).queue_position, 1)

        releases["two"].set()
        self.assertEqual(manager.wait(second.id, 2).state, imagejobs.SUCCEEDED)
        _wait_for_state(manager, third.id, imagejobs.RUNNING)
        releases["three"].set()
        self.assertEqual(manager.wait(third.id, 2).state, imagejobs.SUCCEEDED)

        self.assertEqual(starts, ["one", "two", "three"])
        self.assertEqual(maximum, 1)

    def test_prompt_is_summarized_without_exposing_the_runner(self):
        manager = self.manager()
        release = threading.Event()

        def run(cancel_event, progress):
            while not release.wait(0.01):
                if cancel_event.is_set():
                    return None, imagejobs.USER_STOPPED_ERROR
            output = self.root / "summary.png"
            output.write_bytes(b"x")
            return output, None

        prompt = "  lots\n\tof   whitespace  " + ("x" * 300)
        snapshot = manager.submit(mode="edit", prompt=prompt, source_count=2,
                                  runner=run)
        self.assertEqual(snapshot.source_count, 2)
        self.assertNotIn("\n", snapshot.prompt_summary)
        self.assertLessEqual(len(snapshot.prompt_summary),
                             imagejobs.PROMPT_SUMMARY_LIMIT)
        self.assertNotIn("runner", snapshot.as_dict())
        self.assertNotIn("cancel_event", snapshot.as_dict())
        release.set()
        self.assertEqual(manager.wait(snapshot.id, 2).state,
                         imagejobs.SUCCEEDED)


class CancellationTest(ManagerCase):
    def test_queued_never_starts_and_running_waits_for_runner_cleanup(self):
        manager = self.manager()
        started = threading.Event()
        saw_cancel = threading.Event()
        allow_exit = threading.Event()
        queued_calls: list[int] = []

        def blocking(cancel_event, progress):
            started.set()
            cancel_event.wait(2)
            saw_cancel.set()
            allow_exit.wait(2)       # pretend subprocess cleanup is in progress
            return None, imagejobs.USER_STOPPED_ERROR

        def must_not_run(cancel_event, progress):
            queued_calls.append(1)
            return None, "should not run"

        running = manager.submit(mode="generate", prompt="running",
                                 runner=blocking)
        self.assertTrue(started.wait(1))
        queued = manager.submit(mode="edit", prompt="queued", source_count=1,
                                runner=must_not_run)

        self.assertTrue(manager.cancel(queued.id))
        queued_terminal = manager.wait(queued.id, 0.1)
        self.assertEqual(queued_terminal.state, imagejobs.CANCELLED)
        self.assertIsNone(queued_terminal.started_at)
        self.assertEqual(queued_calls, [])

        self.assertTrue(manager.cancel(running.id))
        self.assertTrue(saw_cancel.wait(1))
        still_running = manager.get(running.id)
        self.assertEqual(still_running.state, imagejobs.RUNNING)
        self.assertTrue(still_running.cancel_requested)

        allow_exit.set()
        terminal = manager.wait(running.id, 2)
        self.assertEqual(terminal.state, imagejobs.CANCELLED)
        self.assertEqual(terminal.error, imagejobs.USER_STOPPED_ERROR)
        self.assertFalse(manager.cancel(running.id), "terminal cancel is a no-op")
        self.assertFalse(manager.cancel("img-does-not-exist"))
        self.assertEqual(queued_calls, [])

    def test_exact_runner_stopped_error_maps_to_cancelled(self):
        manager = self.manager()
        job = manager.submit(
            mode="generate",
            prompt="runner stopped itself",
            runner=lambda cancel, progress: (
                None, imagejobs.USER_STOPPED_ERROR),
        )
        terminal = manager.wait(job.id, 2)
        self.assertEqual(terminal.state, imagejobs.CANCELLED)
        self.assertEqual(terminal.error, imagejobs.USER_STOPPED_ERROR)


class OutcomesAndProgressTest(ManagerCase):
    def test_success_failure_exception_and_missing_artifact_are_exact(self):
        manager = self.manager()
        good = self.root / "good.png"
        good.write_bytes(b"ok")
        missing = self.root / "missing.png"

        cases = [
            (lambda cancel, progress: (good, None), imagejobs.SUCCEEDED,
             None),
            (lambda cancel, progress: (None, "推論逾時：請調高 timeout"),
             imagejobs.FAILED, "推論逾時"),
            (lambda cancel, progress: (missing, None), imagejobs.FAILED,
             "找不到輸出檔"),
            (lambda cancel, progress: (None, None), imagejobs.FAILED,
             "沒有回傳輸出檔"),
        ]
        jobs = [manager.submit(mode="generate", prompt=f"case {index}",
                               runner=runner)
                for index, (runner, _state, _error) in enumerate(cases)]

        def boom(cancel, progress):
            raise RuntimeError("fake runner exploded")

        jobs.append(manager.submit(mode="edit", prompt="boom", source_count=1,
                                   runner=boom))

        for job, (_runner, state, error) in zip(jobs, cases):
            terminal = manager.wait(job.id, 2)
            self.assertEqual(terminal.state, state)
            if error is None:
                self.assertEqual(terminal.output, str(good))
                self.assertIsNone(terminal.error)
            else:
                self.assertIn(error, terminal.error)
                self.assertIsNone(terminal.output)

        exploded = manager.wait(jobs[-1].id, 2)
        self.assertEqual(exploded.state, imagejobs.FAILED)
        self.assertIn("RuntimeError", exploded.error)
        self.assertIn("fake runner exploded", exploded.error)

    def test_progress_is_monotonic_callbacks_are_isolated_and_terminal_frozen(self):
        updates: list[imagejobs.ImageJobSnapshot] = []
        late_progress = []
        manager = self.manager(on_update=updates.append)
        output = self.root / "progress.png"

        def bad_listener(snapshot):
            raise RuntimeError("frontend was closed")

        def runner(cancel_event, progress):
            late_progress.append(progress)
            progress(None, 8, 0.05)  # loading: total is known, step is not
            progress(1, 8, 0.1)
            progress(2, 8, 0.2)
            progress(1, 4, 0.05)   # stale values must not move backwards
            output.write_bytes(b"done")
            return output, None

        job = manager.submit(mode="generate", prompt="progress", runner=runner,
                             on_update=bad_listener)
        terminal = manager.wait(job.id, 2)
        self.assertEqual(terminal.state, imagejobs.SUCCEEDED)
        self.assertEqual(terminal.step, 2)
        self.assertEqual(terminal.total, 8)
        self.assertGreaterEqual(terminal.elapsed, 0.2)
        self.assertEqual(updates[0].state, imagejobs.QUEUED)
        self.assertIn(imagejobs.RUNNING, [item.state for item in updates])
        self.assertTrue(any(item.state == imagejobs.RUNNING
                            and item.step is None and item.total == 8
                            for item in updates),
                        "loading progress must not fabricate a completed step")
        self.assertEqual(updates[-1].state, imagejobs.SUCCEEDED)

        before = terminal.as_dict()
        late_progress[0](7, 8, 99.0)
        self.assertEqual(manager.get(job.id).as_dict(), before,
                         "late progress cannot mutate terminal state")
        self.assertFalse(manager.cancel(job.id))
        with self.assertRaises(FrozenInstanceError):
            terminal.state = imagejobs.FAILED

    def test_wait_timeout_returns_current_nonterminal_snapshot(self):
        manager = self.manager()
        release = threading.Event()

        def runner(cancel, progress):
            while not release.wait(0.01):
                if cancel.is_set():
                    return None, imagejobs.USER_STOPPED_ERROR
            output = self.root / "wait.png"
            output.write_bytes(b"ok")
            return output, None

        job = manager.submit(mode="generate", prompt="wait", runner=runner)
        current = manager.wait(job.id, timeout=0.01)
        self.assertIn(current.state, {imagejobs.QUEUED, imagejobs.RUNNING})
        release.set()
        self.assertEqual(manager.wait(job.id, 2).state, imagejobs.SUCCEEDED)

    def test_previews_are_monotonic_private_and_never_final_evidence(self):
        updates: list[imagejobs.ImageJobSnapshot] = []
        manager = self.manager(on_update=updates.append)
        first = self.root / "preview-1.png"
        second = self.root / "preview-2.png"
        first.write_bytes(PREVIEW_PNG)
        second.write_bytes(PREVIEW_PNG)
        reporter = []

        def runner(cancel, progress):
            reporter.append(progress)
            progress.preview(first, 1, 8, 0.1)
            progress.preview(first, 1, 8, 0.2)  # duplicate
            progress.preview(second, 2, 8, 0.3)
            progress.preview(first, 1, 4, 0.4)  # backwards
            return None, "推論最後失敗"

        job = manager.submit(mode="fill", prompt="masked", source_count=1,
                             runner=runner)
        terminal = manager.wait(job.id, 2)
        self.assertEqual(terminal.state, imagejobs.FAILED)
        self.assertEqual(terminal.preview_path, str(second.resolve()))
        self.assertEqual(terminal.preview_step, 2)
        self.assertEqual(terminal.preview_total, 8)
        self.assertEqual(terminal.preview_seq, 2)
        public = terminal.as_dict()
        self.assertTrue(public["preview_available"])
        self.assertNotIn("preview_path", public)
        self.assertNotIn("output", public)
        self.assertFalse(public["output_available"])
        self.assertIsNone(terminal.output,
                          "preview must never become the final artifact")

        before = terminal.as_dict()
        reporter[0].preview(first, 7, 8, 99)
        self.assertEqual(manager.get(job.id).as_dict(), before,
                         "terminal snapshots ignore late previews")
        preview_updates = [item for item in updates if item.preview_seq]
        self.assertEqual([item.preview_seq for item in preview_updates[:2]], [1, 2])

    def test_preview_rejects_missing_non_png_and_cancel_requested_files(self):
        manager = self.manager()
        release = threading.Event()
        received = threading.Event()
        png = self.root / "current.png"
        broken = self.root / "broken.png"
        other = self.root / "current.jpg"
        png.write_bytes(PREVIEW_PNG)
        broken.write_bytes(b"partial png")
        other.write_bytes(b"jpg")

        def runner(cancel, progress):
            progress.preview(self.root / "missing.png", 1, 8, 0.1)
            progress.preview(broken, 1, 8, 0.1)
            progress.preview(other, 2, 8, 0.2)
            received.set()
            while not cancel.wait(0.01):
                if release.is_set():
                    break
            progress.preview(png, 3, 8, 0.3)
            return None, imagejobs.USER_STOPPED_ERROR

        job = manager.submit(mode="fill", prompt="cancel preview",
                             source_count=1, runner=runner)
        self.assertTrue(received.wait(1))
        self.assertFalse(manager.get(job.id).as_dict()["preview_available"])
        self.assertTrue(manager.cancel(job.id))
        terminal = manager.wait(job.id, 2)
        self.assertEqual(terminal.state, imagejobs.CANCELLED)
        self.assertFalse(terminal.as_dict()["preview_available"])


class ShutdownAndHistoryTest(ManagerCase):
    def test_shutdown_cancels_running_and_queued_and_rejects_submit(self):
        manager = self.manager()
        started = threading.Event()
        queued_calls: list[int] = []

        def running(cancel, progress):
            started.set()
            cancel.wait(2)
            return None, imagejobs.USER_STOPPED_ERROR

        def queued(cancel, progress):
            queued_calls.append(1)
            return None, "must not run"

        first = manager.submit(mode="generate", prompt="first", runner=running)
        self.assertTrue(started.wait(1))
        second = manager.submit(mode="generate", prompt="second", runner=queued)

        self.assertTrue(manager.shutdown(timeout=2))
        self.assertTrue(manager.closed)
        self.assertEqual(manager.get(first.id).state, imagejobs.CANCELLED)
        self.assertEqual(manager.get(second.id).state, imagejobs.CANCELLED)
        self.assertEqual(queued_calls, [])
        with self.assertRaises(RuntimeError):
            manager.submit(mode="generate", prompt="too late", runner=queued)

    def test_terminal_history_is_bounded_and_list_is_newest_first(self):
        manager = self.manager(history_limit=2)
        ids = []
        for index in range(3):
            output = self.root / f"history-{index}.png"

            def runner(cancel, progress, path=output):
                path.write_bytes(b"ok")
                return path, None

            job = manager.submit(mode="generate", prompt=str(index),
                                 runner=runner)
            ids.append(job.id)
            self.assertEqual(manager.wait(job.id, 2).state,
                             imagejobs.SUCCEEDED)

        self.assertIsNone(manager.get(ids[0]), "oldest terminal job is pruned")
        newest = [item.id for item in manager.list()]
        oldest = [item.id for item in manager.list(newest_first=False)]
        self.assertEqual(newest, [ids[2], ids[1]])
        self.assertEqual(oldest, [ids[1], ids[2]])


class DefaultManagerTest(unittest.TestCase):
    def tearDown(self):
        imagejobs.reset_default_manager_for_tests(timeout=2)

    def test_default_manager_is_lazy_shared_and_resettable(self):
        imagejobs.reset_default_manager_for_tests(timeout=2)
        first = imagejobs.default_manager()
        self.assertIs(first, imagejobs.default_manager())
        imagejobs.reset_default_manager_for_tests(timeout=2)
        self.assertTrue(first.closed)
        second = imagejobs.default_manager()
        self.assertIsNot(first, second)

    def test_clean_shutdown_does_not_create_worker_and_later_restarts_lazily(self):
        imagejobs.reset_default_manager_for_tests(timeout=2)
        with mock.patch.object(
                imagejobs, "ImageJobManager",
                side_effect=AssertionError("關機不應新開 worker")):
            self.assertTrue(imagejobs.shutdown_default_manager(timeout=0.1))

        first = imagejobs.default_manager()
        self.assertTrue(imagejobs.shutdown_default_manager(timeout=2))
        self.assertTrue(first.closed)
        second = imagejobs.default_manager()
        self.assertIsNot(first, second)
        self.assertFalse(second.closed)

    def test_timed_out_shutdown_cannot_start_a_second_global_worker(self):
        imagejobs.reset_default_manager_for_tests(timeout=2)
        manager = imagejobs.default_manager()
        started = threading.Event()
        release = threading.Event()

        def non_cooperative(_cancel, _progress):
            started.set()
            release.wait(2)
            return None, "stopped late"

        manager.submit(mode="generate", prompt="slow", runner=non_cooperative)
        self.assertTrue(started.wait(1))
        self.assertFalse(imagejobs.shutdown_default_manager(timeout=0.01))
        with self.assertRaisesRegex(RuntimeError, "舊 runner 尚未結束"):
            imagejobs.default_manager()

        release.set()
        deadline = time.monotonic() + 2
        while not manager.terminated and time.monotonic() < deadline:
            time.sleep(0.005)
        self.assertTrue(manager.terminated)
        self.assertIsNot(manager, imagejobs.default_manager())


if __name__ == "__main__":
    unittest.main()
