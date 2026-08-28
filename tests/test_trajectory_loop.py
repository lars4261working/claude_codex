"""Deterministic trajectory/stop race tests without a real model server."""

import sys
import tempfile
import unittest
import copy
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ccb.agent.client import StreamResult, ToolCall
from ccb.agent.capability import CapabilityBroker
from ccb.agent.loop import LoopConfig, run_agent_loop
from ccb.agent.sandbox import NEED_READ, Workspace
from ccb.agent.tools import ToolSpec, available_tools
from ccb.agent.trajectory import (
    EventKind,
    EventSource,
    EventState,
    InterruptionState,
    SafePointQueue,
    TrajectoryJournal,
    TrajectoryValidator,
)
from ccb.chat.conversation import Conversation


class ScriptClient:
    def __init__(self, responses, callbacks=None):
        self.responses = list(responses)
        self.callbacks = dict(callbacks or {})
        self.calls = 0
        self.requests = []
        self.tool_schemas = []

    def stream(self, messages, *, tools=None, sampling=None, on_delta=None,
               on_reasoning=None):
        index = self.calls
        self.calls += 1
        self.requests.append(copy.deepcopy(messages))
        self.tool_schemas.append(copy.deepcopy(tools))
        response = self.responses[min(index, len(self.responses) - 1)]
        callback = self.callbacks.get(index)
        if callback:
            callback()
        if response.text and on_delta:
            on_delta(response.text)
        return response


class TrajectoryLoopRaceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ccb-trajectory-loop-"))
        self.workspace = Workspace(self.tmp, permission="read-only")

    def _journal(self, name="turn"):
        return TrajectoryJournal(
            self.tmp / f"{name}.jsonl", trace_id=f"trace-{name}",
            turn_id=f"turn-{name}")

    @staticmethod
    def _probe(handler):
        return ToolSpec(
            name="probe", description="bounded test probe",
            parameters={"type": "object", "properties": {}},
            need=NEED_READ, handler=handler, summary=lambda _: "probe")

    def _run(self, client, specs, journal, queue, stopped=lambda: False,
             **config_overrides):
        config = LoopConfig(
            max_iterations=4, turn_timeout=30, compact_notes=False,
            show_thinking=False, trajectory_journal=journal,
            trajectory_enforce=True, control_events=queue,
            **config_overrides)
        return run_agent_loop(
            client, self.workspace,
            [{"role": "system", "content": "test"},
             {"role": "user", "content": "inspect the target"}],
            specs, config, lambda *_: None, stopped)

    def test_stop_before_tool_start_writes_cancelled_placeholder(self):
        queue = SafePointQueue()
        client = ScriptClient([
            StreamResult(tool_calls=[ToolCall("call-1", "probe", {})])
        ], callbacks={0: queue.request_stop})
        journal = self._journal("before")
        outcome = self._run(
            client, [self._probe(lambda *_: "must not run")], journal, queue)
        events = journal.events()
        starts = [event for event in events
                  if event.kind == EventKind.TOOL_STARTED.value]
        results = [event for event in events
                   if event.kind == EventKind.TOOL_RESULT.value]
        self.assertEqual(starts, [])
        self.assertEqual(len(results), 1)
        self.assertTrue(results[0].payload["placeholder"])
        self.assertEqual(results[0].state, EventState.CANCELLED.value)
        self.assertEqual(results[0].payload["evidence_ids"], [])
        self.assertEqual(outcome.outcome, "stopped")
        self.assertTrue(TrajectoryValidator("strict").validate(events).valid)

    def test_stop_during_tool_keeps_real_settlement(self):
        queue = SafePointQueue()

        def handler(_ctx, _args):
            queue.request_stop("during-tool")
            return "observed before cancellation"

        client = ScriptClient([
            StreamResult(tool_calls=[ToolCall("call-1", "probe", {})]),
            StreamResult(text="unused"),
        ])
        journal = self._journal("during")
        outcome = self._run(client, [self._probe(handler)], journal, queue)
        results = [event for event in journal.events()
                   if event.kind == EventKind.TOOL_RESULT.value]
        self.assertEqual(len(results), 1)
        self.assertFalse(results[0].payload["placeholder"])
        self.assertEqual(results[0].state, EventState.SUCCEEDED.value)
        self.assertEqual(outcome.outcome, "stopped")

        conversation = Conversation.new(self.tmp / "chat")
        conversation.add_user("inspect the target")
        conversation.add_assistant(
            "qwen", "Qwen3.8-27B", outcome.text, outcome.ok,
            outcome.error, outcome.activities,
            completion=outcome.completion)
        replay = conversation.build_messages("qwen")
        assistant = next(message["content"] for message in replay
                         if message["role"] == "assistant")
        self.assertIn("probe 完成", assistant)
        self.assertIn("observed before cancellation", assistant)
        self.assertIn("尚未整理成最終結論", assistant)
        self.assertIn("尚未完成驗證", assistant)

    def test_stop_during_explore_preserves_parent_tool_settlement(self):
        stopped = {"value": False}
        queue = SafePointQueue()

        def stop_subloop():
            stopped["value"] = True

        client = ScriptClient([
            StreamResult(tool_calls=[ToolCall(
                "call-explore", "explore",
                {"task": "inspect files", "focus": "."})]),
            StreamResult(tool_calls=[ToolCall(
                "call-read", "read_file", {"path": "missing.txt"})]),
        ], callbacks={1: stop_subloop})
        journal = self._journal("explore")
        specs = available_tools(self.workspace, ["explore"])
        outcome = self._run(
            client, specs, journal, queue,
            stopped=lambda: stopped["value"])
        parent_results = [
            event for event in journal.events()
            if event.kind == EventKind.TOOL_RESULT.value
            and event.payload.get("call_id") == "call-explore"]
        self.assertEqual(len(parent_results), 1)
        self.assertFalse(parent_results[0].payload["placeholder"])
        self.assertEqual(outcome.outcome, "stopped")

    def test_process_restart_repairs_inflight_call_as_unknown(self):
        journal = self._journal("restart")
        model = journal.append(
            EventKind.MODEL_MESSAGE, source=EventSource.MODEL,
            state=EventState.SUCCEEDED,
            payload={"tool_calls": [
                {"call_id": "call-1", "tool": "probe"}]}, durable=True)
        start = journal.append(
            EventKind.TOOL_STARTED, source=EventSource.HARNESS,
            state=EventState.STARTED, parent_span_id=model.span_id,
            payload={"call_id": "call-1", "tool": "probe"}, durable=True)
        reopened = TrajectoryJournal(
            journal.path, trace_id=journal.trace_id, turn_id=journal.turn_id)
        report = TrajectoryValidator("product").validate(
            reopened.events(),
            interruption_state=InterruptionState.UNKNOWN_AFTER_RESTART,
            interruption_reason="process restarted")
        self.assertEqual(len(report.placeholders), 1)
        settlement = report.placeholders[0].append_to(reopened)
        self.assertEqual(settlement.parent_span_id, start.span_id)
        self.assertEqual(settlement.state,
                         EventState.UNKNOWN_AFTER_RESTART.value)
        self.assertTrue(TrajectoryValidator("strict").validate(
            reopened.events()).valid)

    def test_status_is_on_current_user_then_latest_tool_result(self):
        queue = SafePointQueue()
        client = ScriptClient([
            StreamResult(tool_calls=[ToolCall("call-1", "probe", {})]),
            StreamResult(text="final observation"),
        ])
        journal = self._journal("status")
        outcome = self._run(
            client, [self._probe(lambda *_: "observed")], journal, queue,
            status_v2=True)
        self.assertTrue(outcome.ok)
        first_users = [message for message in client.requests[0]
                       if message.get("role") == "user"]
        self.assertEqual(len(first_users), 1)
        self.assertIn("<agent_status", first_users[-1]["content"])
        second = client.requests[1]
        self.assertEqual(sum(1 for message in second
                             if message.get("role") == "user"), 1)
        latest_tool = next(message for message in reversed(second)
                           if message.get("role") == "tool")
        self.assertIn("<agent_status", latest_tool["content"])
        self.assertIn('"tool_calls": 1', latest_tool["content"])

    def test_capability_activates_only_after_settlement_safe_point(self):
        probe = self._probe(lambda *_: "new capability worked")
        broker = CapabilityBroker(
            self.workspace, [probe], initial=[],
            explicit_allowlist=["probe"])
        request_spec = broker.tool_spec()
        client = ScriptClient([
            StreamResult(tool_calls=[ToolCall(
                "call-request", "request_capability",
                {"tool_names": ["probe"], "reason": "inspect"})]),
            StreamResult(tool_calls=[ToolCall("call-probe", "probe", {})]),
            StreamResult(text="done"),
        ])
        outcome = self._run(
            client, [request_spec], self._journal("escalation"),
            SafePointQueue(), capability_broker=broker)
        first_names = {item["function"]["name"]
                       for item in client.tool_schemas[0]}
        second_names = {item["function"]["name"]
                        for item in client.tool_schemas[1]}
        self.assertNotIn("probe", first_names)
        self.assertIn("probe", second_names)
        self.assertTrue(outcome.ok)
        self.assertTrue(any("能力已在安全邊界啟用" in item
                            for item in outcome.activities))


if __name__ == "__main__":
    unittest.main()
