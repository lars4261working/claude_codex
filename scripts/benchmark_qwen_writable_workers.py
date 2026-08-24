#!/usr/bin/env python3
"""Opt-in live benchmark for Qwen writable workers.

This script starts a ccb-owned MLX server with a verified native request cap of
two, gives two fresh model clients disjoint one-file edits, and validates the
single-use parent publication contract.  It is intentionally excluded from the
offline unittest suite because it loads the real local model.

The configured endpoint must be unused.  A healthy externally owned service is
never stopped or relabelled by this script; the benchmark fails closed instead.
"""

from __future__ import annotations

import argparse
import importlib.metadata
import json
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from ccb.agent.client import MlxClient  # noqa: E402
from ccb.agent.concurrency import ClientRegistry, worker_request_gate  # noqa: E402
from ccb.agent.git_safety import SAFE_GIT_PREFIX, safe_git_env  # noqa: E402
from ccb.agent.loop import LoopConfig  # noqa: E402
from ccb.agent.worker_runtime import QwenWorkerRuntime  # noqa: E402
from ccb.agent.workers import WorkerLimits  # noqa: E402
from ccb.chat.backends import _QwenServerManager  # noqa: E402
from ccb.config import Project  # noqa: E402


def _git(root: Path, *argv: str) -> str:
    result = subprocess.run(
        [*SAFE_GIT_PREFIX, *argv], cwd=root, env=safe_git_env(),
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, timeout=30, check=True,
    )
    return result.stdout


def _package_version(name: str) -> str:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return "not-installed-in-benchmark-python"


def _interpreter_package_version(python_path: str, name: str) -> str:
    code = (
        "import importlib.metadata,sys; "
        "\ntry: print(importlib.metadata.version(sys.argv[1]))"
        "\nexcept importlib.metadata.PackageNotFoundError: print('not-installed')"
    )
    try:
        result = subprocess.run(
            [python_path, "-c", code, name], stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            timeout=30, check=False,
        )
        return (result.stdout or "").strip() or "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


