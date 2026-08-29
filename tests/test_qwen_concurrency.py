"""Cancellation races and MLX worker request-concurrency regression tests."""

from __future__ import annotations

import tempfile
import threading
import time
import unittest
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ccb.agent.concurrency import (
    ClientRegistry,
    RegistryStopped,
    WorkerRequestGate,
    clamp_worker_concurrency,
    worker_request_gate,
)
from ccb.chat.backends import (
    BackendError,
    QwenBackend,
    _QwenServerManager,
    qwen_status,
)


class _FakeClient:
    def __init__(self):
        self._lock = threading.Lock()
        self.close_count = 0
        self.request_count = 0

    def close(self):
        with self._lock:
            self.close_count += 1

    def request(self):
        with self._lock:
            self.request_count += 1


class ClientRegistryTest(unittest.TestCase):
    def test_stopped_registry_rearms_only_after_previous_turn_quiesces(self):
        registry = ClientRegistry(join_timeout=0.5)
        active = _FakeClient()
        self.assertIsNotNone(registry.register_client(active, role="parent"))
        registry.stop()
        self.assertTrue(registry.stopped)
        self.assertTrue(registry.begin_turn())
        self.assertFalse(registry.stopped)
        registry.end_turn()

        client = _FakeClient()
        self.assertTrue(registry.begin_turn())
        token = registry.register_client(client, role="parent")
        self.assertIsNotNone(token)
        self.assertFalse(registry.begin_turn())
        registry.unregister_client(token)
        registry.end_turn()
        self.assertTrue(registry.begin_turn())
        registry.end_turn()

    def test_idle_stop_is_one_shot_and_does_not_poison_future_turns(self):
        registry = ClientRegistry()
        self.assertTrue(registry.begin_turn())
        registry.end_turn()
        registry.stop()
        self.assertFalse(registry.begin_turn(), "pre-start stop must cancel one admission")
        self.assertTrue(registry.begin_turn(), "later turn must re-arm after idle stop")
        registry.end_turn()

    def test_stop_closes_parent_and_workers_and_rejects_late_client(self):
        registry = ClientRegistry(join_timeout=0.5)
        clients = [_FakeClient(), _FakeClient(), _FakeClient()]
        self.assertIsNotNone(registry.register_client(clients[0], role="parent"))
        self.assertIsNotNone(registry.register_client(clients[1], role="worker"))

        report = registry.stop()
        self.assertEqual(report.clients_closed, 2)
        self.assertEqual([client.close_count for client in clients[:2]], [1, 1])
        self.assertIsNone(registry.register_client(clients[2], role="worker"))
        self.assertEqual(clients[2].close_count, 1)
        self.assertEqual(registry.stop().clients_closed, 0)
        self.assertEqual([client.close_count for client in clients], [1, 1, 1])

    def test_client_creation_racing_with_stop_never_issues_request(self):
        registry = ClientRegistry(join_timeout=0.5)
        constructed = threading.Event()
        proceed = threading.Event()
        client = _FakeClient()
        box = {}

        def creator():
            constructed.set()              # constructor has returned
            proceed.wait(1)
            token = registry.register_client(client, role="worker")
            box["token"] = token
            if token is not None:           # the mandatory request boundary
                client.request()

        thread = threading.Thread(target=creator)
        thread.start()
        self.assertTrue(constructed.wait(1))
        registry.stop()
        proceed.set()
        thread.join(1)

        self.assertIsNone(box["token"])
        self.assertEqual(client.close_count, 1)
        self.assertEqual(client.request_count, 0)

    def test_stop_joins_registered_worker_and_runs_cleanup_once(self):
        registry = ClientRegistry(join_timeout=1)
        cleaned = []

        def target():
            try:
                registry.stop_event.wait(1)
            finally:
                registry.finish_worker()

        thread = threading.Thread(target=target, name="worker-one")
        self.assertTrue(registry.start_worker(
            thread, worker_id="w1", cleanup=lambda: cleaned.append("w1")))
        report = registry.stop()

        self.assertFalse(thread.is_alive())
        self.assertEqual(report.workers_seen, 1)
        self.assertEqual(report.workers_alive, 0)
        self.assertEqual(cleaned, ["w1"])
        registry.stop()                    # idempotent stop does not clean twice
        self.assertEqual(cleaned, ["w1"])

    def test_executor_thread_registration_loses_stop_race_cleanly(self):
        registry = ClientRegistry(join_timeout=0.5)
        registry.stop()
        cleaned = []
        admitted = []

        def task():
            admitted.append(registry.register_worker(
                cleanup=lambda: cleaned.append("executor")))
            if admitted[-1]:
                registry.finish_worker()

        thread = threading.Thread(target=task, name="pool-thread")
        thread.start()
        thread.join(1)
        self.assertEqual(admitted, [False])
        self.assertEqual(cleaned, ["executor"])

    def test_active_executor_thread_is_snapshotted_joined_and_cleaned(self):
        registry = ClientRegistry(join_timeout=1)
        registered = threading.Event()
        cleaned = []
        admitted_box = []

        def task():
            admitted = registry.register_worker(
                worker_id="pool-1", cleanup=lambda: cleaned.append("pool-1"))
            admitted_box.append(admitted)
            if not admitted:
                registered.set()
                return
            try:
                registered.set()
                registry.stop_event.wait(1)
            finally:
                registry.finish_worker()

        thread = threading.Thread(target=task, name="executor-owned")
        thread.start()                         # executor owns startup
        self.assertTrue(registered.wait(1))
        report = registry.stop()
        thread.join(1)
        self.assertEqual(admitted_box, [True])
        self.assertFalse(thread.is_alive())
        self.assertEqual(report.workers_seen, 1)
        self.assertEqual(report.workers_alive, 0)
        self.assertEqual(cleaned, ["pool-1"])

    def test_qwen_backend_closes_client_created_after_stop(self):
        backend = QwenBackend()
        client = _FakeClient()

        def create_client(*_args, **_kwargs):
            backend.stop()                  # wins between constructor and register
            return client

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch("ccb.chat.backends._QWEN_MANAGER.ensure",
                           return_value=("http://127.0.0.1:18766", False)), \
                mock.patch("ccb.chat.backends.MlxClient",
                           side_effect=create_client):
            result = backend.run(
                "只回覆測試", None, None, tmp,
                {"qwen": {"qwen_tools": False,
                          "qwen_writable_workers": False}},
                lambda *_args: None)

        self.assertFalse(result["ok"])
        self.assertIn("停止", result["error"])
        self.assertEqual(client.close_count, 1)
        self.assertEqual(client.request_count, 0)

    def test_qwen_backend_stop_cancels_owned_server_startup(self):
        backend = QwenBackend()
        manager = _QwenServerManager()
        spawned = threading.Event()
        allow_health = threading.Event()
        proc = mock.MagicMock()
        proc.poll.return_value = None
        result_box = {}

        def fake_health(_base_url):
            return allow_health.is_set()

        def fake_popen(*_args, **_kwargs):
            spawned.set()
            return proc

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            python = root / "python"
            python.touch()
            model = root / "model"
            model.mkdir()
            options = {"qwen": {
                "qwen_tools": False,
                "qwen_base_url": "http://127.0.0.1:18766",
                "qwen_auto_start": True,
                "qwen_model_path": str(model),
                "qwen_python": str(python),
                "qwen_server": "mlx_lm",
                "qwen_start_timeout": 5,
            }}

            def run_backend():
                result_box["result"] = backend.run(
                    "只回覆測試", None, None, tmp, options,
                    lambda *_args: None)

            with mock.patch("ccb.chat.backends._QWEN_MANAGER", manager), \
                    mock.patch("ccb.chat.backends._qwen_health",
                               side_effect=fake_health), \
                    mock.patch("ccb.chat.backends.subprocess.Popen",
                               side_effect=fake_popen), \
                    mock.patch(
                        "ccb.chat.backends._CLIBackend._signal_group") as signal_group:
                thread = threading.Thread(target=run_backend)
                thread.start()
                self.assertTrue(spawned.wait(1))
                backend.stop()
                thread.join(0.75)
                alive_after_stop = thread.is_alive()

                # Lets the unfixed implementation leave its health loop so the
                # regression test fails without leaking a background thread.
                allow_health.set()
                thread.join(2)
                cancel_signal_count = signal_group.call_count
                status_after_stop = manager.concurrency_status()
                manager.shutdown()

        self.assertFalse(thread.is_alive())
        self.assertFalse(alive_after_stop,
                         "stop must interrupt the model-startup health loop")
        self.assertEqual(result_box["result"]["error"], "已由使用者停止")
        self.assertGreaterEqual(cancel_signal_count, 1)
        self.assertEqual(status_after_stop["concurrency_source"], "unavailable")
        self.assertEqual(status_after_stop["effective_request_concurrency"], 1)


