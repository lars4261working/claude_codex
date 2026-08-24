"""Focused trust-boundary tests for parent/worker loop integration.

These tests use opaque fake bundles and scripted clients.  Git admission,
worktree creation and canonical patch validation live in the worker coordinator;
this module locks down the loop/tool/completion seams around that coordinator.
"""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ccb.agent.checkpoint import build_checkpoint, restore_checkpoint
from ccb.agent.client import StreamResult, ToolCall
from ccb.agent.completion import (CompletionContract, ToolEvent,
                                  missing_effects, satisfied_effects)
from ccb.agent.loop import LoopConfig, run_agent_loop
from ccb.agent.sandbox import ToolError, Workspace
from ccb.agent.tools import (PARENT_TOOLS, WRITABLE_WORKER_TOOLS,
                             ToolContext, available_tools, execute,
                             openai_schema)


class _ScriptedClient:
    def __init__(self, steps):
        self.steps = list(steps)
        self.requests = []

    def stream(self, messages, *, tools=None, sampling=None, on_delta=None,
               on_reasoning=None):
        self.requests.append({"messages": [dict(item) for item in messages],
                              "tools": tools})
        if not self.steps:
            raise AssertionError("script exhausted")
        step = self.steps.pop(0)
        result = step(messages) if callable(step) else step
        if on_delta and result.text:
            on_delta(result.text)
        return result


def _call(name: str, arguments: dict) -> StreamResult:
    return StreamResult(tool_calls=[ToolCall("call", name, arguments)],
                        finish_reason="tool_calls")


def _text(value: str) -> StreamResult:
    return StreamResult(text=value, finish_reason="stop")


class WritableWorkerLoopTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory(prefix="ccb-worker-loop-")
        self.root = Path(self.tmp.name)
        self.workspace = Workspace(self.root, permission="workspace-write")

    def tearDown(self):
        self.tmp.cleanup()

    def test_parent_schemas_are_explicitly_gated_and_parser_safe(self):
        default_names = {spec.name for spec in available_tools(self.workspace)}
        self.assertFalse(default_names & set(PARENT_TOOLS))

        specs = available_tools(self.workspace, include_writable_workers=True)
        parent = [spec for spec in specs if spec.name in PARENT_TOOLS]
        self.assertEqual({spec.name for spec in parent},
                         {"run_writable_workers", "merge_worker_patches"})
        for schema in openai_schema(parent):
            properties = schema["function"]["parameters"]["properties"]
            self.assertTrue(properties)
            self.assertTrue(all(item["type"] in {"string", "boolean"}
                                for item in properties.values()))
        self.assertEqual(
            set(PARENT_TOOLS["run_writable_workers"].parameters["required"]),
            {"task_1", "scope_1", "independent"})

    def test_worker_allowlist_rejects_guessed_privileged_tools(self):
        forbidden = {"run_bash", "web_search", "read_webpage", "download_file",
                     "generate_image", "ask_user", "explore",
                     "run_writable_workers", "merge_worker_patches"}
        self.assertFalse(WRITABLE_WORKER_TOOLS & forbidden)
        ctx = ToolContext(self.workspace,
                          allowed_tools=frozenset(WRITABLE_WORKER_TOOLS))
        for name in sorted(forbidden):
            with self.subTest(name=name):
                output, failed = execute(ctx, name, {})
                self.assertTrue(failed)
                self.assertIn("allowlist", output)
        self.assertFalse((self.root / "escaped.txt").exists())

    def test_worker_mode_intersects_schema_and_drops_parent_hooks(self):
        launched = []
        client = _ScriptedClient([
            _call("run_writable_workers", {
                "task_1": "escape", "scope_1": "escaped.txt",
                "independent": True,
            }),
            _text("我沒有執行被禁止的工具。"),
        ])
        result = run_agent_loop(
            client, self.workspace,
            [{"role": "system", "content": "worker"},
             {"role": "user", "content": "檢查任務"}],
            available_tools(self.workspace, include_writable_workers=True),
            LoopConfig(worker_mode=True,
                       worker_launcher=lambda args: launched.append(args),
                       worker_merger=lambda bundle: "merged",
                       max_iterations=4),
            lambda *_: None, lambda: False)
        advertised = {item["function"]["name"]
                      for item in client.requests[0]["tools"]}
        self.assertLessEqual(advertised, WRITABLE_WORKER_TOOLS)
        self.assertFalse(advertised & set(PARENT_TOOLS))
        self.assertEqual(launched, [])
        self.assertTrue(result.ok, result.error)

    def test_bundle_registry_is_ephemeral_single_use_and_parent_only(self):
        opaque = {"worker_events": [
            ToolEvent(1, "edit_file", True, changed=True),
            ToolEvent(2, "run_tests", True, command="pytest -q", returncode=0),
        ]}
        merged = []
        ctx = ToolContext(
            self.workspace,
            allowed_tools=frozenset(PARENT_TOOLS),
            worker_launcher=lambda args: (opaque, "two isolated results ready"),
            worker_merger=lambda bundle: merged.append(bundle) or "published",
        )
        output, failed = execute(ctx, "run_writable_workers", {
            "task_1": "edit a", "scope_1": "a.py",
            "task_2": "edit b", "scope_2": "b.py",
            "independent": True,
        })
        self.assertFalse(failed, output)
        bundle_id = re.search(r"bundle_id=([^\s]+)", output).group(1)
        self.assertIn(bundle_id, ctx.worker_bundles)
        self.assertEqual([event.tool for event in ctx.events],
                         ["run_writable_workers"])
        self.assertIsNone(ctx.events[0].changed)
        self.assertNotIn("worker_events", output)

        output, failed = execute(ctx, "merge_worker_patches",
                                 {"bundle_id": bundle_id})
        self.assertFalse(failed, output)
        self.assertEqual(merged, [opaque])
        self.assertNotIn(bundle_id, ctx.worker_bundles)
        self.assertTrue(ctx.events[-1].ok)
        self.assertTrue(ctx.events[-1].changed)

        replay, failed = execute(ctx, "merge_worker_patches",
                                 {"bundle_id": bundle_id})
        self.assertTrue(failed)
        self.assertIn("已使用", replay)
        self.assertFalse(ctx.events[-1].ok)

    def test_failed_merge_consumes_bundle_without_mutation_evidence(self):
        ctx = ToolContext(
            self.workspace,
            allowed_tools=frozenset(PARENT_TOOLS),
            worker_launcher=lambda args: (object(), "ready"),
            worker_merger=lambda bundle: (_ for _ in ()).throw(
                ToolError("integration conflict")),
        )
        output, failed = execute(ctx, "run_writable_workers", {
            "task_1": "edit", "scope_1": "a.py", "independent": True,
        })
        self.assertFalse(failed, output)
        bundle_id = re.search(r"bundle_id=([^\s]+)", output).group(1)
        _, failed = execute(ctx, "merge_worker_patches",
                            {"bundle_id": bundle_id})
        self.assertTrue(failed)
        self.assertNotIn(bundle_id, ctx.worker_bundles)
        self.assertFalse(ctx.events[-1].ok)
        self.assertIsNone(ctx.events[-1].changed)

    def test_oversized_bundle_summary_fails_instead_of_tool_clipping(self):
        ctx = ToolContext(
            self.workspace, result_max_chars=1_000,
            allowed_tools=frozenset(PARENT_TOOLS),
            worker_launcher=lambda args: (object(), "x" * 2_000),
            worker_merger=lambda bundle: "must not merge",
        )
        output, failed = execute(ctx, "run_writable_workers", {
            "task_1": "edit", "scope_1": "a.py", "independent": True,
        })
        self.assertTrue(failed)
        self.assertIn("拒絕登記", output)
        self.assertNotIn("已省略", output)
        self.assertEqual(ctx.worker_bundles, {})

    def test_loop_keeps_bundle_between_parent_tool_rounds(self):
        opaque = {"events": [
            ToolEvent(1, "edit_file", True, path="worker-only.py", changed=True),
            ToolEvent(2, "run_tests", True, command="pytest -q", returncode=0),
        ]}
        merged = []

        def merge_step(messages):
            tool_text = "\n".join(str(item.get("content") or "")
                                  for item in messages if item.get("role") == "tool")
            bundle_id = re.search(r"bundle_id=([^\s]+)", tool_text).group(1)
            return _call("merge_worker_patches", {"bundle_id": bundle_id})

        def merger(bundle):
            self.assertIs(bundle, opaque)
            (self.root / "merged.py").write_text("VALUE = 1\n", encoding="utf-8")
            merged.append(bundle)
            return "published merged.py"

        client = _ScriptedClient([
            _call("run_writable_workers", {
                "task_1": "create merged.py", "scope_1": "merged.py",
                "independent": True,
            }),
            merge_step,
            _text("已合併。"),
        ])
        specs = available_tools(
            self.workspace,
            ["run_writable_workers", "merge_worker_patches"],
            include_writable_workers=True)
        result = run_agent_loop(
            client, self.workspace,
            [{"role": "system", "content": "parent"},
             {"role": "user", "content": "請實作程式檔案功能"}],
            specs,
            LoopConfig(worker_launcher=lambda args: (opaque, "ready"),
                       worker_merger=merger, max_iterations=5),
            lambda *_: None, lambda: False)
        self.assertTrue(result.ok, result.error)
        self.assertEqual(merged, [opaque])
        self.assertEqual(result.completion["satisfied_effects"], ["mutation"])
        self.assertEqual([event.tool for event in result.events],
                         ["run_writable_workers", "merge_worker_patches"])
        self.assertNotIn("edit_file", [event.tool for event in result.events])
        self.assertNotIn("run_tests", [event.tool for event in result.events])
        self.assertTrue((self.root / "merged.py").is_file())

    def test_worker_contract_override_makes_isolated_tests_advisory(self):
        client = _ScriptedClient([
            _call("write_file", {"path": "worker.py", "content": "VALUE = 1\n"}),
            _text("已完成 worker 修改。"),
        ])
        specs = available_tools(self.workspace, ["write_file", "run_tests"])
        result = run_agent_loop(
            client, self.workspace,
            [{"role": "system", "content": "worker"},
             {"role": "user", "content": "請建立程式檔案 worker.py"}],
            specs,
            LoopConfig(worker_mode=True, max_iterations=4,
                       contract_override=CompletionContract(
                           require_mutation=True, require_tests=False)),
            lambda *_: None, lambda: False)
        self.assertTrue(result.ok, result.error)
        self.assertEqual(result.completion["required_effects"], ["mutation"])
        self.assertEqual(result.completion["satisfied_effects"], ["mutation"])
        self.assertEqual([event.tool for event in result.events], ["write_file"])
        self.assertEqual(result.todos, [])
        self.assertTrue(result.todos_complete)

    def test_worker_event_journals_are_fresh_per_nested_loop(self):
        specs = available_tools(self.workspace, ["write_file"])

        def run(path):
            return run_agent_loop(
                _ScriptedClient([
                    _call("write_file", {"path": path, "content": "VALUE = 1\n"}),
                    _text("完成。"),
                ]),
                self.workspace,
                [{"role": "system", "content": "worker"},
                 {"role": "user", "content": f"請建立程式檔案 {path}"}],
                specs,
                LoopConfig(worker_mode=True, max_iterations=4,
                           contract_override=CompletionContract(
                               require_mutation=True)),
                lambda *_: None, lambda: False)

        first = run("first.py")
        second = run("second.py")
        self.assertTrue(first.ok, first.error)
        self.assertTrue(second.ok, second.error)
        self.assertIsNot(first.events, second.events)
        self.assertEqual([event.sequence for event in first.events], [1])
        self.assertEqual([event.sequence for event in second.events], [1])
        self.assertEqual(first.events[0].path,
                         str((self.root / "first.py").resolve()))
        self.assertEqual(second.events[0].path,
                         str((self.root / "second.py").resolve()))

    def test_worker_with_unfinished_todo_is_failed(self):
        client = _ScriptedClient([
            _call("todo", {"list": "[~] finish implementation"}),
            _call("write_file", {"path": "worker.py", "content": "VALUE = 1\n"}),
            _text("已完成。"),
        ])
        specs = available_tools(self.workspace, ["todo", "write_file"])
        result = run_agent_loop(
            client, self.workspace,
            [{"role": "system", "content": "worker"},
             {"role": "user", "content": "請建立程式檔案 worker.py"}],
            specs,
            LoopConfig(worker_mode=True, max_iterations=5,
                       contract_override=CompletionContract(require_mutation=True)),
            lambda *_: None, lambda: False)
        self.assertFalse(result.ok)
        self.assertFalse(result.todos_complete)
        self.assertIn("todo", result.error)

    def test_parent_tests_must_follow_successful_worker_merge(self):
        contract = CompletionContract(require_mutation=True, require_tests=True)
        events = [
            ToolEvent(1, "run_writable_workers", True),
            ToolEvent(2, "run_tests", True, command="pytest -q", returncode=0),
        ]
        self.assertEqual(satisfied_effects(contract, events), {"tests"})
        events.append(ToolEvent(3, "merge_worker_patches", True,
                                path="/repo", changed=True))
        self.assertEqual(satisfied_effects(contract, events), {"mutation"})
        self.assertEqual(missing_effects(contract, events), ("tests",))
        events.append(ToolEvent(4, "run_tests", True,
                                command="pytest -q", returncode=0))
        self.assertEqual(missing_effects(contract, events), ())

    def test_worker_write_scope_is_enforced_below_every_write_tool(self):
        (self.root / "src").mkdir()
        (self.root / "src" / "existing.py").write_text("OLD = 1\n",
                                                         encoding="utf-8")
        worker = Workspace(
            self.root, permission="workspace-write",
            write_scopes=["src/existing.py", "generated/"],
        )
        ctx = ToolContext(worker,
                          allowed_tools=frozenset({"write_file", "edit_file",
                                                   "apply_patch"}))
        output, failed = execute(ctx, "edit_file", {
            "path": "src/existing.py", "old_text": "OLD = 1",
            "new_text": "OLD = 2",
        })
        self.assertFalse(failed, output)
        output, failed = execute(ctx, "write_file", {
            "path": "generated/new.py", "content": "NEW = 1\n",
        })
        self.assertFalse(failed, output)
        for path in ("other.py", "src/existing.py.bak", "src/new.py"):
            with self.subTest(path=path):
                output, failed = execute(ctx, "write_file",
                                         {"path": path, "content": "escape\n"})
                self.assertTrue(failed)
                self.assertIn("超出指派範圍", output)
                self.assertFalse((self.root / path).exists())

        patch = ("diff --git a/other.py b/other.py\n"
                 "new file mode 100644\n"
                 "--- /dev/null\n+++ b/other.py\n"
                 "@@ -0,0 +1 @@\n+escape\n")
        output, failed = execute(ctx, "apply_patch", {"patch": patch})
        self.assertTrue(failed)
        self.assertIn("超出指派範圍", output)
        with self.assertRaises(ValueError):
            Workspace(self.root, write_scopes=["../escape/"])

    def test_launch_event_and_bundle_are_not_durable_but_merge_is(self):
        contract = CompletionContract(require_mutation=True, require_tests=True)
        raw = build_checkpoint(
            "請實作功能", contract,
            [ToolEvent(1, "run_writable_workers", True),
             ToolEvent(2, "merge_worker_patches", True,
                       path=str(self.root), changed=True)],
            [],
        )
        self.assertEqual([item["tool"] for item in raw["events"]],
                         ["merge_worker_patches"])
        restored = restore_checkpoint(raw)
        self.assertEqual([event.tool for event in restored.events],
                         ["merge_worker_patches"])


if __name__ == "__main__":
    unittest.main()
