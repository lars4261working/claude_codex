"""Parent shell/test sandbox admission. Required never silently downgrades."""

from __future__ import annotations

import os
import shutil
import stat
import tempfile
import threading
from dataclasses import replace
from pathlib import Path

from ...jobs.manager import ResourceLease, child_job, current_job
from ...jobs.records import CleanupReport
from ...jobs.processes import run_process
from ..sandbox import PERMISSION_LEVELS
from .contracts import (Axis, EnforcementReport, ErrorCode, SandboxError,
                        SandboxPlan, SandboxRequest, Strength)
from .providers import provider_for, runtime_roots, unconfined_report

_POLICY_ARGS = frozenset({"sandbox", "profile", "sandbox_profile", "wrapper", "argv",
                          "mounts", "env", "environment", "runtime_roots", "read_roots",
                          "network", "allow_network", "permission", "owner",
                          "sandbox_provider", "sandbox_image", "sandbox_connection"})


def validate_mode(mode, registry_mode):
    if not isinstance(mode, str) or mode not in {"legacy", "required"}:
        raise SandboxError(ErrorCode.DEPENDENCY, "qwen_process_sandbox 必須是 legacy 或 required")
    if mode == "required":
        job = current_job()
        if registry_mode != "enforce" or job is None or job.manager.mode != "enforce":
            raise SandboxError(ErrorCode.DEPENDENCY,
                "required 需要 job_runtime_mode=enforce 與 qwen_tool_registry_mode=enforce")


def validate_arguments(ctx, args):
    if ctx.process_sandbox_mode == "required" and _POLICY_ARGS.intersection(args):
        raise SandboxError(ErrorCode.DENIED, "工具參數不得覆寫 host sandbox policy、環境或 wrapper")


class ScratchLease:
    def __init__(self):
        self.path = None
        self._acquired = False
        self._issues = ()
        self._lock = threading.RLock()
        self._worker = None

    def acquire(self, *, parent=None):
        self.path = Path(tempfile.mkdtemp(prefix="ccb-process-sandbox-", dir=parent)).resolve()
        self._acquired = True
        for name in ("cache", "tmp", "home"):
            (self.path / name).mkdir(mode=0o700)
        return self.path

    def cleanup(self):
        with self._lock:
            if self.path is not None:
                try:
                    shutil.rmtree(self.path)
                except FileNotFoundError:
                    pass
                except OSError:
                    self._issues = ("scratch_cleanup_failed",)
                    raise
            self._issues = ()

    def release_after(self, job):
        """Child settlement is asynchronous; own the deferred cleanup worker."""
        def release():
            while not job.children_ready():
                threading.Event().wait(.02)
            try:
                self.cleanup()
            except OSError:
                pass  # The held lease remains visible and supports retry.
        with self._lock:
            if self._worker is None or not self._worker.is_alive():
                self._worker = threading.Thread(target=release, name="sandbox-scratch-cleanup", daemon=True)
                self._worker.start()

    def report(self):
        return CleanupReport("sandbox-scratch", acquired=self._acquired,
            handles_released=self.path is None or not self.path.exists(),
            threads_quiescent=self._worker is None or not self._worker.is_alive(), issues=self._issues)


def _protected(root):
    paths = [root / name for name in (".git", ".ai-shared", ".claude", ".codex")]
    # Keep both the future lexical location and any existing canonical alias.
    paths.extend(path.resolve(strict=True) for path in tuple(paths) if path.exists())
    dotgit = root / ".git"
    if dotgit.is_file() and dotgit.stat().st_size <= 4096:
        text = dotgit.read_text().strip()
        if not text.startswith("gitdir:"):
            raise SandboxError(ErrorCode.DENIED, "無法解析外置 gitdir")
        gitdir = Path(text[7:].strip())
        gitdir = (gitdir if gitdir.is_absolute() else root / gitdir).resolve(strict=True)
        paths.append(gitdir)
        common = gitdir / "commondir"
        if common.is_file() and common.stat().st_size <= 4096:
            paths.append((gitdir / common.read_text().strip()).resolve(strict=True))
    return tuple(dict.fromkeys(paths))


def _validate_roots(root, readonly, runtimes):
    for path in (root, *readonly, *runtimes):
        if not path.is_dir() or path.resolve(strict=True) != path:
            raise SandboxError(ErrorCode.PARTIAL, "workspace/runtime root 無法維持 canonical identity")
    for path in runtimes:
        if path == root or path.is_relative_to(root) or root.is_relative_to(path):
            raise SandboxError(ErrorCode.PARTIAL, "workspace 與唯讀 runtime tree 重疊")
    # This detects known unsafe requests only. The report STILL stays partial:
    # a one-time scan is not protection against the reproduced external race.
    seen = 0
    for folder, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = [name for name in dirs if name not in {".git", ".ai-shared", ".claude", ".codex"}]
        for name in files:
            seen += 1
            if seen > 10000:
                raise SandboxError(ErrorCode.PARTIAL, "workspace alias 掃描超過有界上限")
            info = (Path(folder) / name).lstat()
            if stat.S_ISREG(info.st_mode) and info.st_nlink > 1:
                raise SandboxError(ErrorCode.PARTIAL, "workspace 包含 multi-link 檔案；不能保證外部 inode 不變")