class WorkerRequestGateTest(unittest.TestCase):
    def test_config_is_hard_clamped_to_one_or_two(self):
        self.assertEqual(clamp_worker_concurrency(None), 2)
        self.assertEqual(clamp_worker_concurrency(-10), 1)
        self.assertEqual(clamp_worker_concurrency(999), 2)
        self.assertEqual(clamp_worker_concurrency("1"), 1)
        self.assertEqual(clamp_worker_concurrency("bad"), 2)

    def test_no_more_than_two_worker_requests_are_in_flight(self):
        gate = WorkerRequestGate(2)
        release = threading.Event()
        entered = []
        entered_lock = threading.Lock()

        def request(index):
            with gate.slot(timeout=2):
                with entered_lock:
                    entered.append(index)
                release.wait(2)

        threads = [threading.Thread(target=request, args=(index,))
                   for index in range(3)]
        for thread in threads:
            thread.start()

        deadline = time.time() + 1
        while time.time() < deadline and gate.snapshot()["in_flight"] < 2:
            time.sleep(0.01)
        self.assertEqual(gate.snapshot()["in_flight"], 2)
        time.sleep(0.05)
        self.assertEqual(len(entered), 2, "第三個 request 必須留在 gate 外")

        release.set()
        for thread in threads:
            thread.join(2)
        self.assertTrue(all(not thread.is_alive() for thread in threads))
        status = gate.snapshot()
        self.assertEqual(status["peak_in_flight"], 2)
        self.assertEqual(status["total_acquired"], 3)

    def test_waiting_request_observes_shared_stop(self):
        gate = WorkerRequestGate(1)
        stop = threading.Event()
        holder_entered = threading.Event()
        release_holder = threading.Event()
        rejected = []

        def holder():
            with gate.slot(timeout=1):
                holder_entered.set()
                release_holder.wait(1)

        def waiter():
            try:
                with gate.slot(stop_event=stop, timeout=1):
                    rejected.append(False)
            except RegistryStopped:
                rejected.append(True)

        first = threading.Thread(target=holder)
        second = threading.Thread(target=waiter)
        first.start()
        self.assertTrue(holder_entered.wait(1))
        second.start()
        time.sleep(0.05)
        stop.set()
        second.join(1)
        release_holder.set()
        first.join(1)
        self.assertEqual(rejected, [True])


