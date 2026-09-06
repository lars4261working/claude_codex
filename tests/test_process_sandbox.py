"""Admission/cleanup tests and deliberately failing native release probes."""

import dataclasses
import json
import os
import shlex
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from ccb.agent import process_sandbox as sandbox
from ccb.agent.process_sandbox import providers
from ccb.agent.sandbox import Workspace
from ccb.agent.tool_runtime import ToolRuntime
from ccb.agent.tools import ToolContext, TOOLS, execute
from ccb.chat.backends import QwenBackend
from ccb.jobs.manager import JobManager
from ccb.jobs.processes import ProcessRequest, run_process
from ccb.jobs.records import JobState


class ProcessSandboxTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ccb-sandbox-gate-")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.root = self.base / "workspace"
        self.root.mkdir()
        self.manager = JobManager(self.base, mode="enforce", directory=self.base / "jobs")
        self.addCleanup(self.manager.shutdown, 3)
        self.owner = self.manager.owner("fixture", "turn")

    def call(self, command, *, mode="required", permission="workspace-write", tool="run_bash", **kwargs):
        ctx = ToolContext(Workspace(self.root, permission=permission),
                          allowed_tools=frozenset({tool}), process_sandbox_mode=mode, **kwargs)
        parent = self.manager.begin(self.owner, "fixture-turn")
        try:
            with parent.activate(), ToolRuntime("enforce") as runtime:
                runtime.bind(ctx, [TOOLS[tool]])
                runtime.begin_request([TOOLS[tool]], with_tools=True)
                result = execute(ctx, tool, {"command": command})
        finally:
            parent.finish()
        self.assertTrue(parent.wait(3).cleanup.released)
        return result, ctx

    def request(self, argv=None):
        scratch = self.base / "scratch"
        scratch.mkdir(exist_ok=True)
        return sandbox.SandboxRequest(self.root, scratch,
            tuple(argv or ("/usr/bin/true",)), (), providers.runtime_roots(),
            (self.root / ".git", self.root / ".ai-shared"), (("PATH", "/usr/bin:/bin"),),
            tuple(sorted(self.owner.public().items())))

    def test_required_dependency_refusal_precedes_backend_or_command(self):
        backend = QwenBackend()
        with mock.patch.object(backend, "_run_started_turn") as start:
            result = backend.run("hello", None, None, self.root,
                {"qwen": {"qwen_process_sandbox": "required"}}, lambda *_: None)
        self.assertFalse(result["ok"])
        self.assertIn("misconfigured-dependency", result["error"])
        start.assert_not_called()
        for bad in (False, 0, [], {}):
            result = backend.run("hello", None, None, self.root,
                {"qwen": {"qwen_tool_registry_mode": bad}}, lambda *_: None)
            self.assertFalse(result["ok"])

    def test_native_required_remains_closed_and_legacy_runs_once(self):
        target = self.root / "count"
        command = "printf x >> count"
        result, ctx = self.call(command)
        self.assertTrue(result[1])
        self.assertIn("policy-", result[0])
        self.assertFalse(target.exists())
        self.assertFalse(ctx.enforcement_reports[-1]["admitted"])
        self.assertTrue(any(axis["name"] == "fs_write" and axis["strength"] != "full"
                            for axis in ctx.enforcement_reports[-1]["axes"]))
        self.assertEqual(self.call(command, mode="legacy")[0][1], False)
        self.assertEqual(target.read_text(), "x")

    def test_real_cli_http_refusal_and_explicit_legacy_restart(self):
        from tests.harness_sandbox import run_admission_drill
        report = run_admission_drill()
        self.assertTrue(report["gate_pass"], report["checks"])
        self.assertFalse(report["native_required_release"])

    def test_multilink_runtime_alias_and_model_policy_override_are_refused(self):
        outside = self.base / "protected"
        outside.write_text("keep")
        os.link(outside, self.root / "hard")
        result, _ = self.call("printf changed > hard")
        self.assertTrue(result[1])
        self.assertIn("multi-link", result[0])
        self.assertEqual(outside.read_text(), "keep")
        with self.assertRaisesRegex(sandbox.SandboxError, "runtime tree"):
            sandbox._validate_roots(self.root, (), (self.root,))
        ctx = ToolContext(Workspace(self.root), process_sandbox_mode="required")
        for field in ("profile", "wrapper", "mounts", "env", "allow_network"):
            with self.assertRaises(sandbox.SandboxError):
                sandbox.validate_arguments(ctx, {"command": "true", field: "override"})

    def test_windows_landlock_and_linux_without_native_release_gate_are_unavailable(self):
        request = self.request()
        for platform in ("win32", "landlock", "freebsd", "linux"):
            plan = providers.provider_for(platform).plan(request)
            with self.assertRaises(sandbox.SandboxError):
                plan.admit()
            self.assertFalse(plan.report.admitted)
        argv = providers.bubblewrap_argv(request)
        self.assertIn("--unshare-pid", argv)
        self.assertIn("--unshare-net", argv)
        self.assertNotIn(("--ro-bind", "/", "/"), tuple(zip(argv, argv[1:], argv[2:])))

    def test_external_gitdir_and_protected_symlink_keep_canonical_exclusions(self):
        gitdir, common = self.base / "gitdir", self.base / "common"
        gitdir.mkdir()
        common.mkdir()
        (gitdir / "commondir").write_text("../common")
        (self.root / ".git").write_text("gitdir: " + str(gitdir))
        self.assertIn(gitdir, sandbox._protected(self.root))
        self.assertIn(common, sandbox._protected(self.root))
        (self.root / ".git").unlink()
        admin = self.root / "admin"
        admin.mkdir()
        (admin / "HEAD").write_text("keep")
        (self.root / ".git").symlink_to(admin, target_is_directory=True)
        protected = sandbox._protected(self.root)
        self.assertIn(admin, protected)
        if sys.platform == "darwin":
            request = dataclasses.replace(self.request([str(Path(sys.executable).resolve()), "-B", "-c",
                "from pathlib import Path;Path('admin/HEAD').write_text('changed')"]), protected=protected)
            plan = providers.SeatbeltProvider().plan(request)
            result = run_process(ProcessRequest(plan.argv, self.root, env=dict(request.environment), timeout=2))
            self.assertNotEqual(result.returncode, 0)
            self.assertTrue(result.cleanup.released)
            self.assertEqual((admin / "HEAD").read_text(), "keep")

    def test_full_access_requires_confirmation_and_reports_bypassed(self):
        result, _ = self.call("printf ok > authorized", permission="full-access")
        self.assertTrue(result[1])
        self.assertFalse((self.root / "authorized").exists())
        result, ctx = self.call("printf ok > authorized", permission="full-access",
                                ask=lambda *_: "允許這個回合")
        self.assertFalse(result[1])
        self.assertEqual(ctx.enforcement_reports[-1]["status"], "bypassed")
        self.assertFalse(any(axis["strength"] == "full" for axis in ctx.enforcement_reports[-1]["axes"]))
        self.assertEqual((self.root / "authorized").read_text(), "ok")

    def fake_provider(self, *, start=True):
        """Injected dispatcher contract only; this is NOT native sandbox proof."""
        def plan(request):
            axes = tuple(sandbox.Axis(name, "full", "unit fixture only") for name in
                         ("fs_read", "fs_write", "network", "process_visibility", "descendant_cleanup"))
            report = sandbox.EnforcementReport("unit-fixture", "1", "required", axes, request.required)
            marker = request.scratch / "startup"
            argv = (str(Path(sys.executable).resolve()), "-I", "-c", providers._START,
                    str(marker), json.dumps(request.argv)) if start else ("/usr/bin/false",)
            return sandbox.SandboxPlan(request, argv, report, (), marker)
        return mock.Mock(plan=plan)

    def test_wrapper_failure_never_falls_back_and_nonzero_retains_exit_semantics(self):
        with mock.patch.object(sandbox, "provider_for", return_value=self.fake_provider(start=False)):
            result, _ = self.call("printf x >> fallback")
        self.assertTrue(result[1])
        self.assertIn("sandbox-start-failed", result[0])
        self.assertFalse((self.root / "fallback").exists())
        with mock.patch.object(sandbox, "provider_for", return_value=self.fake_provider()):
            result, ctx = self.call("printf x >> executed; exit 7")
        self.assertFalse(result[1])
        self.assertEqual(ctx.events[-1].returncode, 7)
        self.assertFalse(ctx.events[-1].ok)
        self.assertEqual(ctx.enforcement_reports[-1]["status"], "command-failed")
        self.assertEqual((self.root / "executed").read_text(), "x")

    def test_host_environment_and_extra_descriptors_are_not_inherited(self):
        source = self.base / "sensitive"
        source.write_text("private")
        with source.open() as original:
            fd = 200
            os.dup2(original.fileno(), fd, inheritable=True)
            try:
                code = "import os;print(os.environ.get('CCB_TEST_SECRET','absent'))\ntry:os.fstat(200);print('leaked')\nexcept OSError:print('closed')"
                with mock.patch.dict(os.environ, {"CCB_TEST_SECRET": "do-not-inherit"}), \
                     mock.patch.object(sandbox, "provider_for", return_value=self.fake_provider()):
                    result, _ = self.call(shlex.join([str(Path(sys.executable).resolve()), "-c", code]))
            finally:
                os.close(fd)
        self.assertFalse(result[1])
        self.assertIn("absent", result[0])
        self.assertIn("closed", result[0])
        self.assertNotIn("do-not-inherit", result[0])

    def test_missing_executable_and_native_policy_syntax_error_never_execute_command(self):
        wrappers = [(str(self.base / "missing-wrapper"),)]
        if sys.platform == "darwin":
            wrappers.append(("/usr/bin/sandbox-exec", "-p", "(invalid-policy)", "/bin/sh", "-c",
                             "printf x >> forbidden"))
        good = self.fake_provider()
        for argv in wrappers:
            def plan(request):
                return dataclasses.replace(good.plan(request), argv=argv)
            with mock.patch.object(sandbox, "provider_for", return_value=mock.Mock(plan=plan)):
                result, _ = self.call("printf x >> forbidden")
            self.assertTrue(result[1])
            self.assertIn("sandbox-start-failed", result[0])
            self.assertFalse((self.root / "forbidden").exists())

    @unittest.skipUnless(sys.platform == "darwin", "requires native macOS Seatbelt")
    def test_native_hardlink_race_reproduces_why_admission_is_partial(self):
        outside = self.base / "protected"
        outside.write_text("protected")
        target = self.root / "target"
        target.write_text("local")
        code = "from pathlib import Path;import time;Path('ready').write_text('ready')\nfor _ in range(200):\n if Path('go').exists():break\n time.sleep(.01)\nPath('target').write_text('escaped')"
        request = self.request([str(Path(sys.executable).resolve()), "-B", "-c", code])
        plan = providers.SeatbeltProvider().plan(request)
        self.assertFalse(plan.report.admitted)
        self.assertEqual(target.stat().st_nlink, 1)
        results = []
        thread = threading.Thread(target=lambda: results.append(run_process(ProcessRequest(
            plan.argv, request.workspace, env=dict(request.environment), timeout=3))))
        thread.start()  # Controlled native probe deliberately bypasses admission.
        try:
            end = time.monotonic() + 2
            while not (self.root / "ready").exists() and thread.is_alive() and time.monotonic() < end:
                time.sleep(.01)
            self.assertTrue((self.root / "ready").exists())
            target.unlink()
            os.link(outside, target)
        finally:
            (self.root / "go").write_text("go")
            thread.join(4)
        self.assertFalse(thread.is_alive())
        self.assertEqual(results[0].returncode, 0)
        self.assertTrue(results[0].cleanup.released)
        self.assertEqual(outside.read_text(), "escaped")
