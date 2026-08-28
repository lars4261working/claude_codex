"""Durable trajectory model, journal, blob and redaction tests."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ccb.agent.trajectory import (
    BlobStore,
    ControlEventKind,
    EventKind,
    EventSource,
    EventState,
    EvidenceRecord,
    InterruptionState,
    SafePointQueue,
    TraceIntegrityError,
    TrajectoryError,
    TrajectoryEvent,
    TrajectoryJournal,
    TrajectoryValidationError,
    TrajectoryValidator,
    diagnostic_payload,
    event_digest,
)


class TrajectoryModelTest(unittest.TestCase):
    def _event(self, **overrides):
        values = {
            "sequence": 1,
            "timestamp": 123.25,
            "trace_id": "trace-abc",
            "turn_id": "turn-abc",
            "span_id": "span-abc",
            "parent_span_id": None,
            "kind": EventKind.TOOL_RESULT.value,
            "source": EventSource.TOOL.value,
            "task_id": "task-abc",
            "state": EventState.SUCCEEDED.value,
            "payload": {"ok": True, "path": "a.py"},
        }
        values.update(overrides)
        return TrajectoryEvent(**values)

    def test_event_round_trip_and_json_are_stable(self):
        event = self._event()
        raw = event.to_json()
        self.assertEqual(TrajectoryEvent.from_json(raw), event)
        self.assertEqual(raw, event.to_json())
        self.assertEqual(event_digest([event]), event_digest([event]))

    def test_event_rejects_invalid_shape_and_oversize_payload(self):
        with self.assertRaises(TrajectoryError):
            self._event(sequence=0)
        with self.assertRaises(TrajectoryError):
            self._event(state="made-up")
        with self.assertRaises(TrajectoryError):
            self._event(payload={"raw": "x" * 70000})

    def test_evidence_record_validates_provenance_shape(self):
        item = EvidenceRecord(
            evidence_id="evidence-1", event_sequence=3, kind="file_read",
            verified=True, tool="read_file", path="a.py", sha256="a" * 64,
            line_start=4, line_end=8, metadata={"chars": 100})
        self.assertEqual(EvidenceRecord.from_dict(item.to_dict()), item)
        with self.assertRaises(TrajectoryError):
            EvidenceRecord("e", 1, "read", True, "read_file",
                           line_start=5, line_end=None)


class TrajectoryJournalTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ccb-trace-test-"))
        self.path = self.tmp / "turn.jsonl"

    def test_append_is_monotonic_and_reopen_continues_sequence(self):
        journal = TrajectoryJournal(
            self.path, trace_id="trace-1", turn_id="turn-1")
        first = journal.append(
            EventKind.TURN_STARTED, source=EventSource.HARNESS,
            state=EventState.STARTED, durable=True)
        second = journal.append(
            EventKind.MODEL_STARTED, source=EventSource.HARNESS,
            state=EventState.STARTED)
        self.assertEqual((first.sequence, second.sequence), (1, 2))
        reopened = TrajectoryJournal(
            self.path, trace_id="trace-1", turn_id="turn-1")
        third = reopened.append(
            EventKind.MODEL_MESSAGE, source=EventSource.MODEL,
            state=EventState.SUCCEEDED)
        self.assertEqual(third.sequence, 3)
        self.assertEqual([e.sequence for e in reopened.events()], [1, 2, 3])
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_reopen_rejects_wrong_identity(self):
        journal = TrajectoryJournal(
            self.path, trace_id="trace-1", turn_id="turn-1")
        journal.append(EventKind.TURN_STARTED, source=EventSource.HARNESS,
                       state=EventState.STARTED)
        with self.assertRaises(TraceIntegrityError):
            TrajectoryJournal(self.path, trace_id="trace-2", turn_id="turn-1")

    def test_truncated_final_record_is_tolerated_but_bad_middle_is_not(self):
        journal = TrajectoryJournal(
            self.path, trace_id="trace-1", turn_id="turn-1")
        journal.append(EventKind.TURN_STARTED, source=EventSource.HARNESS,
                       state=EventState.STARTED)
        with self.path.open("ab") as handle:
            handle.write(b'{"schema_version":1,"sequence":')
        events = TrajectoryJournal.read_events(
            self.path, tolerate_truncated_final=True)
        self.assertEqual(len(events), 1)
        with self.assertRaises(TraceIntegrityError):
            TrajectoryJournal.read_events(
                self.path, tolerate_truncated_final=False)

        broken = self.tmp / "middle.jsonl"
        broken.write_bytes(b"not-json\n{}\n")
        with self.assertRaises(TraceIntegrityError):
            TrajectoryJournal.read_events(
                broken, tolerate_truncated_final=True)

    def test_duplicate_or_decreasing_sequence_is_rejected(self):
        event = TrajectoryEvent(
            1, 1.0, "trace-1", "turn-1", "span-1",
            EventKind.TURN_STARTED.value, EventSource.HARNESS.value,
            EventState.STARTED.value, "turn-1")
        self.path.write_text(event.to_json() + "\n" + event.to_json() + "\n")
        with self.assertRaises(TraceIntegrityError):
            TrajectoryJournal.read_events(self.path)


class BlobAndRedactionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ccb-blob-test-"))

    def test_blob_round_trip_deduplicates_and_checks_digest(self):
        store = BlobStore(self.tmp, max_bytes=1000)
        ref = store.put("hello")
        self.assertEqual(store.get(ref), b"hello")
        self.assertEqual(store.put(b"hello").sha256, ref.sha256)
        target = self.tmp / ref.sha256[:2] / ref.sha256[2:]
        self.assertEqual(target.stat().st_mode & 0o777, 0o600)
        target.write_bytes(b"tampered")
        with self.assertRaises(TraceIntegrityError):
            store.get(ref)

    def test_blob_hard_size_limit(self):
        store = BlobStore(self.tmp, max_bytes=4)
        with self.assertRaises(TrajectoryError):
            store.put(b"12345")

    def test_diagnostic_redaction_is_deterministic_and_bounded(self):
        raw = {
            "password": "hunter2",
            "nested": {
                "authorization": "Bearer abcdefghijklmnop",
                "path": "/Users/alice/private/code.py",
                "message": "api_key=super-secret-value " + "x" * 1000,
            },
            "binary": b"secret bytes",
        }
        first = diagnostic_payload(raw, inline_chars=160)
        second = diagnostic_payload(raw, inline_chars=160)
        self.assertEqual(first, second)
        encoded = json.dumps(first, sort_keys=True)
        self.assertNotIn("hunter2", encoded)
        self.assertNotIn("alice", encoded)
        self.assertNotIn("super-secret-value", encoded)
        self.assertIn("REDACTED", encoded)
        self.assertIn("BYTES", encoded)


class TrajectoryValidatorTest(unittest.TestCase):
    def _event(self, sequence, kind, span, *, parent=None, state="succeeded",
               payload=None, task="turn-1", source="harness"):
        return TrajectoryEvent(
            sequence=sequence, timestamp=float(sequence), trace_id="trace-1",
            turn_id="turn-1", span_id=span, parent_span_id=parent,
            kind=kind, source=source, task_id=task, state=state,
            payload=payload or {})

    def _normal_flow(self):
        return [
            self._event(1, EventKind.MODEL_MESSAGE, "model-1",
                        source=EventSource.MODEL,
                        payload={"tool_calls": [
                            {"call_id": "call-1", "tool": "read_file"}]}),
            self._event(2, EventKind.TOOL_STARTED, "tool-1",
                        parent="model-1", state=EventState.STARTED,
                        payload={"call_id": "call-1", "tool": "read_file"}),
            self._event(3, EventKind.TOOL_RESULT, "result-1",
                        parent="tool-1",
                        payload={"call_id": "call-1", "tool": "read_file",
                                 "placeholder": False,
                                 "evidence_ids": ["evidence-1"]}),
        ]

    def test_valid_tool_flow_and_strict_missing_result(self):
        report = TrajectoryValidator("strict").validate(self._normal_flow())
        self.assertTrue(report.valid)
        self.assertEqual(report.event_count, 3)
        with self.assertRaises(TrajectoryValidationError):
            TrajectoryValidator("strict").validate(self._normal_flow()[:2])

    def test_product_repairs_only_explicit_interruption(self):
        incomplete = self._normal_flow()[:2]
        with self.assertRaises(TrajectoryValidationError):
            TrajectoryValidator("product").validate(incomplete)
        report = TrajectoryValidator("product").validate(
            incomplete, interruption_state=InterruptionState.CANCELLED,
            interruption_reason="user stopped")
        self.assertTrue(report.valid)
        self.assertEqual(len(report.placeholders), 1)
        placeholder = report.placeholders[0]
        self.assertEqual(placeholder.state, EventState.CANCELLED.value)
        self.assertFalse(placeholder.payload()["effect_satisfied"])
        self.assertEqual(placeholder.payload()["evidence_ids"], [])
        self.assertEqual(placeholder.model_message()["tool_call_id"], "call-1")

    def test_all_placeholder_states_remain_non_evidence(self):
        incomplete = self._normal_flow()[:2]
        for state in (
                InterruptionState.PENDING, InterruptionState.CANCELLED,
                InterruptionState.FAILED,
                InterruptionState.UNKNOWN_AFTER_RESTART):
            with self.subTest(state=state.value):
                report = TrajectoryValidator("product").validate(
                    incomplete, interruption_state=state)
                payload = report.placeholders[0].payload()
                self.assertEqual(report.placeholders[0].state, state.value)
                self.assertFalse(payload["effect_satisfied"])
                self.assertEqual(payload["evidence_ids"], [])

    def test_placeholder_cannot_claim_evidence_and_late_result_is_linked(self):
        prefix = self._normal_flow()[:2]
        placeholder = self._event(
            3, EventKind.TOOL_RESULT, "placeholder-1", parent="tool-1",
            state=EventState.CANCELLED,
            payload={"call_id": "call-1", "tool": "read_file",
                     "placeholder": True, "effect_satisfied": False,
                     "evidence_ids": []})
        late = self._event(
            4, EventKind.TOOL_RESULT_LATE, "late-1", parent="tool-1",
            payload={"call_id": "call-1", "tool": "read_file",
                     "placeholder": False, "evidence_ids": ["evidence-1"]})
        self.assertTrue(TrajectoryValidator("strict").validate(
            prefix + [placeholder, late]).valid)
        bad = self._event(
            3, EventKind.TOOL_RESULT, "placeholder-bad", parent="tool-1",
            state=EventState.CANCELLED,
            payload={"call_id": "call-1", "tool": "read_file",
                     "placeholder": True, "effect_satisfied": True,
                     "evidence_ids": ["invented"]})
        with self.assertRaises(TrajectoryValidationError):
            TrajectoryValidator("strict").validate(prefix + [bad])

    def test_duplicate_and_terminal_descendant_invariants(self):
        flow = self._normal_flow()
        duplicate = self._event(
            4, EventKind.TOOL_RESULT, "result-2", parent="tool-1",
            payload={"call_id": "call-1", "tool": "read_file"})
        with self.assertRaises(TrajectoryValidationError):
            TrajectoryValidator("strict").validate(flow + [duplicate])
        terminal = self._event(
            3, EventKind.OUTCOME, "outcome-1",
            payload={"outcome": "stopped"})
        with self.assertRaises(TrajectoryValidationError):
            TrajectoryValidator("strict").validate(flow[:2] + [terminal])


class SafePointQueueTest(unittest.TestCase):
    def test_stop_and_descendant_settlement_are_idempotent(self):
        queue = SafePointQueue()
        first_stop = queue.request_stop()
        self.assertIs(queue.request_stop(), first_stop)
        first_settlement = queue.enqueue(
            ControlEventKind.DESCENDANT_SETTLED,
            {"descendant_id": "worker-1"})
        self.assertIs(queue.enqueue(
            ControlEventKind.DESCENDANT_SETTLED,
            {"descendant_id": "worker-1"}), first_settlement)
        events = queue.drain("after-tool")
        self.assertEqual([item.kind for item in events], [
            ControlEventKind.STOP.value,
            ControlEventKind.DESCENDANT_SETTLED.value,
        ])
        self.assertEqual(queue.drain("before-model"), [])

    def test_urgent_events_precede_queued_followup(self):
        queue = SafePointQueue()
        queue.queue_followup("please also inspect tests")
        queue.enqueue(ControlEventKind.TIMEOUT, {"seconds": 120})
        events = queue.drain("before-tool")
        self.assertEqual(events[0].kind, ControlEventKind.TIMEOUT.value)
        self.assertEqual(events[1].kind, ControlEventKind.FOLLOWUP.value)


if __name__ == "__main__":
    unittest.main()
