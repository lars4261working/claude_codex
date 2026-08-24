"""Scripted end-to-end tests for the Qwen writable-worker runtime."""

from __future__ import annotations

import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

from ccb.agent.client import StreamResult, ToolCall
from ccb.agent.concurrency import ClientRegistry, worker_request_gate
from ccb.agent.loop import LoopConfig
from ccb.agent.worker_runtime import QwenWorkerRuntime
from ccb.agent.workers import WorkerCoreError, WorkerLimits


def _git(root: Path, *argv: str) -> str:
    result = subprocess.run(
        ["git", *argv], cwd=root, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        check=True)
    return result.stdout


class _ScriptedWorkerClient:
    """Read, attempt one forbidden call, edit, then finish."""

    def __init__(self):
        self.step = 0
        self.closed = False
        self.requests = []
        self._lock = threading.Lock()

    def close(self):
        self.closed = True

    def stream(self, messages, *, tools=None, sampling=None, on_delta=None,
               on_reasoning=None):
        with self._lock:
            step = self.step
            self.step += 1
        self.requests.append({"messages": messages, "tools": tools})
        question = str(messages[1]["content"])
        target = "a.txt" if "a.txt" in question else "b.txt"
        old = "alpha\n" if target == "a.txt" else "beta\n"
        new = "ALPHA\n" if target == "a.txt" else "BETA\n"
        if step == 0:
            result = StreamResult(
                tool_calls=[ToolCall("guess", "run_bash",
                                     {"command": "touch escaped.txt"})],
                finish_reason="tool_calls")
        elif step == 1:
            result = StreamResult(
                tool_calls=[ToolCall("read", "read_file", {"path": target})],
                finish_reason="tool_calls")
        elif step == 2:
            result = StreamResult(
                tool_calls=[ToolCall("edit", "edit_file", {
                    "path": target, "old_text": old, "new_text": new,
                })], finish_reason="tool_calls")
        elif step == 3:
            result = StreamResult(text="已完成 scope 內修改。",
                                  finish_reason="stop")
        else:  # pragma: no cover - a regression should show the extra call
            raise AssertionError(f"unexpected worker model call {step}")
        if on_delta and result.text:
            on_delta(result.text)
        return result


class _BlockingWorkerClient:
    def __init__(self):
        self.timeout = 600.0
        self.entered = threading.Event()
        self.closed_event = threading.Event()

    def close(self):
        self.closed_event.set()

    @property
    def closed(self):
        return self.closed_event.is_set()

    def stream(self, *args, **kwargs):
        self.entered.set()
        self.closed_event.wait(5)
        raise RuntimeError("stream closed by deadline")


class QwenWorkerRuntimeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="ccb-runtime-test-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "repo"
        self.leases = Path(self.tmp.name) / "leases"
        self.root.mkdir()
        self.leases.mkdir()
        _git(self.root, "init", "-q")
        _git(self.root, "config", "user.email", "tests@example.invalid")
        _git(self.root, "config", "user.name", "ccb tests")
        (self.root / "a.txt").write_text("alpha\n", encoding="utf-8")
        (self.root / "b.txt").write_text("beta\n", encoding="utf-8")
        _git(self.root, "add", "--", ".")
        _git(self.root, "commit", "-qm", "base")
        worker_request_gate().configure(2)
        self.clients = []
        self.registry = ClientRegistry(join_timeout=1)

        def factory():
            client = _ScriptedWorkerClient()
            self.clients.append(client)
            return client

        self.runtime = QwenWorkerRuntime(
            self.root, client_factory=factory,
            client_registry=self.registry,
            parent_config=LoopConfig(
                max_iterations=8, turn_timeout=30,
                sampling={"max_tokens": 512,
                          "chat_template_kwargs": {"enable_thinking": False}},
                compact_notes=False),
            emit=lambda *_: None,
            worker_limits=WorkerLimits(
                patch_max_bytes=50_000, result_max_bytes=50_000),
            worker_timeout=30, temp_parent=self.leases,
        )

    def test_two_fresh_clients_isolate_then_publish_once(self):
        bundle, summary = self.runtime.launch({
            "task_1": "把 a.txt 內容改成大寫", "scope_1": "a.txt",
            "task_2": "把 b.txt 內容改成大寫", "scope_2": "b.txt",
            "independent": True,
        })

        self.assertTrue(bundle.mergeable, summary)
        self.assertEqual(len(self.clients), 2)
        self.assertIsNot(self.clients[0], self.clients[1])
        self.assertTrue(all(client.closed for client in self.clients))
        self.assertEqual((self.root / "a.txt").read_text(), "alpha\n")
        self.assertEqual((self.root / "b.txt").read_text(), "beta\n")
        self.assertFalse((self.root / "escaped.txt").exists())
        self.assertIn("worker_count=2", summary)
        self.assertIn("不保證", summary)
        for result in bundle.results:
            guessed = [item for item in result.evidence
                       if item.kind == "run_bash"]
            self.assertEqual(len(guessed), 1)
            self.assertFalse(guessed[0].ok)

        merged = self.runtime.merge(bundle)
        self.assertIn("原子合併 2 個路徑", merged)
        self.assertEqual((self.root / "a.txt").read_text(), "ALPHA\n")
        self.assertEqual((self.root / "b.txt").read_text(), "BETA\n")
        self.assertEqual(self.registry.snapshot()["clients"], 0)
        self.assertEqual(self.registry.snapshot()["workers"], 0)

    def test_bundle_is_single_use_at_runtime_boundary(self):
        bundle, _summary = self.runtime.launch({
            "task_1": "把 a.txt 內容改成大寫", "scope_1": "a.txt",
            "independent": True,
        })
        self.runtime.merge(bundle)
        with self.assertRaisesRegex(Exception, "已使用|重播|未知"):
            self.runtime.merge(bundle)

    def test_pre_stopped_runtime_merge_consumes_without_publication(self):
        bundle, _summary = self.runtime.launch({
            "task_1": "把 a.txt 內容改成大寫", "scope_1": "a.txt",
            "independent": True,
        })
        self.registry.stop()
        with self.assertRaisesRegex(Exception, "停止"):
            self.runtime.merge(bundle)
        self.assertEqual((self.root / "a.txt").read_text(), "alpha\n")
        replay = self.runtime.coordinator.merge(bundle.bundle_id)
        self.assertFalse(replay.ok)
        self.assertIn("已使用", replay.error)

    def test_parent_tool_channel_overflow_invalidates_bundle(self):
        runtime = QwenWorkerRuntime(
            self.root, client_factory=lambda: _ScriptedWorkerClient(),
            client_registry=ClientRegistry(join_timeout=1),
            parent_config=LoopConfig(
                max_iterations=8, turn_timeout=30, result_max_chars=600,
                sampling={"max_tokens": 512,
                          "chat_template_kwargs": {"enable_thinking": False}},
                compact_notes=False),
            emit=lambda *_: None,
            worker_limits=WorkerLimits(
                patch_max_bytes=50_000, result_max_bytes=50_000),
            worker_timeout=30, temp_parent=self.leases,
        )
        with self.assertRaisesRegex(WorkerCoreError, "完整顯示|不會截斷"):
            runtime.launch({
                "task_1": "把 a.txt 內容改成大寫", "scope_1": "a.txt",
                "independent": True,
            })
        self.assertEqual((self.root / "a.txt").read_text(), "alpha\n")

    def test_worker_wall_timeout_closes_a_blocked_stream(self):
        blocked = _BlockingWorkerClient()
        runtime = QwenWorkerRuntime(
            self.root, client_factory=lambda: blocked,
            client_registry=ClientRegistry(join_timeout=1),
            parent_config=LoopConfig(max_iterations=8, turn_timeout=30),
            emit=lambda *_: None,
            worker_limits=WorkerLimits(
                patch_max_bytes=50_000, result_max_bytes=50_000),
            worker_timeout=10, temp_parent=self.leases,
        )
        # Production config is clamped to >=10s.  Shorten only this scripted test
        # so it proves the same watchdog path without slowing the offline suite.
        runtime.worker_timeout = 0.15
        started = threading.Event()

        def launch():
            started.set()
            return runtime.launch({
                "task_1": "把 a.txt 內容改成大寫", "scope_1": "a.txt",
                "independent": True,
            })

        before = time.monotonic()
        bundle, _summary = launch()
        elapsed = time.monotonic() - before
        self.assertTrue(started.is_set())
        self.assertTrue(blocked.entered.is_set())
        self.assertTrue(blocked.closed)
        self.assertLess(elapsed, 2)
        self.assertFalse(bundle.mergeable)
        self.assertIn("牆鐘", bundle.results[0].error)
        self.assertEqual((self.root / "a.txt").read_text(), "alpha\n")
        self.assertEqual(
            sum(1 for line in _git(self.root, "worktree", "list", "--porcelain").splitlines()
                if line.startswith("worktree ")), 1)

    def test_stop_closes_two_runtime_clients_and_cleans_worktrees(self):
        blocked = [_BlockingWorkerClient(), _BlockingWorkerClient()]
        factory_lock = threading.Lock()

        def factory():
            with factory_lock:
                return blocked.pop(0)

        clients = ClientRegistry(join_timeout=1)
        runtime = QwenWorkerRuntime(
            self.root, client_factory=factory, client_registry=clients,
            parent_config=LoopConfig(max_iterations=8, turn_timeout=30),
            emit=lambda *_: None,
            worker_limits=WorkerLimits(
                patch_max_bytes=50_000, result_max_bytes=50_000),
            worker_timeout=10, temp_parent=self.leases,
        )
        original_clients = list(blocked)
        box = {}

        def run_bundle():
            box["value"] = runtime.launch({
                "task_1": "改 a", "scope_1": "a.txt",
                "task_2": "改 b", "scope_2": "b.txt",
                "independent": True,
            })

        thread = threading.Thread(target=run_bundle, name="runtime-parent-test")
        thread.start()
        self.assertTrue(all(client.entered.wait(2) for client in original_clients))
        report = clients.stop(join_timeout=1)
        thread.join(2)

        self.assertFalse(thread.is_alive())
        self.assertEqual(report.clients_closed, 2)
        self.assertEqual(report.workers_seen, 2)
        self.assertTrue(all(client.closed for client in original_clients))
        bundle, _summary = box["value"]
        self.assertTrue(all(result.status == "stopped"
                            for result in bundle.results))
        self.assertEqual((self.root / "a.txt").read_text(), "alpha\n")
        self.assertEqual((self.root / "b.txt").read_text(), "beta\n")
        self.assertEqual(_git(self.root, "status", "--porcelain"), "")
        self.assertEqual(
            sum(1 for line in _git(self.root, "worktree", "list", "--porcelain").splitlines()
                if line.startswith("worktree ")), 1)


if __name__ == "__main__":
    unittest.main()
