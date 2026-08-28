"""Layered deterministic and optional quality verification."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Iterable

from . import completion
from .evidence import EvidenceLedger
from .handoff import build_reviewer_handoff
from .trajectory import (
    TrajectoryEvent,
    TrajectoryValidationError,
    TrajectoryValidator,
    new_id,
)


@dataclass(frozen=True)
class VerificationDecision:
    layer: str
    passed: bool
    reasons: tuple[str, ...] = ()
    evidence_ids: tuple[str, ...] = ()
    uncertainty: str = ""


class ResultVerifier:
    def verify(self, contract: completion.CompletionContract,
               tool_events: Iterable[completion.ToolEvent],
               ledger: EvidenceLedger, *,
               require_evidence: bool = True) -> VerificationDecision:
        events = list(tool_events)
        missing = completion.missing_effects(contract, events)
        reasons = list(completion.missing_labels(missing))
        verified = tuple(record.evidence_id for record in ledger.records
                         if record.verified)
        if require_evidence and contract.is_action and not verified:
            reasons.append("required effects have no Harness-issued verified evidence")
        return VerificationDecision(
            layer="result", passed=not reasons,
            reasons=tuple(reasons), evidence_ids=verified)


class ProcessVerifier:
    def verify(self, trajectory: Iterable[TrajectoryEvent], *,
               permission_violations: Iterable[str] = (),
               stale_reads: Iterable[str] = (),
               prohibited_shortcuts: Iterable[str] = ()) -> VerificationDecision:
        reasons = []
        try:
            TrajectoryValidator("strict").validate(list(trajectory))
        except TrajectoryValidationError as exc:
            reasons.append(f"trajectory: {exc}")
        reasons.extend(f"permission/order: {item}"
                       for item in permission_violations)
        reasons.extend(f"stale read: {item}" for item in stale_reads)
        reasons.extend(f"prohibited shortcut: {item}"
                       for item in prohibited_shortcuts)
        return VerificationDecision(
            layer="process", passed=not reasons, reasons=tuple(reasons))


@dataclass(frozen=True)
class QualityReview:
    available: bool
    passed: bool | None
    reasons: tuple[str, ...] = ()
    evidence_ids: tuple[str, ...] = ()
    uncertainty: str = ""
    reviewer: str = "deterministic"


class QualityVerifier:
    """Validate claim references; optional LLM review is isolated and default-off."""

    def __init__(self, adapter: Callable[[str], dict] | None = None):
        self.adapter = adapter

    def review(self, *, user_goal: str, proposed_report: str,
               claims: Iterable[dict], ledger: EvidenceLedger,
               rubric: str = "Every material claim must cite verified evidence.") \
            -> QualityReview:
        evidence_ids: list[str] = []
        reasons: list[str] = []
        for index, claim in enumerate(claims, 1):
            references = claim.get("evidence_ids") if isinstance(claim, dict) else None
            references = list(references or [])
            check = ledger.check_references(references)
            evidence_ids.extend(check.valid)
            if not references:
                reasons.append(f"claim {index} has no evidence reference")
            if check.unknown:
                reasons.append(f"claim {index} uses unknown evidence: "
                               + ", ".join(check.unknown))
            if check.unverified:
                reasons.append(f"claim {index} uses unverified evidence: "
                               + ", ".join(check.unverified))
        if reasons:
            return QualityReview(
                available=True, passed=False, reasons=tuple(reasons),
                evidence_ids=tuple(dict.fromkeys(evidence_ids)),
                uncertainty="unsupported claims were deterministically rejected")
        if self.adapter is None:
            return QualityReview(
                available=False, passed=None,
                evidence_ids=tuple(dict.fromkeys(evidence_ids)),
                uncertainty="optional quality reviewer is disabled",
                reviewer="unavailable")

        evidence_text = "\n".join(
            str(record.to_dict()) for record in ledger.records)
        handoff = build_reviewer_handoff(
            task_id=new_id("review"), user_goal=user_goal, rubric=rubric,
            proposed_report=proposed_report, evidence=evidence_text)
        try:
            raw = self.adapter(handoff)
        except Exception as exc:  # noqa: BLE001 - reviewer cannot break facts
            return QualityReview(
                available=False, passed=None,
                evidence_ids=tuple(dict.fromkeys(evidence_ids)),
                uncertainty=f"quality reviewer unavailable: {type(exc).__name__}",
                reviewer="unavailable")
        if not isinstance(raw, dict):
            return QualityReview(
                available=False, passed=None,
                evidence_ids=tuple(dict.fromkeys(evidence_ids)),
                uncertainty="quality reviewer returned an invalid shape",
                reviewer="unavailable")
        return QualityReview(
            available=True,
            passed=bool(raw.get("passed")),
            reasons=tuple(str(value) for value in (raw.get("reasons") or []))[:20],
            evidence_ids=tuple(dict.fromkeys(evidence_ids)),
            uncertainty=str(raw.get("uncertainty") or "not reported")[:1000],
            reviewer=str(raw.get("reviewer") or "optional-llm")[:120],
        )
