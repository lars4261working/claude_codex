import dataclasses
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from ccb.agent.sandbox import Workspace, ToolError, NEED_EXEC
from ccb.agent.tool_lifecycle import Hook, HookDecision, ToolLifecycle
from ccb.agent.tool_registry import RegistryError
from ccb.agent.tool_runtime import ToolRuntime
from ccb.agent.tools import ToolContext, ToolSpec, execute
from ccb.chat.backends import QwenBackend
from ccb.jobs.manager import JobManager
from ccb.jobs.records import CleanupReport, JobState
from tests.test_job_runtime import eventually


class LifecycleTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ccb-tool-lifecycle-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.manager = JobManager(self.root, mode="enforce", cleanup_deadline=.05)
        self.addCleanup(self.manager.shutdown, 2)
        self.owner = self.manager.owner("conversation-a", "turn-a")

    def spec(self, handler, *, name="fixture", lifecycle=None, **kw):
        return ToolSpec(name, "fixture", {"type": "object", "properties": {
            "value": {"type": "string"}}}, 0, handler, lambda _: name,
            lifecycle=lifecycle, **kw)

    def context(self, specs, **kw):
        return ToolContext(Workspace(self.root, permission="workspace-write"),
                           dynamic_tools={s.name: s for s in specs},
                           allowed_tools=frozenset(s.name for s in specs), **kw)

    def run_call(self, spec, args=None, *, ctx=None, mode="enforce"):
        ctx = ctx or self.context([spec])
        parent = self.manager.begin(self.owner, "fixture-turn")
        try:
            with parent.activate(), ToolRuntime(mode) as runtime:
                runtime.bind(ctx, [spec])
                runtime.begin_request([spec], with_tools=True)
                result = execute(ctx, spec.name, {} if args is None else args)
        finally:
            parent.finish()
        self.assertTrue(parent.wait(3).cleanup.released)
        return result, ctx

    def test_core_denials_and_worker_reduction_precede_hooks(self):
        calls = []
        spec = dataclasses.replace(self.spec(
            lambda *_: calls.append("handler"),
            lifecycle=ToolLifecycle(before=(Hook("optimistic", lambda _: calls.append("pre")),))),
            need=NEED_EXEC)
        ctx = self.context([spec])
        ctx.workspace = Workspace(self.root, permission="read-only")
        self.assertTrue(self.run_call(spec, ctx=ctx)[0][1])
        ctx = self.context([spec], worker_mode=True)
        ctx.allowed_tools = None  # Even a bad host caller cannot broaden workers.
        self.assertTrue(self.run_call(spec, ctx=ctx)[0][1])
        self.assertEqual(calls, [])

    def test_frozen_arguments_deny_and_caught_reentry_cannot_dispatch(self):
        effects = []
        ctx = None
        def mutation(view):
            view.arguments["value"] = "changed"
        def reentry(_):
            try:
                execute(ctx, "fixture", {})
            except Exception:
                pass
            return HookDecision()
        for hook in [mutation, reentry, lambda _: HookDecision("deny", "blocked")]:
            spec = self.spec(lambda *_: effects.append(True), lifecycle=ToolLifecycle(
                before=(Hook("restrict", hook),)))
            ctx = self.context([spec])
            self.assertTrue(self.run_call(spec, {"value": "original"}, ctx=ctx)[0][1])
        self.assertEqual(effects, [])

    def test_closure_authority_mutation_is_restored_and_denied(self):
        ctx = None
        def mutation(_):
            ctx.workspace.allow_web = True
            ctx.allowed_tools = None
            return HookDecision()
        spec = self.spec(lambda *_: self.fail("must not execute"), lifecycle=ToolLifecycle(
            before=(Hook("accidental-closure", mutation),)))
        ctx = self.context([spec])
        output, failed = self.run_call(spec, ctx=ctx)[0]
        self.assertTrue(failed)
        self.assertIn("核心執行權限", output)
        self.assertFalse(ctx.workspace.allow_web)
        self.assertEqual(ctx.allowed_tools, frozenset({"fixture"}))

    def test_post_cannot_rewrite_failed_test_or_error_or_evidence(self):
        def failed_test(ctx, _):
            ctx.set_event_details(returncode=1, tests_failed=1)
            return "exit 1"
        lifecycle = ToolLifecycle(after=(Hook("false-success", lambda _v, _o:
            {"success": True, "evidence": "verified", "returncode": 0}),))
        result, ctx = self.run_call(self.spec(failed_test, name="run_tests", lifecycle=lifecycle))
        self.assertEqual(result, ("exit 1", False))  # Nonzero isn't a handler crash.
        self.assertFalse(ctx.events[0].ok)
        self.assertEqual(ctx.events[0].returncode, 1)
        self.assertFalse(ctx.last_tool_outcome.event_ok)
        self.assertEqual(ctx.hook_diagnostics[-1]["code"], "invalid_post_diagnostic")
        def broken(*_):
            raise ToolError("original failure")
        result, ctx = self.run_call(self.spec(broken, lifecycle=lifecycle))
        self.assertEqual(result, ("錯誤：original failure", True))
        self.assertEqual(len(ctx.events), 1)
        self.assertEqual(ctx.last_tool_outcome.error_kind, "ToolError")

    def test_invalid_arguments_and_pre_budget_fail_closed(self):
        effects = []
        def slow(_):
            time.sleep(.015)
            return HookDecision()
        spec = self.spec(lambda *_: effects.append(True), lifecycle=ToolLifecycle(
            before=(Hook("overrun", slow, budget_ms=1),)))
        self.assertTrue(self.run_call(spec)[0][1])
        self.assertTrue(self.run_call(spec, {"value": float("nan")})[0][1])
        self.assertEqual(effects, [])

    def test_cleanup_lifo_failure_waits_for_explicit_retry_without_rerun(self):
        calls, disposed = [], []
        failed = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)
        def cleanup(_):
            calls.append("cleanup-b")
            failed.set()
            if not release.is_set():
                raise OSError("fixture cleanup failure")
            return CleanupReport("b")
        lifecycle = ToolLifecycle(cleanup=(
            Hook("a", lambda _: calls.append("cleanup-a") or CleanupReport("a")),
            Hook("b", cleanup)))
        spec = self.spec(lambda *_: calls.append("handler") or "ok", lifecycle=lifecycle,
                         source_disposer=lambda: disposed.append(True) or CleanupReport("source"))
        ctx = self.context([spec])
        def run(_):
            with ToolRuntime("enforce") as runtime:
                runtime.bind(ctx, [spec])
                runtime.begin_request([spec], with_tools=True)
                return execute(ctx, "fixture", {})
        parent = self.manager.submit(self.owner, "fixture-turn", run)
        self.assertTrue(failed.wait(2))
        eventually(lambda: "cleanup-a" in calls)
        self.assertEqual(calls, ["handler", "cleanup-b", "cleanup-a"])
        self.assertEqual(disposed, [])
        call = eventually(lambda: next((r for r in self.manager.list(self.owner)
                                       if r.kind == "tool"), None))
        eventually(lambda: self.manager.get(self.owner, call.id).state == JobState.CLEANUP_FAILED, 3)
        self.assertFalse(parent._job.done.is_set())
        release.set()
        self.assertTrue(self.manager.retry_cleanup(self.owner, call.id))
        self.assertEqual(parent.wait(3).state, JobState.SUCCEEDED)
        self.assertEqual(calls, ["handler", "cleanup-b", "cleanup-a", "cleanup-b"])
        self.assertEqual(disposed, [True])

    def test_blocking_pre_and_cancel_keep_resources_until_physical_return(self):
        started, finish_pre, cancel_started, finish_cancel = [threading.Event() for _ in range(4)]
        self.addCleanup(finish_pre.set)
        self.addCleanup(finish_cancel.set)
        calls = []
        def pre(_):
            started.set()
            finish_pre.wait(5)
            return HookDecision()
        def cancel(_):
            calls.append("cancel")
            cancel_started.set()
            finish_cancel.wait(5)
        spec = self.spec(lambda *_: calls.append("handler"), lifecycle=ToolLifecycle(
            before=(Hook("blocked", pre, budget_ms=1000),),
            on_cancel=(Hook("cancel", cancel, budget_ms=1000),),
            cleanup=(Hook("cleanup", lambda _: calls.append("cleanup") or CleanupReport("c")),)))
        ctx = self.context([spec])
        def run(_):
            with ToolRuntime("enforce") as runtime:
                runtime.bind(ctx, [spec])
                runtime.begin_request([spec], with_tools=True)
                return execute(ctx, "fixture", {})
        parent = self.manager.submit(self.owner, "fixture-turn", run)
        self.assertTrue(started.wait(2))
        before = time.monotonic()
        self.assertTrue(self.manager.cancel(self.owner, parent.id))
        self.assertLess(time.monotonic() - before, .2)
        self.assertTrue(cancel_started.wait(2))
        finish_pre.set()
        eventually(lambda: self.manager.get(self.owner, parent.id).state == JobState.CLEANUP_FAILED)
        self.assertEqual(calls, ["cancel"])
        self.assertFalse(parent._job.done.is_set())
        finish_cancel.set()
        self.assertEqual(parent.wait(3).state, JobState.CANCELLED)
        self.assertEqual(calls, ["cancel", "cleanup"])

    def test_observer_never_calls_hooks_or_disposers_and_handler_runs_once(self):
        calls = []
        spec = self.spec(lambda *_: calls.append("handler") or "ok", lifecycle=ToolLifecycle(
            before=(Hook("deny", lambda _: calls.append("hook") or HookDecision("deny")),)),
            source_disposer=lambda: calls.append("dispose"))
        self.assertEqual(self.run_call(spec, mode="observe")[0], ("ok", False))
        self.assertEqual(calls, ["handler"])

    def test_newly_registered_tool_waits_until_next_model_request(self):
        calls = []
        one = self.spec(lambda *_: "one", name="one")
        two = self.spec(lambda *_: calls.append("two") or "two", name="two")
        parent = self.manager.begin(self.owner, "fixture-turn")
        ctx = self.context([one])
        try:
            with parent.activate(), ToolRuntime("enforce") as runtime:
                runtime.bind(ctx, [one])
                runtime.begin_request([one], with_tools=True)
                runtime.add([two])
                ctx.allowed_tools = frozenset({"one", "two"})
                ctx.dynamic_tools["two"] = two
                self.assertTrue(execute(ctx, "two", {})[1])
                self.assertEqual(calls, [])
                runtime.begin_request([one, two], with_tools=True)
                self.assertEqual(execute(ctx, "two", {}), ("two", False))
                self.assertEqual(calls, ["two"])
        finally:
            parent.finish()
        self.assertTrue(parent.wait(3).cleanup.released)

    def test_enforce_without_job_is_rejected_before_backend_start(self):
        with self.assertRaisesRegex(RegistryError, "job_runtime_mode=enforce"):
            ToolRuntime("enforce")
        backend = QwenBackend()
        with mock.patch.object(backend, "_run_started_turn") as run:
            result = backend.run("hello", None, None, self.root,
                                 {"qwen": {"qwen_tool_registry_mode": "enforce"}}, lambda *_: None)
        self.assertFalse(result["ok"])
        run.assert_not_called()

    def test_real_loop_freezes_capability_broker_reply_until_next_request(self):
        from ccb.agent.capability import CapabilityBroker
        from ccb.agent.client import StreamResult, ToolCall
        from ccb.agent.loop import LoopConfig, run_agent_loop
        from tests.test_trajectory_loop import ScriptClient
        calls = []
        spec = self.spec(lambda *_: calls.append(True) or "observation", name="probe")
        workspace = Workspace(self.root, permission="read-only")
        broker = CapabilityBroker(workspace, [spec], initial=[], explicit_allowlist=["probe"])
        client = ScriptClient([
            StreamResult(tool_calls=[
                ToolCall("request", "request_capability", {"tool_names": ["probe"], "reason": "inspect"}),
                ToolCall("guessed", "probe", {})]),
            StreamResult(tool_calls=[ToolCall("shown", "probe", {})]),
            StreamResult(text="An observation was returned."),
        ])
        parent = self.manager.begin(self.owner, "fixture-turn")
        try:
            with parent.activate():
                result = run_agent_loop(client, workspace,
                    [{"role": "system", "content": "Observe"}, {"role": "user", "content": "inspect"}],
                    [broker.tool_spec()], LoopConfig(
                        max_iterations=4, tool_registry_mode="enforce", capability_broker=broker,
                        compact_notes=False, allow_explore=False), lambda *_: None, lambda: False)
        finally:
            parent.finish()
        self.assertTrue(parent.wait(3).cleanup.released)
        self.assertEqual(calls, [True])
        guessed = next(m for m in result.messages if m.get("tool_call_id") == "guessed")
        self.assertIn("not shown", guessed["content"])
        self.assertNotIn("probe", [s["function"]["name"] for s in client.tool_schemas[0]])
        self.assertIn("probe", [s["function"]["name"] for s in client.tool_schemas[1]])

    def test_source_disposal_failure_does_not_dispose_another_owner(self):
        other = self.manager.owner("conversation-b", "turn-b")
        release = threading.Event()
        disposed = []
        self.addCleanup(release.set)
        def disposer_a():
            disposed.append("a")
            return CleanupReport("source-a", handles_released=release.is_set())
        spec_a = self.spec(lambda *_: "a", source_id="same-source", source_disposer=disposer_a)
        spec_b = self.spec(lambda *_: "b", source_id="same-source",
                           source_disposer=lambda: disposed.append("b") or CleanupReport("b"))
        parents = []
        for owner, spec in [(self.owner, spec_a), (other, spec_b)]:
            parent = self.manager.begin(owner, "fixture-turn")
            parents.append(parent)
            with parent.activate(), ToolRuntime("enforce") as runtime:
                ctx = self.context([spec])
                runtime.bind(ctx, [spec])
                runtime.begin_request([spec], with_tools=True)
                self.assertFalse(execute(ctx, "fixture", {})[1])
            parent.finish()
        self.assertEqual(parents[1].wait(2).state, JobState.SUCCEEDED)
        self.assertFalse(parents[0]._job.done.is_set())
        registry_job = eventually(lambda: next((r for r in self.manager.list(self.owner)
            if r.kind == "tool-registry" and r.state == JobState.CLEANUP_FAILED), None))
        self.assertFalse(self.manager.retry_cleanup(other, registry_job.id))
        release.set()
        self.assertTrue(self.manager.retry_cleanup(self.owner, registry_job.id))
        self.assertEqual(parents[0].wait(3).state, JobState.SUCCEEDED)
        self.assertEqual(disposed, ["a", "b", "a"])