def _request(ctx, process, scratch):
    roots = () if ctx.process_sandbox_provider == "podman" else runtime_roots()
    workspace = ctx.workspace
    _validate_roots(workspace.root, workspace.extra_roots, roots)
    env = {key: os.environ[key] for key in ("LANG", "LC_ALL", "LC_CTYPE", "TZ") if key in os.environ}
    env.update(PATH="/usr/bin:/bin:/usr/sbin:/sbin", CCB_AGENT="1",
               HOME=str(scratch / "home"), TMPDIR=str(scratch / "tmp"),
               XDG_CACHE_HOME=str(scratch / "cache"), npm_config_cache=str(scratch / "cache"),
               PYTHONDONTWRITEBYTECODE="1")
    job = current_job()
    required = ("fs_read", "fs_write") + (() if workspace.allow_network else ("network",))
    return SandboxRequest(workspace.root, scratch, process.argv, tuple(workspace.extra_roots),
                          roots, _protected(workspace.root), tuple(sorted(env.items())),
                          tuple(sorted(job.owner.public().items())), workspace.allow_network, required)


def _record(ctx, report):
    ctx.enforcement_reports.append(report.as_dict())
    del ctx.enforcement_reports[:-32]
    ctx.set_event_details(sandbox=report.as_dict())


def run_sandboxed(ctx, process, *, env_updates=None):
    mode = ctx.process_sandbox_mode
    runtime = ctx.registry_runtime
    validate_mode(mode, runtime.mode if runtime is not None else "legacy")
    if mode == "legacy":
        _record(ctx, unconfined_report())
        return run_process(process, should_stop=ctx.should_stop)
    if ctx.workspace.level >= PERMISSION_LEVELS["full-access"]:
        from ..tool_handlers.shell import _require_full_access_confirmation
        _require_full_access_confirmation(ctx, " ".join(process.argv))
        _record(ctx, unconfined_report(bypassed=True))
        return run_process(process, should_stop=ctx.should_stop)
    if env_updates:
        raise SandboxError(ErrorCode.DENIED, "required 測試不得以命令前綴覆寫 host 環境")
    with child_job("sandbox") as job:
        plan = None
        scratch = ScratchLease()
        body_returned = False
        def retry_scratch():
            if body_returned:
                scratch.release_after(job)
        job.attach(ResourceLease("sandbox-scratch", scratch.report, retry_scratch))
        try:
            # OCI publication stages must share the workspace filesystem and
            # remain under this already-registered lease even if stage deletion
            # fails. Native providers retain their existing scratch placement.
            parent = ctx.workspace.root.parent if ctx.process_sandbox_provider == "podman" else None
            request = _request(ctx, process, scratch.acquire(parent=parent))
            if ctx.process_sandbox_provider == "podman":
                from .oci import PodmanProvider
                provider = PodmanProvider(image=ctx.process_sandbox_image, connection=ctx.process_sandbox_connection)
            elif ctx.process_sandbox_provider == "native":
                provider = provider_for()
            else:
                raise SandboxError(ErrorCode.DEPENDENCY, "qwen_sandbox_provider 必須是 native 或 podman")
            plan = provider.plan(request)
            job.correlate(policy_digest=plan.report.policy_digest, sandbox_backend=plan.report.backend)
            _record(ctx, plan.report)
            plan.admit()
            if job.cancelled or (ctx.should_stop and ctx.should_stop()):
                raise SandboxError(ErrorCode.DENIED, "sandbox 已於 spawn 前取消", plan.report)
            if callable(getattr(type(provider), "execute", None)):
                result = provider.execute(plan, process, ctx.should_stop)
                if not result.cleanup.released:
                    raise SandboxError(ErrorCode.CLEANUP, "OCI control process 尚未釋放", plan.report)
                status = "stopped" if result.stopped else "timed-out" if result.timed_out else (
                    "command-failed" if result.returncode else "completed")
                _record(ctx, replace(plan.report, status=status))
                return result
            wrapped = replace(process, argv=plan.argv, env=dict(request.environment))
            startup = {"confirmed": False}
            def after_cleanup():
                marker = plan.startup_marker
                if marker is not None:
                    try:
                        fd = os.open(marker, os.O_RDONLY | os.O_NOFOLLOW)
                        try:
                            startup["confirmed"] = os.read(fd, 16) == b"started"
                        finally:
                            os.close(fd)
                    except OSError:
                        pass
                scratch.cleanup()
            try:
                result = run_process(wrapped, should_stop=ctx.should_stop,
                                     after_cleanup=after_cleanup)
            except OSError as exc:
                raise SandboxError(ErrorCode.START, "sandbox wrapper 無法啟動；不會回退執行", plan.report) from exc
            if not result.cleanup.released:
                raise SandboxError(ErrorCode.CLEANUP, "wrapper/後代清理尚未確認", plan.report)
            if not startup["confirmed"] and not (result.stopped or result.timed_out):
                raise SandboxError(ErrorCode.START, "sandbox 沒有有效 startup receipt；命令不會重跑", plan.report)
            # A provider must use an owned startup receipt to distinguish a
            # wrapper failure from a legitimate nonzero command. Current native
            # providers remain closed at admit(), pending their release gates.
            status = "stopped" if result.stopped else "timed-out" if result.timed_out else (
                "command-failed" if result.returncode else "completed")
            _record(ctx, replace(plan.report, status=status))
            return result
        except SandboxError as exc:
            if exc.report is None and plan is not None:
                exc.report = plan.report
            if exc.report is None:
                fallback = replace(unconfined_report(), mode="required", required=("fs_read", "fs_write"),
                                   status=str(exc.code), issues=(str(exc),))
                _record(ctx, fallback)
            elif not ctx.enforcement_reports or ctx.enforcement_reports[-1]["status"] != str(exc.code):
                _record(ctx, replace(exc.report, status=str(exc.code)))
            raise
        finally:
            body_returned = True
            scratch.release_after(job)