class QwenServerConcurrencyTest(unittest.TestCase):
    def tearDown(self):
        # Manager tests intentionally reconfigure the process-global gate.
        worker_request_gate().configure(2)

    @staticmethod
    def _cfg(root: Path, flavor: str, concurrency=2) -> dict:
        python = root / "python"
        python.touch()
        model = root / "model"
        model.mkdir()
        return {
            "qwen_base_url": "http://127.0.0.1:18766",
            "qwen_auto_start": True,
            "qwen_model_path": str(model),
            "qwen_python": str(python),
            "qwen_vlm_python": str(python),
            "qwen_server": flavor,
            "qwen_start_timeout": 5,
            "qwen_worker_request_concurrency": concurrency,
        }

    def _owned_start_command(self, flavor: str, concurrency=99):
        with tempfile.TemporaryDirectory() as tmp:
            manager = _QwenServerManager()
            proc = mock.MagicMock()
            proc.poll.return_value = None
            cfg = self._cfg(Path(tmp), flavor, concurrency)
            with mock.patch("ccb.chat.backends._qwen_health",
                            side_effect=[False, False, True]), \
                    mock.patch("ccb.chat.backends.subprocess.Popen",
                               return_value=proc) as popen:
                base, started = manager.ensure(cfg)
            command = popen.call_args.args[0]
            status = manager.concurrency_status()
            manager._close_log()
            manager.proc = None
            manager._owned = False
            return base, started, command, status

    @staticmethod
    def _seed_stale_verified_server(manager: _QwenServerManager) -> None:
        """Model a previously healthy owned server which has since exited."""
        dead_proc = mock.MagicMock()
        dead_proc.poll.return_value = 1
        manager.proc = dead_proc
        manager._owned = True
        manager._key = ("stale",)
        with manager._lock:
            manager._set_concurrency_locked(
                2, verified=True, source="ccb-owned-live",
                flavor="mlx_vlm", native_cap=2)

    def assert_manager_failed_closed(self, manager: _QwenServerManager):
        status = manager.concurrency_status()
        self.assertEqual(status["effective_request_concurrency"], 1)
        self.assertEqual(status["native_request_concurrency"], 1)
        self.assertFalse(status["native_concurrency_verified"])
        self.assertEqual(status["concurrency_source"], "unavailable")
        self.assertIsNone(status["server_flavor"])
        self.assertEqual(status["worker_gate"]["effective_cap"], 1)
        self.assertEqual(worker_request_gate().snapshot()["effective_cap"], 1)

    def test_waiting_for_startup_lock_observes_turn_stop(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = _QwenServerManager()
            cfg = self._cfg(Path(tmp), "mlx_lm", 2)
            stop_event = threading.Event()
            reached_health = threading.Event()
            error_box = {}

            def unavailable(_base_url):
                reached_health.set()
                return False

            def ensure_in_thread():
                try:
                    manager.ensure(cfg, stop_event=stop_event)
                except Exception as exc:  # noqa: BLE001 - captured for assertion
                    error_box["error"] = exc

            manager._lock.acquire()
            try:
                with mock.patch("ccb.chat.backends._qwen_health",
                                side_effect=unavailable), \
                        mock.patch("ccb.chat.backends.subprocess.Popen") as popen:
                    thread = threading.Thread(target=ensure_in_thread)
                    thread.start()
                    self.assertTrue(reached_health.wait(1))
                    stop_event.set()
                    thread.join(0.5)
                self.assertFalse(thread.is_alive())
                self.assertIsInstance(error_box.get("error"), BackendError)
                self.assertIn("停止", str(error_box["error"]))
                popen.assert_not_called()
            finally:
                manager._lock.release()

    def test_stop_racing_with_healthy_owned_server_preserves_service(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = _QwenServerManager()
            cfg = self._cfg(Path(tmp), "mlx_lm", 2)
            proc = mock.MagicMock()
            proc.poll.return_value = None
            manager.proc = proc
            manager._owned = True
            stop_event = threading.Event()

            def healthy_then_stop(_base_url):
                stop_event.set()
                return True

            with mock.patch("ccb.chat.backends._qwen_health",
                            side_effect=healthy_then_stop), \
                    mock.patch(
                        "ccb.chat.backends._CLIBackend._signal_group") as signal_group:
                with self.assertRaisesRegex(BackendError, "停止"):
                    manager.ensure(cfg, stop_event=stop_event)

            signal_group.assert_not_called()
            self.assertIs(manager.proc, proc)
            self.assertTrue(manager._owned)
            manager.proc = None
            manager._owned = False

    def test_owned_mlx_lm_has_two_layer_native_cap(self):
        _base, started, command, status = self._owned_start_command("mlx_lm")
        self.assertTrue(started)
        self.assertEqual(command[command.index("--decode-concurrency") + 1], "2")
        self.assertEqual(command[command.index("--prompt-concurrency") + 1], "2")
        self.assertEqual(status["effective_request_concurrency"], 2)
        self.assertTrue(status["native_concurrency_verified"])

    def test_owned_mlx_vlm_has_continuous_batch_cap(self):
        _base, started, command, status = self._owned_start_command("mlx_vlm")
        self.assertTrue(started)
        self.assertEqual(command[command.index("--max-num-seqs") + 1], "2")
        self.assertEqual(status["effective_request_concurrency"], 2)
        self.assertTrue(status["native_concurrency_verified"])

    def test_owned_mlx_6bit_uses_selected_model_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = self._cfg(root, "mlx_vlm", 2)
            model = root / "Qwen3.8-27B-MLX-6bit"
            model.mkdir()
            cfg.update({
                "qwen_model_variant": "mlx_6bit",
                "qwen_mlx_6bit_path": str(model),
            })
            manager = _QwenServerManager()
            proc = mock.MagicMock()
            proc.poll.return_value = None
            with mock.patch("ccb.chat.backends._qwen_health",
                            side_effect=[False, False, True]), \
                    mock.patch("ccb.chat.backends.subprocess.Popen",
                               return_value=proc) as popen:
                _base, started = manager.ensure(cfg)
            command = popen.call_args.args[0]
            status = manager.concurrency_status()
            manager._close_log()
            manager.proc = None
            manager._owned = False

        self.assertTrue(started)
        self.assertEqual(command[command.index("--model") + 1], str(model))
        # mlx_vlm 不再直接啟動：中間隔一層 launcher 判斷 checkpoint 的 RMSNorm
        # 慣例（見 ccb/chat/vlm_launcher.py），其餘參數必須原樣轉發。
        self.assertTrue(command[1].endswith("vlm_launcher.py"), command)
        self.assertTrue(Path(command[1]).is_file(), f"launcher 不存在：{command[1]}")
        self.assertNotIn("-m", command)
        self.assertEqual(command[command.index("--max-num-seqs") + 1], "2")
        self.assertEqual(status["server_flavor"], "mlx_vlm")
        self.assertTrue(status["native_concurrency_verified"])

    def test_missing_selected_mlx_directory_has_an_actionable_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = self._cfg(root, "mlx_vlm", 2)
            cfg.update({
                "qwen_model_variant": "mlx_8bit",
                "qwen_mlx_8bit_path": str(root / "missing-MLX-8bit"),
            })
            with mock.patch("ccb.chat.backends._qwen_health", return_value=False), \
                    mock.patch("ccb.chat.backends.subprocess.Popen") as popen:
                with self.assertRaisesRegex(BackendError, "MLX 8-bit 模型目錄"):
                    _QwenServerManager().ensure(cfg)
            popen.assert_not_called()

    def test_external_server_is_conservatively_reduced_to_one(self):
        manager = _QwenServerManager()
        with mock.patch("ccb.chat.backends._qwen_health", return_value=True):
            base, started = manager.ensure({
                "qwen_base_url": "http://127.0.0.1:18766",
                "qwen_server": "mlx_vlm",
            })
        self.assertFalse(started)
        self.assertEqual(base, "http://127.0.0.1:18766")
        status = manager.concurrency_status()
        self.assertEqual(status["effective_request_concurrency"], 1)
        self.assertFalse(status["native_concurrency_verified"])
        self.assertEqual(status["concurrency_source"], "external-unverified")
        self.assertEqual(worker_request_gate().snapshot()["effective_cap"], 1)

    def test_owned_healthy_server_reuses_only_exact_startup_tuple(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._cfg(Path(tmp), "mlx_lm", 2)
            manager = _QwenServerManager()
            proc = mock.MagicMock()
            proc.poll.return_value = None
            manager.proc = proc
            manager._owned = True
            manager._key = (
                cfg["qwen_base_url"],
                str(Path(cfg["qwen_model_path"]).resolve()),
                str(Path(cfg["qwen_python"]).resolve()),
                "mlx_lm", 2,
            )
            manager._native_request_concurrency = 2
            with mock.patch("ccb.chat.backends._qwen_health", return_value=True), \
                    mock.patch("ccb.chat.backends.subprocess.Popen") as popen:
                _base, started = manager.ensure(cfg)
            self.assertFalse(started)
            popen.assert_not_called()
            self.assertEqual(manager.concurrency_status()[
                "effective_request_concurrency"], 2)
            manager.proc = None
            manager._owned = False

    def test_owned_healthy_server_restarts_after_config_drift(self):
        variants = ("concurrency", "model", "python", "flavor")
        for variant in variants:
            with self.subTest(variant=variant), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                cfg = self._cfg(root, "mlx_lm", 2)
                old_key = (
                    cfg["qwen_base_url"],
                    str(Path(cfg["qwen_model_path"]).resolve()),
                    str(Path(cfg["qwen_python"]).resolve()),
                    "mlx_lm", 2,
                )
                if variant == "concurrency":
                    cfg["qwen_worker_request_concurrency"] = 1
                elif variant == "model":
                    model = root / "model-b"
                    model.mkdir()
                    cfg["qwen_model_path"] = str(model)
                elif variant == "python":
                    python = root / "python-b"
                    python.touch()
                    cfg["qwen_python"] = str(python)
                else:
                    cfg["qwen_server"] = "mlx_vlm"

                manager = _QwenServerManager()
                old_proc = mock.MagicMock()
                old_proc.poll.return_value = None
                new_proc = mock.MagicMock()
                new_proc.poll.return_value = None
                manager.proc = old_proc
                manager._owned = True
                manager._key = old_key
                manager._native_request_concurrency = 2
                with mock.patch("ccb.chat.backends._qwen_health",
                                side_effect=[True, False, True]), \
                        mock.patch("ccb.chat.backends.subprocess.Popen",
                                   return_value=new_proc) as popen, \
                        mock.patch("ccb.chat.backends._CLIBackend._signal_group") as signal_group:
                    _base, started = manager.ensure(cfg)
                self.assertTrue(started)
                popen.assert_called_once()
                signal_group.assert_called()
                expected_flavor = "mlx_vlm" if variant == "flavor" else "mlx_lm"
                self.assertEqual(manager.concurrency_status()["server_flavor"],
                                 expected_flavor)
                manager._close_log()
                manager.proc = None
                manager._owned = False

    def test_observer_config_drift_never_shuts_down_owned_server(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._cfg(Path(tmp), "mlx_lm", 2)
            cfg["qwen_auto_start"] = False
            manager = _QwenServerManager()
            proc = mock.MagicMock()
            proc.poll.return_value = None
            manager.proc = proc
            manager._owned = True
            manager._key = (
                cfg["qwen_base_url"],
                str(Path(cfg["qwen_model_path"]).resolve()),
                str(Path(cfg["qwen_python"]).resolve()),
                "mlx_vlm", 2,
            )
            manager._native_request_concurrency = 2
            with mock.patch("ccb.chat.backends._qwen_health", return_value=True), \
                    mock.patch("ccb.chat.backends._CLIBackend._signal_group") as signal_group:
                with self.assertRaisesRegex(Exception, "保留現有服務"):
                    manager.ensure(cfg)
            signal_group.assert_not_called()
            self.assertIs(manager.proc, proc)
            self.assertTrue(manager._owned)
            manager.proc = None
            manager._owned = False

    def test_unsupported_native_flag_early_exit_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = _QwenServerManager()
            self._seed_stale_verified_server(manager)
            proc = mock.MagicMock()
            proc.poll.return_value = 2
            cfg = self._cfg(Path(tmp), "mlx_vlm", 2)
            detail = "error: unrecognized arguments: --max-num-seqs 2"
            with mock.patch("ccb.chat.backends._qwen_health",
                            side_effect=[False, False, False]), \
                    mock.patch("ccb.chat.backends.subprocess.Popen",
                               return_value=proc), \
                    mock.patch.object(manager, "_log_tail",
                                      return_value=detail):
                with self.assertRaisesRegex(BackendError, "max-num-seqs"):
                    manager.ensure(cfg)
            self.assert_manager_failed_closed(manager)
            self.assertIsNone(manager.proc)
            self.assertFalse(manager._owned)

    def test_generic_server_early_exit_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = _QwenServerManager()
            self._seed_stale_verified_server(manager)
            proc = mock.MagicMock()
            proc.poll.return_value = 1
            cfg = self._cfg(Path(tmp), "mlx_lm", 2)
            with mock.patch("ccb.chat.backends._qwen_health",
                            side_effect=[False, False, False]), \
                    mock.patch("ccb.chat.backends.subprocess.Popen",
                               return_value=proc), \
                    mock.patch.object(manager, "_log_tail",
                                      return_value="model load failed"):
                with self.assertRaisesRegex(BackendError, "model load failed"):
                    manager.ensure(cfg)
            self.assert_manager_failed_closed(manager)

    def test_popen_failure_clears_stale_verified_cap(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = _QwenServerManager()
            self._seed_stale_verified_server(manager)
            cfg = self._cfg(Path(tmp), "mlx_lm", 2)
            with mock.patch("ccb.chat.backends._qwen_health",
                            side_effect=[False, False]), \
                    mock.patch("ccb.chat.backends.subprocess.Popen",
                               side_effect=OSError("spawn denied")):
                with self.assertRaisesRegex(BackendError, "spawn denied"):
                    manager.ensure(cfg)
            self.assert_manager_failed_closed(manager)
            self.assertIsNone(manager.proc)
            self.assertFalse(manager._owned)

    def test_start_timeout_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = _QwenServerManager()
            self._seed_stale_verified_server(manager)
            proc = mock.MagicMock()
            proc.poll.return_value = None
            cfg = self._cfg(Path(tmp), "mlx_lm", 2)
            with mock.patch("ccb.chat.backends._qwen_health",
                            side_effect=[False, False]), \
                    mock.patch("ccb.chat.backends.subprocess.Popen",
                               return_value=proc), \
                    mock.patch("ccb.chat.backends.time.time",
                               side_effect=[100.0, 106.0]), \
                    mock.patch.object(manager, "_log_tail", return_value=""), \
                    mock.patch("ccb.chat.backends._CLIBackend._signal_group"):
                with self.assertRaisesRegex(BackendError, "5 秒內未就緒"):
                    manager.ensure(cfg)
            self.assert_manager_failed_closed(manager)

    def test_public_qwen_status_exposes_concurrency_fields(self):
        manager = _QwenServerManager()
        with mock.patch("ccb.chat.backends._qwen_health", return_value=True):
            manager.ensure({
                "qwen_base_url": "http://127.0.0.1:18766",
                "qwen_server": "mlx_vlm",
            })
        with mock.patch("ccb.chat.backends._QWEN_MANAGER", manager):
            status = qwen_status()
        self.assertFalse(status["running"])
        self.assertEqual(status["effective_request_concurrency"], 1)
        self.assertEqual(status["native_request_concurrency"], 1)
        self.assertFalse(status["native_concurrency_verified"])
        self.assertEqual(status["concurrency_source"], "external-unverified")
        self.assertEqual(status["server_flavor"], "mlx_vlm")
        self.assertEqual(status["worker_gate"]["effective_cap"], 1)


if __name__ == "__main__":
    unittest.main()
