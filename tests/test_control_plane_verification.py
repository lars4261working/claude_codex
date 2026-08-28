"""Semantic outcome, evidence, audit, verifier and recovery boundary tests."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ccb.agent import completion
from ccb.agent.audit import (
    AuditContract, AuditFinding, AuditReport, validate_report,
)
from ccb.agent.evidence import EvidenceLedger
from ccb.agent.failure import (
    IdleWatchdog, RecoveryFuse, RetryLedger, classify_failure,
)
from ccb.agent.outcome import (
    OutcomeFacts, OutcomeMachine, decide_outcome, legacy_transport_ok,
)
from ccb.agent.trajectory import (
    EventKind, EventSource, EventState, TrajectoryError, TrajectoryEvent,
)
from ccb.agent.verifier import ProcessVerifier, QualityVerifier, ResultVerifier


def settled_event(sequence=1):
    return TrajectoryEvent(
        sequence=sequence, timestamp=1, trace_id="trace-1", turn_id="turn-1",
        span_id=f"result-{sequence}", parent_span_id=None,
        kind=EventKind.TOOL_RESULT, source=EventSource.TOOL,
        task_id="turn-1", state=EventState.SUCCEEDED,
        payload={"call_id": f"call-{sequence}", "tool": "read_file"})


class OutcomeTest(unittest.TestCase):
    def test_transport_ok_is_not_semantic_complete(self):
        outcome = decide_outcome(OutcomeFacts(
            transport_ok=True, result_verified=False, process_verified=True,
            declared_scope_complete=False))
        self.assertEqual(outcome, "partial")
        self.assertTrue(legacy_transport_ok(outcome, execution_healthy=True))

    def test_normal_no_tool_chat_can_complete(self):
        self.assertEqual(decide_outcome(OutcomeFacts(
            transport_ok=True, result_verified=True, process_verified=True,
            quality_verified=True, declared_scope_complete=True)), "complete")

    def test_outcome_machine_is_one_way_and_idempotent(self):
        machine = OutcomeMachine()
        self.assertEqual(machine.settle("stopped"), "stopped")
        self.assertEqual(machine.settle("stopped"), "stopped")
        with self.assertRaises(TrajectoryError):
            machine.settle("complete")


class EvidenceAndAuditTest(unittest.TestCase):
    def setUp(self):
        self.ledger = EvidenceLedger()
        self.source = settled_event()
        self.fact = completion.ToolEvent(
            sequence=1, tool="read_file", ok=True, path="src/a.c")
        self.record = self.ledger.issue(
            evidence_id=self.ledger.reserve_id(), tool_event=self.fact,
            source_event=self.source, output="line 1")

    def test_harness_issues_provenance_and_rejects_placeholder(self):
        self.assertTrue(self.record.verified)
        self.assertEqual(self.record.event_sequence, self.source.sequence)
        self.assertEqual(self.record.path, "src/a.c")
        with self.assertRaises(TrajectoryError):
            self.ledger.issue(
                evidence_id=self.ledger.reserve_id(), tool_event=self.fact,
                source_event=self.source, output="x", placeholder=True)

    def test_audit_submission_validates_references_and_bounded_coverage(self):
        contract = AuditContract(
            target_id="tree-1", target_kind="source-tree",
            declared_scope=("web", "sdpmgr"), exclusions=("generated",),
            max_findings=2)
        valid = AuditReport(
            target_id="tree-1", outcome="partial", covered_scope=("web",),
            exclusions=("generated",), findings=(AuditFinding(
                claim="bounds check missing", severity="high",
                evidence_ids=(self.record.evidence_id,)),))
        decision = validate_report(valid, contract, self.ledger)
        self.assertTrue(decision.accepted)
        self.assertEqual(decision.coverage_ratio, 0.5)

        false_complete = AuditReport(
            target_id="tree-1", outcome="complete", covered_scope=("web",),
            exclusions=("generated",), findings=valid.findings)
        self.assertFalse(validate_report(
            false_complete, contract, self.ledger).accepted)
        invented = AuditReport(
            target_id="tree-1", outcome="partial", covered_scope=("web",),
            exclusions=("generated",), findings=(AuditFinding(
                claim="unsupported", severity="medium",
                evidence_ids=("evidence-invented",)),))
        self.assertFalse(validate_report(invented, contract, self.ledger).accepted)

    def test_result_and_quality_verifiers_do_not_fabricate_approval(self):
        result = ResultVerifier().verify(
            completion.CompletionContract(), [self.fact], self.ledger)
        self.assertTrue(result.passed)
        unavailable = QualityVerifier().review(
            user_goal="audit", proposed_report="none", claims=[],
            ledger=self.ledger)
        self.assertFalse(unavailable.available)
        self.assertIsNone(unavailable.passed)
        rejected = QualityVerifier().review(
            user_goal="audit", proposed_report="claim", claims=[{
                "claim": "x", "evidence_ids": ["invented"]}],
            ledger=self.ledger)
        self.assertFalse(rejected.passed)


class ProcessAndRecoveryTest(unittest.TestCase):
    def test_process_verifier_vetoes_permission_and_malformed_trajectory(self):
        event = settled_event()
        decision = ProcessVerifier().verify(
            [event], permission_violations=["write outside workspace"])
        self.assertFalse(decision.passed)
        self.assertTrue(any("permission" in reason
                            for reason in decision.reasons))

    def test_failure_counters_watchdog_and_non_recursive_fuse(self):
        failure = classify_failure("connection idle")
        self.assertTrue(failure.retryable)
        ledger = RetryLedger(per_category_limit=3, identical_limit=1)
        self.assertTrue(ledger.record(failure))
        self.assertFalse(ledger.record(failure))

        clock = {"now": 10.0}
        watchdog = IdleWatchdog(5, clock=lambda: clock["now"])
        clock["now"] = 16.0
        self.assertTrue(watchdog.expired())
        with self.assertRaises(TimeoutError):
            watchdog.require_live("helper")

        fuse = RecoveryFuse(max_entries=1)
        self.assertTrue(fuse.enter())
        self.assertFalse(fuse.enter())
        fuse.leave()
        self.assertFalse(fuse.enter(), "recovery cannot recursively restart itself")


if __name__ == "__main__":
    unittest.main()
