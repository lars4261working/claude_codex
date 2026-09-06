"""Physical service/worker ownership and failure-injection checks, no live models."""

import http.server
import dataclasses
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from ccb.agent.client import MlxClient
from ccb.agent.concurrency import ClientRegistry, worker_request_gate
from ccb.agent import mcp
from ccb.agent.sandbox import Workspace, ToolError
from ccb.agent.tools import ToolContext
from ccb.agent.workers import DetachedWorktree, WorkerCoreError, WorkerRunOutcome
from ccb.chat.backends import (release_qwen_weights, unload_qwen, ClaudeBackend,
                               _QwenServerManager, BackendError)
from ccb.jobs.manager import JobManager, ResourceLease, current_job
from ccb.jobs.records import CleanupReport, JobState
from tests.test_mcp import _FAKE_SERVER
from tests import test_qwen_worker_runtime as worker_fixtures


class JobServicesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="ccb-service-jobs-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.jobs = JobManager(self.root, mode="enforce", directory=self.root / "receipts",
                               cleanup_deadline=.08)
        self.addCleanup(self.jobs.shutdown, 3)

    def owner(self, conversation="one"):
        return self.jobs.owner(conversation, "turn-" + conversation)

    def test_registry_does_not_delete_worktree_after_join_timeout(self):
        registry = ClientRegistry(join_timeout=.05)
        checkout = self.root / "owned-checkout"
        checkout.mkdir()
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        cleaned = []

        def worker():
            try:
                entered.set()
                release.wait(5)
                self.assertTrue(checkout.exists())
            finally:
                registry.finish_worker()

        def cleanup():
            checkout.rmdir()
            cleaned.append(True)

        thread = threading.Thread(target=worker)
        self.assertTrue(registry.start_worker(thread, cleanup=cleanup))
        self.assertTrue(entered.wait(1))
        report = registry.stop()
        self.assertEqual(report.workers_alive, 1)
        self.assertEqual(cleaned, [])
        self.assertFalse(registry.cleanup_report().released)
        self.assertFalse(registry.begin_turn())
        release.set()
        thread.join(2)
        self.assertEqual(cleaned, [True])
        self.assertTrue(registry.cleanup_report().released)
        self.assertFalse(checkout.exists())

    def test_client_close_failure_retains_registry_until_retry(self):
        registry = ClientRegistry()
        client = mock.Mock()
        client.close.side_effect = [OSError("close failed"), None]
        # Mock's auto-created cleanup_report must not fabricate a receipt.
        client.cleanup_report = lambda: CleanupReport("fixture-client")
        token = registry.register_client(client)
        registry.unregister_client(token)
        self.assertEqual(registry.snapshot()["clients"], 1)
        self.assertFalse(registry.cleanup_report().released)
        registry.stop()
        self.assertEqual(client.close.call_count, 2)
        self.assertTrue(registry.cleanup_report().released)

    def test_cancel_callback_start_failure_remains_retryable(self):
        released = threading.Event()
        root = self.jobs.begin(self.owner(), "turn")
        root.attach(ResourceLease("fixture", lambda: CleanupReport(
            "fixture", handles_released=released.is_set(), acquired=True), released.set))
        root.finish()
        original = threading.Thread.start

        def start(thread):
            if thread.name == "ccb-job-cancel":
                raise RuntimeError("injected thread admission failure")
            return original(thread)

        with mock.patch.object(threading.Thread, "start", start):
            self.assertTrue(self.jobs.cancel(self.owner(), root.id))
        self.assertEqual(root.wait(.2).state, JobState.CLEANUP_FAILED)
        self.assertFalse(released.is_set())
        self.assertTrue(self.jobs.retry_cleanup(self.owner(), root.id))
        self.assertEqual(root.wait(2).state, JobState.CANCELLED)

    def test_two_http_owners_cancel_one_and_prevent_shared_unload(self):
        entered = {name: threading.Event() for name in ("a", "b")}
        release = {name: threading.Event() for name in ("a", "b")}
        unloads = []

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_args):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                if self.path == "/unload":
                    unloads.append(True)
                    data = b'{"success":true}'
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                name = json.loads(body)["model"]
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Connection", "close")
                self.end_headers()
                try:
                    first = {"choices": [{"delta": {"content": name}}]}
                    self.wfile.write(("data: " + json.dumps(first) + "\n\n").encode())
                    self.wfile.flush()
                    entered[name].set()
                    release[name].wait(5)
                    self.wfile.write(b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n')
                    self.wfile.flush()
                except OSError:
                    pass
                self.close_connection = True

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def cleanup_server():
            for signal in release.values():
                signal.set()
            server.shutdown()
            server.server_close()
            thread.join(2)

        self.addCleanup(cleanup_server)
        endpoint = f"http://127.0.0.1:{server.server_port}"
        clients = {n: MlxClient(endpoint, timeout=3, flavor="mlx_vlm", model=n)
                   for n in ("a", "b")}
        handles = {n: self.jobs.submit(self.owner(n), "turn", lambda _h, name=n:
                                      clients[name].stream([{"role": "user", "content": "fixture"}]))
                   for n in ("a", "b")}
        for event in entered.values():
            self.assertTrue(event.wait(2))
        before = time.monotonic()
        self.jobs.cancel(self.owner("a"), handles["a"].id)
        self.assertLess(time.monotonic() - before, .2)
        self.assertEqual(handles["a"].wait(2).state, JobState.CANCELLED)
        self.assertFalse(clients["b"].closed)
        self.assertEqual(handles["b"].wait(.02).state, JobState.RUNNING)
        cfg = {"qwen_base_url": endpoint, "qwen_server": "mlx_vlm"}
        self.assertFalse(release_qwen_weights(cfg))
        with mock.patch("ccb.chat.backends._QWEN_MANAGER") as manager:
            manager.status.return_value = {"running": True, "rss": 1}
            self.assertTrue(unload_qwen()["unload_blocked"])
            manager.shutdown.assert_not_called()
        owned = _QwenServerManager()
        owned.proc, owned._owned = mock.Mock(), True
        owned.proc.poll.return_value = None
        with mock.patch("ccb.chat.backends._qwen_health", return_value=True), \
                mock.patch("ccb.chat.backends._CLIBackend._signal_group") as signal_group:
            with self.assertRaisesRegex(BackendError, "執行中的請求"):
                owned.ensure(cfg)
            signal_group.assert_not_called()
            self.assertIsNotNone(owned.proc)
        self.assertEqual(unloads, [])
        release["b"].set()
        self.assertEqual(handles["b"].wait(2).state, JobState.SUCCEEDED)
        self.assertTrue(release_qwen_weights(cfg))
        self.assertEqual(unloads, [True])

    def mcp_config(self, script=None):
        server = self.root / "mcp_fixture.py"
        server.write_text(script or _FAKE_SERVER)
        raw = {"qwen_mcp_enabled": True, "qwen_mcp_servers": {"demo": {
            "command": [sys.executable, str(server)], "tools": ["echo"],
            "approval": "never", "timeout": 3}}}
        return mcp.discover(raw, self.root)

    def test_mcp_calls_release_lease_and_reuse_only_their_owner_session(self):
        discovery = self.mcp_config()
        ctx = ToolContext(Workspace(self.root, permission="full-access"))
        roots, runtimes, pids = {}, {}, {}
        for owner in ("a", "b"):
            roots[owner] = self.jobs.begin(self.owner(owner), "turn")
            with roots[owner].activate():
                runtime = runtimes[owner] = mcp.MCPRuntime(discovery)
                self.addCleanup(runtime.close)
                self.assertIn("echo:first", runtime.call(ctx, "mcp__demo__echo", {"text": "first", "count": 1}))
                pids[owner] = runtime.sessions["demo"].proc.pid
                self.assertIn("echo:second", runtime.call(ctx, "mcp__demo__echo", {"text": "second", "count": 1}))
                self.assertEqual(runtime.sessions["demo"].proc.pid, pids[owner])
        self.jobs.cancel(self.owner("a"), roots["a"].id)
        roots["a"].finish()
        self.assertEqual(roots["a"].wait(3).state, JobState.CANCELLED)
        with roots["b"].activate():
            self.assertIn("echo:third", runtimes["b"].call(
                ctx, "mcp__demo__echo", {"text": "third", "count": 1}))
            self.assertEqual(runtimes["b"].sessions["demo"].proc.pid, pids["b"])
        calls = [r for r in self.jobs.list(self.owner("a")) if r.kind == "mcp-call"]
        self.assertTrue(calls)
        self.assertTrue(all(r.cleanup.released for r in calls))
        runtimes["b"].close()
        roots["b"].finish()
        self.assertEqual(roots["b"].wait(3).state, JobState.SUCCEEDED)

    def test_mcp_timeout_disposes_bad_session_and_unconfirmed_release_blocks_replacement(self):
        script = _FAKE_SERVER.replace('        if name == "failure":',
            '        if name == "echo" and args.get("text") == "hang":\n'
            '            time.sleep(10)\n        if name == "failure":')
        self.assertNotEqual(script, _FAKE_SERVER)
        discovery = self.mcp_config(script)
        discovery.servers["demo"] = dataclasses.replace(discovery.servers["demo"], timeout=.15)
        root = self.jobs.begin(self.owner(), "turn")
        with root.activate():
            runtime = mcp.MCPRuntime(discovery)
            self.addCleanup(runtime.close)
            ctx = ToolContext(Workspace(self.root, permission="full-access"))
            runtime.call(ctx, "mcp__demo__echo", {"text": "first", "count": 1})
            session = runtime.sessions["demo"]
            probe = session.cleanup_report
            with mock.patch.object(session, "cleanup_report", lambda:
                                   dataclasses.replace(probe(), handles_released=False)):
                with self.assertRaisesRegex(ToolError, "逾時"):
                    runtime.call(ctx, "mcp__demo__echo", {"text": "hang", "count": 1})
                before = len([r for r in self.jobs.list(self.owner()) if r.kind == "mcp-session"])
                with self.assertRaisesRegex(ToolError, "清理尚未確認"):
                    runtime.call(ctx, "mcp__demo__echo", {"text": "next", "count": 1})
                self.assertEqual(len([r for r in self.jobs.list(self.owner()) if r.kind == "mcp-session"]), before)
            self.assertIn("echo:next", runtime.call(ctx, "mcp__demo__echo", {"text": "next", "count": 1}))
            self.assertIsNot(runtime.sessions["demo"], session)
            runtime.close()
            with self.assertRaisesRegex(ToolError, "已關閉"):
                runtime.call(ctx, "mcp__demo__echo", {"text": "late", "count": 1})
        root.finish()
        self.assertEqual(root.wait(3).state, JobState.SUCCEEDED)

    @unittest.skipUnless(os.name == "posix", "POSIX escaped pipe fixture")
    def test_mcp_teardown_failure_keeps_turn_pending_after_successful_call(self):
        # Discovery uses the regular peer. The execution peer additionally leaves
        # a short-lived escaped child holding stdout after the root is reaped.
        discovery = self.mcp_config()
        marker = self.root / "escaped-ready"
        child = "import os,time,pathlib;os.setsid();pathlib.Path(" + repr(str(marker)) + ").touch();time.sleep(3.5)"
        script = self.root / "mcp_fixture.py"
        script.write_text(_FAKE_SERVER.replace('log("started:" + str(os.getpid()))',
            'import subprocess\nsubprocess.Popen([sys.executable,"-c",' + repr(child) + '])\nlog("started:" + str(os.getpid()))'))
        root = self.jobs.begin(self.owner(), "turn")
        with root.activate():
            runtime = mcp.MCPRuntime(discovery)
            self.addCleanup(runtime.close)
            ctx = ToolContext(Workspace(self.root, permission="full-access"))
            self.assertIn("echo:ok", runtime.call(ctx, "mcp__demo__echo", {"text": "ok", "count": 1}))
        deadline = time.monotonic() + 2
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertTrue(marker.exists())
        session = runtime.sessions["demo"]
        runtime.close()
        runtime.close()  # Idempotence cannot turn unconfirmed release into success.
        root.finish()
        self.assertFalse(session.cleanup_report().released)
        self.assertEqual(root.wait(.15).state, JobState.CLEANUP_FAILED)
        self.assertEqual(root.wait(3).state, JobState.SUCCEEDED)
        self.assertTrue(session.cleanup_report().released)

    def worker_fixture(self):
        fixture = worker_fixtures.QwenWorkerRuntimeTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.addCleanup(worker_request_gate().configure, 2)
        return fixture

    def test_worker_owner_propagates_and_external_cap_one_releases_before_next(self):
        fixture = self.worker_fixture()
        worker_request_gate().configure(1)
        root = self.jobs.begin(self.owner(), "turn")
        root.correlate(trace_id="trace-fixture", call_id="call-launch")
        with root.activate():
            bundle, summary = fixture.runtime.launch({
                "task_1": "modify a.txt", "scope_1": "a.txt",
                "task_2": "modify b.txt", "scope_2": "b.txt", "independent": True})
            self.assertTrue(bundle.mergeable, summary)
            self.assertEqual(worker_request_gate().snapshot()["in_flight"], 0)
            self.assertEqual(list(fixture.leases.iterdir()), [])
            fixture.runtime.merge(bundle)
            with self.assertRaises(ToolError):
                fixture.runtime.merge(bundle)
        root.finish()
        self.assertEqual(root.wait(3).state, JobState.SUCCEEDED)
        workers = [r for r in self.jobs.list(self.owner()) if r.kind == "worker"]
        self.assertEqual(len(workers), 2)
        self.assertTrue(all(r.state == JobState.SUCCEEDED and r.cleanup.released for r in workers))
        self.assertTrue(all(dict(r.correlation)["call_id"] == "call-launch" for r in workers))
        self.assertEqual((fixture.root / "a.txt").read_text(), "ALPHA\n")

    def test_worker_waits_for_child_before_deleting_checkout_and_publishing(self):
        fixture = self.worker_fixture()
        release, entered = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        seen = {}

        def runner(_assignment, checkout, _snapshot):
            seen["checkout"] = checkout
            parent = current_job()
            child = parent.manager.begin(parent.owner, "fixture-resource", parent_id=parent.id)
            child.attach(ResourceLease("resource", lambda: CleanupReport(
                "fixture-resource", handles_released=release.is_set(), acquired=True)))
            child.finish()
            entered.set()
            return WorkerRunOutcome(status="failed", error="fixture")

        def launch(_handle):
            return fixture.runtime.coordinator.launch(
                task_1="a.txt", scope_1="a.txt", independent=True, runner=runner)

        root = self.jobs.submit(self.owner(), "turn", launch)
        self.assertTrue(entered.wait(2))
        self.jobs.cancel(self.owner(), root.id)
        self.assertTrue(seen["checkout"].exists())
        self.assertEqual(worker_request_gate().snapshot()["in_flight"], 1)
        self.assertNotIn(root.wait(.15).state, {JobState.CANCELLED, JobState.SUCCEEDED})
        release.set()
        self.assertEqual(root.wait(3).state, JobState.CANCELLED)
        self.assertFalse(seen["checkout"].exists())
        self.assertEqual(worker_request_gate().snapshot()["in_flight"], 0)
        self.assertEqual((fixture.root / "a.txt").read_text(), "alpha\n")

    def test_failed_worktree_cleanup_vetoes_bundle_and_retry_does_not_rerun(self):
        fixture = self.worker_fixture()
        original = DetachedWorktree.cleanup
        attempts = []
        permit = threading.Event()

        def cleanup(lease):
            attempts.append(lease.path)
            if not permit.is_set():
                raise OSError("injected cleanup failure")
            return original(lease)

        with mock.patch.object(DetachedWorktree, "cleanup", cleanup):
            root = self.jobs.submit(self.owner(), "turn", lambda _handle: fixture.runtime.launch({
                "task_1": "modify a.txt", "scope_1": "a.txt", "independent": True}))
            deadline = time.monotonic() + 3
            while not attempts and time.monotonic() < deadline:
                time.sleep(.02)
            self.assertTrue(attempts)
            self.assertEqual(root.wait(.2).state, JobState.CLEANUP_FAILED)
            self.assertEqual(worker_request_gate().snapshot()["in_flight"], 1)
            calls = sum(c.step for c in fixture.clients)
            permit.set()
            self.jobs.retry_cleanup(self.owner(), root.id)
            self.assertEqual(root.wait(3).state, JobState.FAILED)
            self.assertEqual(sum(c.step for c in fixture.clients), calls)
            self.assertEqual(worker_request_gate().snapshot()["in_flight"], 0)
            self.assertEqual(list(fixture.leases.iterdir()), [])
            self.assertEqual((fixture.root / "a.txt").read_text(), "alpha\n")

    @unittest.skipUnless(os.name == "posix", "POSIX native CLI fixture")
    def test_native_cli_root_exit_cleans_delayed_descendant_and_bounds_output(self):
        marker = self.root / "late-effect"
        child = "import time,pathlib;time.sleep(.7);pathlib.Path(" + repr(str(marker)) + ").touch()"
        script = "import subprocess,sys,json;subprocess.Popen([sys.executable,'-c'," + repr(child) + "]);sys.stderr.write('x'*2000000);print(json.dumps({'fixture':'ready'}))"
        backend, events = ClaudeBackend(), []
        root = self.jobs.begin(self.owner(), "turn")
        with root.activate():
            code, stderr = backend._run_cli([sys.executable, "-c", script], self.root,
                                           lambda record, _emit: events.append(record), lambda *_: None)
        root.finish()
        self.assertEqual(root.wait(3).state, JobState.SUCCEEDED)
        self.assertEqual(code, 0)
        self.assertLess(len(stderr), 17000)
        self.assertEqual(events, [{"fixture": "ready"}])
        self.assertTrue(backend.cleanup_report().released)
        time.sleep(.8)
        self.assertFalse(marker.exists())
