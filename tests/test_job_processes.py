"""Real processes exercise cancellation, descendants, capture and cleanup."""

import os
import signal
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from ccb.jobs.processes import BoundedCapture, ProcessRequest, ProcessScope, run_process
from ccb.jobs.records import CleanupReport, JobOwner, JobRecord, JobState, ResourceState


class ProcessContractTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ccb-job-process-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def request(self, code, **kwargs):
        return ProcessRequest((sys.executable, "-B", "-c", code), self.root,
                              timeout=3, **kwargs)

    def test_invalid_settlement_is_rejected(self):
        owner = JobOwner("w", "r", "c", "t")
        for state in (JobState.SUCCEEDED, JobState.CANCELLED, JobState.FAILED):
            with self.assertRaises(ValueError):
                JobRecord("j", owner, "test", state, ResourceState.HELD)
            with self.assertRaises(ValueError):
                JobRecord("j", owner, "test", state, ResourceState.RELEASED,
                          cleanup=CleanupReport("test", pipes_drained=False))

    def test_bounded_capture_retains_exact_head_tail(self):
        cap = BoundedCapture(64)
        cap.feed(b"start" + b"x" * 10000 + b"end")
        result = cap.snapshot()
        self.assertEqual(result["retained_bytes"], 64)
        self.assertEqual(result["total_bytes"], 10008)
        self.assertTrue(result["text"].startswith("start"))
        self.assertTrue(result["text"].endswith("end"))

    def test_cancel_before_spawn_has_no_effect(self):
        scope = ProcessScope(self.request("raise AssertionError('must not start')"))
        scope.cancel()
        with mock.patch("ccb.jobs.processes.subprocess.Popen") as popen:
            result = scope.run()
        popen.assert_not_called()
        self.assertTrue(result.stopped)
        self.assertTrue(result.cleanup.released)
        self.assertFalse(result.cleanup.acquired)

    def test_stdout_stderr_flood_is_drained_with_bounded_memory(self):
        result = run_process(self.request(
            "import os\nfor _ in range(128):\n"
            " os.write(1,b'a'*65536); os.write(2,b'b'*65536)\n"
            "os.write(1,b'END'); os.write(2,b'ERR')", output_bytes=1024))
        self.assertEqual(result.returncode, 0)
        self.assertTrue(result.cleanup.released)
        self.assertTrue(result.stdout.endswith("END"))
        self.assertTrue(result.stderr.endswith("ERR"))
        for meta in result.output.values():
            self.assertEqual(meta["total_bytes"], 8 * 1024 * 1024 + 3)
            self.assertEqual(meta["retained_bytes"], 1024)

    def test_stop_prevents_delayed_effect_and_reaps_root(self):
        scope = ProcessScope(self.request(
            "import pathlib,time\npathlib.Path('started').touch()\n"
            "time.sleep(.5)\npathlib.Path('late').touch()"))
        result = scope.run(should_stop=lambda: (self.root / "started").exists())
        self.assertTrue(result.stopped)
        self.assertFalse(result.timed_out)
        self.assertTrue(result.cleanup.released)
        self.assertFalse((self.root / "late").exists())
        self.assertIsNotNone(scope.proc.returncode)

    @unittest.skipUnless(os.name == "posix", "process-group contract")
    def test_root_exit_and_term_ignoring_grandchild_are_cleaned(self):
        child = ("import signal,time,pathlib\n"
                 "signal.signal(signal.SIGTERM,signal.SIG_IGN)\n"
                 "pathlib.Path('ready').touch()\ntime.sleep(.8)\n"
                 "pathlib.Path('late').touch()")
        root = ("import subprocess,sys,time,pathlib\n"
                f"subprocess.Popen([sys.executable,'-B','-c',{child!r}])\n"
                "while not pathlib.Path('ready').exists(): time.sleep(.01)\n")
        result = run_process(self.request(root, terminate_grace=.08))
        self.assertEqual(result.returncode, 0)
        self.assertTrue(result.cleanup.released, result.cleanup)
        self.assertFalse((self.root / "late").exists())
        self.assertLess(result.elapsed, .8)

    def test_tick_exception_still_cleans_acquired_resources(self):
        scope = ProcessScope(self.request("import time; time.sleep(10)"))
        def fail(_):
            raise RuntimeError("observer failed")
        with self.assertRaisesRegex(RuntimeError, "observer failed"):
            scope.run(on_tick=fail)
        self.assertTrue(scope.cleanup_report().released)

    def test_timeout_is_separate_from_user_cancel(self):
        request = ProcessRequest((sys.executable, "-c", "import time; time.sleep(5)"),
                                 self.root, timeout=.08)
        result = run_process(request)
        self.assertTrue(result.timed_out)
        self.assertFalse(result.stopped)
        self.assertTrue(result.cleanup.released)

    @unittest.skipUnless(os.name == "posix", "setsid limitation")
    def test_escaped_pipe_holder_is_not_reported_clean(self):
        child = ("import os,pathlib,time\nos.setsid()\n"
                 "pathlib.Path('escaped').write_text(str(os.getpid()))\n"
                 "time.sleep(.8)")
        root = ("import subprocess,sys,pathlib,time\n"
                f"subprocess.Popen([sys.executable,'-B','-c',{child!r}])\n"
                "while not pathlib.Path('escaped').exists(): time.sleep(.01)\n")
        scope = ProcessScope(self.request(root, terminate_grace=.03,
                                          cleanup_timeout=.06))
        result = scope.run()
        self.assertFalse(result.cleanup.released)
        self.assertFalse(result.cleanup.pipes_drained)
        self.assertIn("setsid-or-daemon-escape-not-contained", result.cleanup.gaps)
        self.assertTrue(scope.done.wait(2))
        self.assertTrue(scope.cleanup_report().released)


if __name__ == "__main__":
    unittest.main()
