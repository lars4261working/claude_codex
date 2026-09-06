"""Qwen-loop adapter for isolated writable workers.

The Git trust boundary lives in :mod:`ccb.agent.workers`; this module supplies
the model-specific part of a worker run.  Every assignment gets a fresh client,
message chain, event journal and scoped ``Workspace``.  Only the structured
outcome returns to the Git coordinator--worker prose and events never enter the
parent loop's completion journal.
"""

from __future__ import annotations

import dataclasses
from contextlib import nullcontext
import json
import threading
import time
from pathlib import Path
from typing import Callable

from . import completion, handoff as handoff_mod, prompt as prompt_mod
from .client import MlxClient
from .concurrency import (ClientRegistry, RegistryStopped,
                          worker_request_gate)
from .loop import LoopConfig, run_agent_loop
from .sandbox import ToolError, Workspace
from .tools import WRITABLE_WORKER_TOOLS, available_tools
from .workers import (
    BaseSnapshot,
    WorkerAssignment,
    WorkerBundle,
    WorkerCoordinator,
    WorkerCoreError,
    WorkerEvidence,
    WorkerLimits,
    WorkerMetrics,
    WorkerRunOutcome,
)


_WORKER_ROLE = """【隔離 writable worker】
你只負責這一個明確 assignment。請實際修改允許 scope 內的檔案，不要只提出建議。
你在 detached 暫存 Git worktree 裡；看不到也不能修改 parent 工作樹。
不得嘗試 shell、網路、圖片、詢問使用者、探索子代理或再次分派 worker。
若需要測試，只能用 run_tests；它是隔離環境裡的 advisory evidence。
worker 的 search_text 為可中止的 literal search，pattern 不解讀為正規表示式。
不要建立 commit、branch、tag 或自行輸出 patch；harness 會從 Git 產生 canonical patch。
任務需要跨 scope、共用介面決策或外部資訊時，應明確失敗，不可越權猜測。
"""


def _clip_summary(value: str, limit: int = 600) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[:limit] + "…"


