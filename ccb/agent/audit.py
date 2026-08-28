"""Bounded audit contracts and evidence-referenced report proposals."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

from .evidence import EvidenceLedger
from .trajectory import TrajectoryError, TurnOutcome, clip_preview


SEVERITIES = frozenset({"critical", "high", "medium", "low", "info"})


@dataclass(frozen=True)
class AuditContract:
    target_id: str
    target_kind: str
    declared_scope: tuple[str, ...]
    exclusions: tuple[str, ...] = ()
    max_files: int = 100
    max_seconds: int = 900
    max_findings: int = 50

    def __post_init__(self) -> None:
        if not self.target_id or not self.target_kind:
            raise TrajectoryError("audit target identity and kind are required")
        if not self.declared_scope:
            raise TrajectoryError("audit needs a non-empty bounded scope")
        for name in ("max_files", "max_seconds", "max_findings"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise TrajectoryError(f"audit {name} must be positive")

    def to_dict(self) -> dict:
        return {
            "target_id": self.target_id,
            "target_kind": self.target_kind,
            "declared_scope": list(self.declared_scope),
            "exclusions": list(self.exclusions),
            "budgets": {"max_files": self.max_files,
                        "max_seconds": self.max_seconds,
                        "max_findings": self.max_findings},
        }


@dataclass(frozen=True)
class AuditFinding:
    claim: str
    severity: str
    evidence_ids: tuple[str, ...]
    location: str = ""
    uncertainty: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "claim", clip_preview(self.claim, 2000))
        if not self.claim:
            raise TrajectoryError("audit finding claim is required")
        if self.severity not in SEVERITIES:
            raise TrajectoryError("invalid audit finding severity")
        if not self.evidence_ids:
            raise TrajectoryError("audit finding must reference issued evidence")
        if len(self.evidence_ids) > 20:
            raise TrajectoryError("audit finding has too many evidence references")


@dataclass(frozen=True)
class AuditReport:
    target_id: str
    outcome: str
    covered_scope: tuple[str, ...]
    exclusions: tuple[str, ...]
    findings: tuple[AuditFinding, ...] = field(default_factory=tuple)
    summary: str = ""

    def __post_init__(self) -> None:
        if self.outcome not in (TurnOutcome.COMPLETE.value,
                                TurnOutcome.PARTIAL.value):
            raise TrajectoryError("audit report outcome must be complete or partial")
        object.__setattr__(self, "summary", clip_preview(self.summary, 4000))


@dataclass(frozen=True)
class AuditSubmissionDecision:
    accepted: bool
    errors: tuple[str, ...]
    verified_finding_count: int
    coverage_ratio: float


def validate_report(report: AuditReport, contract: AuditContract,
                    ledger: EvidenceLedger) -> AuditSubmissionDecision:
    errors: list[str] = []
    if report.target_id != contract.target_id:
        errors.append("report target does not match audit contract")
    declared = set(contract.declared_scope)
    covered = set(report.covered_scope)
    if not covered.issubset(declared):
        errors.append("report claims coverage outside the declared scope")
    contract_exclusions = set(contract.exclusions)
    if not set(report.exclusions).issuperset(contract_exclusions):
        errors.append("report omitted contract exclusions")
    if len(report.findings) > contract.max_findings:
        errors.append("report exceeds finding budget")

    verified = 0
    for index, finding in enumerate(report.findings, 1):
        check = ledger.check_references(finding.evidence_ids)
        if check.unknown:
            errors.append(
                f"finding {index} references unknown evidence: "
                + ", ".join(check.unknown))
        if check.unverified:
            errors.append(
                f"finding {index} references unverified evidence: "
                + ", ".join(check.unverified))
        if check.ok:
            verified += 1

    coverage_ratio = len(covered) / len(declared) if declared else 0.0
    if report.outcome == TurnOutcome.COMPLETE.value and coverage_ratio < 1.0:
        errors.append("complete audit does not cover the full bounded contract")
    return AuditSubmissionDecision(
        accepted=not errors,
        errors=tuple(errors),
        verified_finding_count=verified,
        coverage_ratio=coverage_ratio,
    )


def report_from_dict(raw: dict) -> AuditReport:
    if not isinstance(raw, dict):
        raise TrajectoryError("audit report submission must be an object")
    findings = []
    for item in raw.get("findings") or []:
        if not isinstance(item, dict):
            raise TrajectoryError("audit finding must be an object")
        findings.append(AuditFinding(
            claim=str(item.get("claim") or ""),
            severity=str(item.get("severity") or ""),
            evidence_ids=tuple(str(value) for value in
                               (item.get("evidence_ids") or [])),
            location=str(item.get("location") or ""),
            uncertainty=str(item.get("uncertainty") or ""),
        ))
    return AuditReport(
        target_id=str(raw.get("target_id") or ""),
        outcome=str(raw.get("outcome") or ""),
        covered_scope=tuple(str(value) for value in
                            (raw.get("covered_scope") or [])),
        exclusions=tuple(str(value) for value in
                         (raw.get("exclusions") or [])),
        findings=tuple(findings),
        summary=str(raw.get("summary") or ""),
    )