class StreamTracker:
    """Counts real overlapping ``MlxClient.stream`` HTTP calls."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.active = 0
        self.peak = 0
        self.total = 0
        self.clients_created = 0

    def client_created(self) -> None:
        with self._lock:
            self.clients_created += 1

    def enter(self) -> None:
        with self._lock:
            self.active += 1
            self.total += 1
            self.peak = max(self.peak, self.active)

    def leave(self) -> None:
        with self._lock:
            self.active -= 1

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "active": self.active,
                "peak": self.peak,
                "total": self.total,
                "clients_created": self.clients_created,
            }


class TrackedMlxClient(MlxClient):
    def __init__(self, *args, tracker: StreamTracker, **kwargs) -> None:
        self._tracker = tracker
        super().__init__(*args, **kwargs)
        tracker.client_created()

    def stream(self, *args, **kwargs):
        self._tracker.enter()
        try:
            return super().stream(*args, **kwargs)
        finally:
            self._tracker.leave()


def _worktree_count(root: Path) -> int:
    return sum(
        line.startswith("worktree ")
        for line in _git(root, "worktree", "list", "--porcelain").splitlines()
    )


def _make_repo(root: Path) -> None:
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "benchmark@example.invalid")
    _git(root, "config", "user.name", "ccb live benchmark")
    (root / "a.txt").write_text("alpha\n", encoding="utf-8")
    (root / "b.txt").write_text("beta\n", encoding="utf-8")
    (root / "test_content.py").write_text(
        "import unittest\n"
        "from pathlib import Path\n\n"
        "class ContentTest(unittest.TestCase):\n"
        "    def test_worker_results(self):\n"
        "        root = Path(__file__).parent\n"
        "        self.assertEqual((root / 'a.txt').read_text(), 'ALPHA\\n')\n"
        "        self.assertEqual((root / 'b.txt').read_text(), 'BETA\\n')\n",
        encoding="utf-8",
    )
    _git(root, "add", "--", ".")
    _git(root, "commit", "-qm", "benchmark base")


def _result_record(result) -> dict:
    return {
        "worker_id": result.worker_id,
        "assignment_id": result.assignment_id,
        "status": result.status,
        "error": result.error,
        "changed_paths": list(result.changed_paths),
        "patch_sha256": result.patch_sha256,
        "metrics": {
            "elapsed_seconds": result.metrics.elapsed_seconds,
            "model_rounds": result.metrics.model_rounds,
            "tool_calls": result.metrics.tool_calls,
            "input_tokens": result.metrics.input_tokens,
            "output_tokens": result.metrics.output_tokens,
        },
    }


def run_benchmark(config_root: Path, *, allow_external_serial: bool = False) -> dict:
    cfg = dict(Project(config_root).config)
    cfg.update({
        "qwen_auto_start": True,
        "qwen_enable_thinking": False,
        "qwen_max_tokens": 512,
        "qwen_worker_request_concurrency": 2,
    })
    flavor = str(cfg.get("qwen_server") or "mlx_lm")
    model_path = str(Path(str(cfg.get("qwen_model_path") or "")).expanduser())
    manager = _QwenServerManager()
    tracker = StreamTracker()
    registry = ClientRegistry(join_timeout=5)
    started_at = datetime.now().astimezone().isoformat()
    report: dict = {
        "schema_version": 1,
        "started_at": started_at,
        "status": "failed",
        "config": {
            "mode": ("external-serial-fallback" if allow_external_serial
                     else "owned-native-cap-two"),
            "server_flavor": flavor,
            "base_url": cfg.get("qwen_base_url"),
            "model_path": model_path,
            "request_concurrency": 2,
            "thinking": False,
            "max_tokens": 512,
        },
        "versions": {
            "python": sys.version.split()[0],
            "ccb": _package_version("ccb"),
        },
    }
    try:
        startup_begin = time.monotonic()
        base_url, newly_started = manager.ensure(cfg)
        startup_seconds = time.monotonic() - startup_begin
        server_status = manager.status()
        server_argv = list(getattr(manager.proc, "args", ()) or ())
        python_key = "qwen_vlm_python" if flavor == "mlx_vlm" else "qwen_python"
        server_python = str(cfg.get(python_key) or "")
        package_name = "mlx-vlm" if flavor == "mlx_vlm" else "mlx-lm"
        report["versions"][package_name] = _interpreter_package_version(
            server_python, package_name)
        report["server"] = {
            "endpoint_healthy": True,
            "newly_started_and_owned": newly_started,
            "startup_seconds": startup_seconds,
            "argv": server_argv,
            "status": server_status,
        }
        if not newly_started and not allow_external_serial:
            raise RuntimeError(
                "configured endpoint is already served externally; "
                "benchmark refuses to stop or relabel it")
        expected_stream_peak = 2
        if allow_external_serial:
            if newly_started:
                raise RuntimeError(
                    "external-serial mode unexpectedly owns the server; "
                    "rerun without --allow-external-serial")
            if server_status.get("native_concurrency_verified"):
                raise RuntimeError("external server was unexpectedly marked verified")
            if server_status.get("effective_request_concurrency") != 1:
                raise RuntimeError("external server did not fail closed to serial")
            expected_stream_peak = 1
        else:
            if not server_status.get("native_concurrency_verified"):
                raise RuntimeError("MLX native request concurrency was not verified")
            if server_status.get("effective_request_concurrency") != 2:
                raise RuntimeError("effective worker request concurrency is not two")

        def client_factory() -> TrackedMlxClient:
            return TrackedMlxClient(
                base_url, timeout=600, flavor=flavor,
                model=(model_path if flavor == "mlx_vlm" else "default_model"),
                tracker=tracker,
            )

        with tempfile.TemporaryDirectory(prefix="ccb-live-workers-") as temp:
            temp_root = Path(temp)
            repo = temp_root / "repo"
            leases = temp_root / "leases"
            leases.mkdir()
            _make_repo(repo)
            before = {
                "a.txt": (repo / "a.txt").read_bytes(),
                "b.txt": (repo / "b.txt").read_bytes(),
            }
            gate_before = worker_request_gate().snapshot()
            runtime = QwenWorkerRuntime(
                repo, client_factory=client_factory,
                client_registry=registry,
                parent_config=LoopConfig(
                    max_iterations=8,
                    turn_timeout=600,
                    result_max_chars=200_000,
                    final_max_tokens=512,
                    sampling={
                        "max_tokens": 512,
                        "temperature": 0.0,
                        "top_p": 1.0,
                        "top_k": 0,
                        "chat_template_kwargs": {"enable_thinking": False},
                    },
                    show_thinking=False,
                    compact_notes=False,
                ),
                emit=lambda *_: None,
                worker_limits=WorkerLimits(
                    patch_max_bytes=50_000,
                    result_max_bytes=100_000,
                ),
                worker_timeout=600,
                temp_parent=leases,
            )

            launch_begin = time.monotonic()
            bundle, _summary = runtime.launch({
                "task_1": (
                    "只把 a.txt 唯一一行的 alpha 改成 ALPHA。"
                    "先讀檔再修改，不新增其他檔案。"),
                "scope_1": "a.txt",
                "task_2": (
                    "只把 b.txt 唯一一行的 beta 改成 BETA。"
                    "先讀檔再修改，不新增其他檔案。"),
                "scope_2": "b.txt",
                "independent": True,
            })
            launch_seconds = time.monotonic() - launch_begin
            main_unchanged_before_merge = all(
                (repo / path).read_bytes() == value
                for path, value in before.items()
            )
            worktrees_after_launch = _worktree_count(repo)

            merge_begin = time.monotonic()
            merge_summary = runtime.merge(bundle)
            merge_seconds = time.monotonic() - merge_begin
            replay_rejected = False
            replay_error = ""
            try:
                runtime.merge(bundle)
            except Exception as exc:  # expected single-use rejection
                replay_rejected = True
                replay_error = str(exc)

            test_begin = time.monotonic()
            parent_test = subprocess.run(
                [sys.executable, "-m", "unittest", "discover", "-s", str(repo),
                 "-p", "test_*.py"],
                cwd=repo, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, timeout=60, check=False,
            )
            parent_test_seconds = time.monotonic() - test_begin
            expected_values = (
                (repo / "a.txt").read_text(encoding="utf-8") == "ALPHA\n"
                and (repo / "b.txt").read_text(encoding="utf-8") == "BETA\n"
            )
            worktrees_final = _worktree_count(repo)
            gate_after = worker_request_gate().snapshot()
            stream_snapshot = tracker.snapshot()
            expected_paths = {"a.txt", "b.txt"}
            result_paths = {
                path for result in bundle.results for path in result.changed_paths
            }

            assertions = {
                "bundle_mergeable": bundle.mergeable,
                "two_fresh_clients": stream_snapshot["clients_created"] == 2,
                "actual_http_stream_peak_matches_effective_cap": (
                    stream_snapshot["peak"] == expected_stream_peak),
                "main_unchanged_before_merge": main_unchanged_before_merge,
                "result_paths_exact": result_paths == expected_paths,
                "all_patch_hashes_present": all(
                    bool(result.patch_sha256) for result in bundle.results),
                "single_use_replay_rejected": replay_rejected,
                "parent_test_passed": parent_test.returncode == 0,
                "expected_values_published": expected_values,
                "only_main_worktree_remains": worktrees_final == 1,
                "registry_quiescent": (
                    registry.snapshot()["clients"] == 0
                    and registry.snapshot()["workers"] == 0),
            }
            report.update({
                "timing_seconds": {
                    "launch": launch_seconds,
                    "merge": merge_seconds,
                    "parent_test": parent_test_seconds,
                },
                "concurrency": {
                    "http_streams": stream_snapshot,
                    "gate_before": gate_before,
                    "gate_after": gate_after,
                    "gate_total_delta": (
                        gate_after["total_acquired"] - gate_before["total_acquired"]),
                },
                "bundle": {
                    "base_commit": bundle.base.commit,
                    "base_tree": bundle.base.tree,
                    "results": [_result_record(item) for item in bundle.results],
                    "worktrees_after_launch": worktrees_after_launch,
                    "merge_summary": merge_summary,
                    "replay_error": replay_error,
                    "worktrees_final": worktrees_final,
                },
                "parent_test": {
                    "returncode": parent_test.returncode,
                    "stdout": parent_test.stdout[-2000:],
                    "stderr": parent_test.stderr[-2000:],
                },
                "assertions": assertions,
            })
            failed = [name for name, ok in assertions.items() if not ok]
            if failed:
                raise RuntimeError("benchmark assertions failed: " + ", ".join(failed))
            report["status"] = "passed"
    except Exception as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        runtime_obj = locals().get("runtime")
        if runtime_obj is not None:
            runtime_obj.invalidate()
        manager.shutdown()
    report["finished_at"] = datetime.now().astimezone().isoformat()
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--config-root", type=Path, default=REPO_ROOT,
        help="project root whose .ai-shared/config.json supplies local MLX paths",
    )
    parser.add_argument(
        "--json-output", type=Path,
        help="optional path for the complete JSON result",
    )
    parser.add_argument(
        "--allow-external-serial", action="store_true",
        help=("use an already-running external server only after verifying that "
              "ccb reduced the worker request gate to one; never stops it"),
    )
    args = parser.parse_args()
    report = run_benchmark(
        args.config_root.resolve(),
        allow_external_serial=args.allow_external_serial,
    )
    exit_code = 0 if report.get("status") == "passed" else 1
    rendered = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)
    if args.json_output:
        args.json_output.parent.mkdir(parents=True, exist_ok=True)
        args.json_output.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