class QwenWorkerRuntime:
    """One-parent-turn worker coordinator and loop adapter."""

    def __init__(self, repo_root: str | Path, *,
                 client_factory: Callable[[], MlxClient],
                 client_registry: ClientRegistry,
                 parent_config: LoopConfig,
                 emit: Callable[[str, str], None],
                 worker_limits: WorkerLimits,
                 worker_timeout: float,
                 git_timeout: float = 30.0,
                 temp_parent: str | Path | None = None,
                 post_publish_validator: Callable[[Path, tuple[str, ...]], object]
                 | None = None):
        self.client_factory = client_factory
        self.clients = client_registry
        self.parent_config = parent_config
        self.emit = emit
        self.worker_timeout = max(10.0, min(3600.0, float(worker_timeout)))
        self.coordinator = WorkerCoordinator(
            repo_root, limits=worker_limits, git_timeout=git_timeout,
            temp_parent=temp_parent,
            post_publish_validator=post_publish_validator)

    def launch(self, request: dict) -> tuple[WorkerBundle, str]:
        """ToolContext-compatible launch callback."""
        bundle = self.coordinator.launch(
            task_1=str(request.get("task_1") or ""),
            scope_1=str(request.get("scope_1") or ""),
            task_2=str(request.get("task_2") or ""),
            scope_2=str(request.get("scope_2") or ""),
            independent=bool(request.get("independent")),
            runner=self._run_assignment,
            stop_check=lambda: self.clients.stopped,
            worker_started=self._worker_started,
            worker_finished=self.clients.finish_worker,
        )
        summary = self._bundle_summary(bundle)
        # The parent must see the complete canonical patches before it can choose
        # merge.  Generic tool clipping is deliberately not a valid fallback for
        # merge material: consume the internal bundle and fail closed instead.
        visible_limit = max(0, int(self.parent_config.result_max_chars) - 700)
        if len(summary) > visible_limit:
            self.coordinator.registry.consume(bundle.bundle_id)
            raise WorkerCoreError(
                "worker bundle 超過 parent 工具通道可完整顯示的上限；"
                "整包已失效，不會截斷後繼續合併。請縮小 assignment/scope，"
                "或提高 qwen_tool_output_chars。")
        return bundle, summary

    def merge(self, opaque_bundle: object) -> str:
        """ToolContext-compatible single-use publication callback."""
        from ..jobs.manager import current_job
        job = current_job()
        stopped = lambda: self.clients.stopped or bool(job and job.cancelled)
        if not isinstance(opaque_bundle, WorkerBundle):
            raise ToolError("worker bundle 型別錯誤或不屬於這個 parent 回合")
        if stopped():
            # A stopped merge still consumes its capability, preventing replay.
            self.coordinator.registry.consume(opaque_bundle.bundle_id)
            raise ToolError("worker merge 已由使用者停止；主工作樹未發布")
        result = self.coordinator.merge(
            opaque_bundle.bundle_id, stop_check=stopped)
        if not result.ok:
            raise ToolError(result.error or "worker bundle 驗證/合併失敗")
        paths = "、".join(result.changed_paths)
        return (f"已原子合併 {len(result.changed_paths)} 個路徑：{paths}。\n"
                f"combined patch SHA-256={result.patch_sha256}")

    def invalidate(self) -> None:
        """Invalidate unmerged material when the parent turn ends."""
        self.coordinator.registry.invalidate_all()

    def _worker_started(self, thread, cleanup) -> None:
        if not self.clients.register_worker(
                thread, worker_id=thread.name, cleanup=cleanup):
            raise RegistryStopped("已由使用者停止")

    def _run_assignment(self, assignment: WorkerAssignment, checkout: Path,
                        snapshot: BaseSnapshot) -> WorkerRunOutcome:
        from ..jobs.manager import current_job
        from ..jobs.adapters.workers import assignment_gate_held
        job = current_job()
        stopped = lambda: self.clients.stopped or bool(job and job.cancelled)
        started = time.monotonic()
        if stopped():
            return WorkerRunOutcome(status="stopped", error="已由使用者停止")

        scopes = [scope.display for scope in assignment.scopes]
        try:
            workspace = Workspace(
                checkout, permission="workspace-write", allow_network=False,
                allow_web=False, extra_roots=[], write_scopes=scopes,
                deny_git_admin=True)
            specs = available_tools(
                workspace, sorted(WRITABLE_WORKER_TOOLS),
                include_writable_workers=False)
            system = prompt_mod.build_system_prompt(
                workspace.root, permission="workspace-write",
                allow_network=False, allow_web=False,
                tool_names=[spec.name for spec in specs], extra=_WORKER_ROLE,
                include_memory=False, extra_roots=[])
        except (OSError, ValueError, ToolError) as exc:
            return WorkerRunOutcome(status="failed", error=str(exc))

        question = handoff_mod.build_worker_handoff(
            task_id=assignment.assignment_id,
            user_goal=self.parent_config.original_goal or assignment.task,
            task=(assignment.task + "\n\n請先讀取必要檔案，再實際完成 scope 內修改。"
                  "最後簡短回報；不要輸出或套用你自己編造的 bundle/merge。"),
            scopes=assignment.declared_scopes,
            base_commit=snapshot.commit,
        )
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": question},
        ]
        nested = dataclasses.replace(
            self.parent_config,
            turn_timeout=self.worker_timeout,
            show_thinking=False,
            allow_explore=False,
            image_config={},
            ask=None,
            free_memory=None,
            tool_pack="writable-worker",
            checkpoint=None,
            resume_checkpoint=None,
            worker_launcher=None,
            worker_merger=None,
            worker_mode=True,
            # Detached worktrees are isolated by Git and must never share the
            # parent's single-task leases/read ledger.  Publication crosses the
            # boundary only through the protected parent merge tool.
            conflict_protection=False,
            read_version_ledger=None,
            task_ownership=None,
            contract_override=completion.CompletionContract(
                require_mutation=True, require_tests=False),
        )

        client = self.client_factory()
        token = self.clients.register_client(
            client, role=f"worker:{assignment.assignment_id}")
        if token is None:
            return WorkerRunOutcome(status="stopped", error="已由使用者停止")

        def sub_emit(kind: str, payload) -> None:
            if kind == "activity":
                try:
                    self.emit("activity",
                              f"{assignment.assignment_id}：{payload}")
                except Exception:  # noqa: BLE001 - UI cannot break a worker
                    pass

        try:
            elapsed = time.monotonic() - started
            remaining = self.worker_timeout - elapsed
            if remaining <= 0:
                return WorkerRunOutcome(
                    status="failed", error="等待 worker request slot 已逾時")
            with (nullcontext() if assignment_gate_held() else worker_request_gate().slot(
                    stop_event=self.clients.stop_event, timeout=remaining)):
                elapsed = time.monotonic() - started
                remaining = self.worker_timeout - elapsed
                if remaining <= 0:
                    return WorkerRunOutcome(
                        status="failed", error="worker 牆鐘時間已用完")
                nested = dataclasses.replace(
                    nested, turn_timeout=max(1.0, remaining))
                expired = threading.Event()

                def expire_request() -> None:
                    expired.set()
                    try:
                        client.close()
                    except Exception:  # noqa: BLE001 - deadline must be best effort
                        pass

                # MlxClient's socket timeout is per blocking I/O operation, not a
                # whole-worker wall clock.  The timer closes an active stream even
                # if the server keeps dribbling bytes forever.
                if hasattr(client, "timeout"):
                    try:
                        client.timeout = min(float(client.timeout), remaining)
                    except (TypeError, ValueError, OverflowError):
                        client.timeout = remaining
                deadline_timer = threading.Timer(remaining, expire_request)
                deadline_timer.daemon = True
                if job is not None:
                    from ..jobs.manager import ResourceLease
                    from ..jobs.records import CleanupReport
                    job.attach(ResourceLease(
                        "worker-deadline",
                        lambda: CleanupReport("worker-deadline", acquired=True,
                                              threads_quiescent=not deadline_timer.is_alive()),
                        deadline_timer.cancel))
                deadline_timer.start()
                try:
                    try:
                        outcome = run_agent_loop(
                            client, workspace, messages, specs, nested, sub_emit,
                            lambda: stopped() or expired.is_set())
                    except Exception:
                        if expired.is_set():
                            return WorkerRunOutcome(
                                status="failed", error="worker 牆鐘時間已用完")
                        raise
                finally:
                    deadline_timer.cancel()
                    deadline_timer.join(timeout=0.2)
                if expired.is_set():
                    return WorkerRunOutcome(
                        status="failed", error="worker 牆鐘時間已用完")
        except RegistryStopped:
            return WorkerRunOutcome(status="stopped", error="已由使用者停止")
        except TimeoutError as exc:
            return WorkerRunOutcome(status="failed", error=str(exc))
        except Exception as exc:  # noqa: BLE001 - worker failure becomes data
            return WorkerRunOutcome(
                status="failed", error=f"{type(exc).__name__}: {exc}")
        finally:
            self.clients.unregister_client(token)

        status = "ready" if outcome.ok else (
            "stopped" if stopped() else "failed")
        evidence = tuple(self._evidence(event)
                         for event in getattr(outcome, "events", ()))
        metrics = WorkerMetrics(
            elapsed_seconds=float(
                (outcome.completion or {}).get("elapsed_seconds") or 0.0),
            model_rounds=int(outcome.iterations),
            tool_calls=int(outcome.tool_calls),
            input_tokens=int((outcome.usage or {}).get("input") or 0),
            output_tokens=int((outcome.usage or {}).get("output") or 0),
        )
        completed = bool((outcome.completion or {}).get("task_completed"))
        return WorkerRunOutcome(
            status=status,
            error=str(outcome.error or ""),
            evidence=evidence,
            metrics=metrics,
            completion_ok=bool(outcome.ok and completed),
            todos_complete=bool(outcome.todos_complete),
        )

    @staticmethod
    def _evidence(event) -> WorkerEvidence:
        details = {}
        for key in ("path", "command", "returncode", "timed_out",
                    "test_framework", "tests_passed", "tests_failed",
                    "tests_skipped", "changed"):
            value = getattr(event, key, None)
            if value is not None and value != "":
                details[key] = value
        return WorkerEvidence(
            kind=str(getattr(event, "tool", "unknown")),
            ok=bool(getattr(event, "ok", False)),
            summary=_clip_summary(json.dumps(
                details, ensure_ascii=False, sort_keys=True)),
        )

    @staticmethod
    def _bundle_summary(bundle: WorkerBundle) -> str:
        lines = [
            f"base={bundle.base.commit[:12]} tree={bundle.base.tree[:12]}",
            f"worker_count={len(bundle.results)} mergeable="
            f"{'true' if bundle.mergeable else 'false'}",
        ]
        for result in bundle.results:
            paths = "、".join(result.changed_paths) or "（無）"
            tests = [item for item in result.evidence
                     if item.kind == "run_tests"]
            test_text = ("；advisory_tests="
                         + ",".join("pass" if item.ok else "fail"
                                    for item in tests)) if tests else ""
            lines.append(
                f"{result.assignment_id}: status={result.status}; "
                f"elapsed={result.metrics.elapsed_seconds:.3f}s; "
                f"rounds={result.metrics.model_rounds}; tools={result.metrics.tool_calls}; "
                f"paths={paths}; patch_sha256={result.patch_sha256 or 'none'}"
                f"{test_text}"
            )
            if result.error:
                lines.append("  error=" + _clip_summary(result.error, 1000))
            if result.patch:
                lines.append("  canonical patch:\n```diff\n"
                             + result.patch + "```")
        lines.append("觀察值只代表本次執行；不保證兩個 worker 線性加速。")
        return "\n".join(lines)


__all__ = ["QwenWorkerRuntime"]
