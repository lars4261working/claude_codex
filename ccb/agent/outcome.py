"""Semantic turn outcome state machine, separate from transport health."""

from __future__ import annotations

from dataclasses import dataclass

from .trajectory import TrajectoryError, TurnOutcome


@dataclass(frozen=True)
class OutcomeFacts:
    transport_ok: bool
    stopped: bool = False
    blocked_reason: str = ""
    result_verified: bool = False
    process_verified: bool = False
    quality_verified: bool = True
    useful_verified_evidence: int = 0
    declared_scope_complete: bool = False


def decide_outcome(facts: OutcomeFacts) -> str:
    if facts.stopped:
        return TurnOutcome.STOPPED.value
    if facts.blocked_reason:
        return TurnOutcome.BLOCKED.value
    if not facts.transport_ok and facts.useful_verified_evidence <= 0:
        return TurnOutcome.FAILED.value
    if (facts.result_verified and facts.process_verified
            and facts.quality_verified and facts.declared_scope_complete):
        return TurnOutcome.COMPLETE.value
    if facts.useful_verified_evidence > 0 or facts.transport_ok:
        return TurnOutcome.PARTIAL.value
    return TurnOutcome.FAILED.value


class OutcomeMachine:
    """One-way ``running -> terminal`` transition with idempotent settlement."""

    def __init__(self) -> None:
        self._outcome = TurnOutcome.RUNNING.value

    @property
    def outcome(self) -> str:
        return self._outcome

    def settle(self, outcome: TurnOutcome | str) -> str:
        value = outcome.value if isinstance(outcome, TurnOutcome) else str(outcome)
        try:
            value = TurnOutcome(value).value
        except ValueError as exc:
            raise TrajectoryError(f"invalid outcome {outcome!r}") from exc
        if value == TurnOutcome.RUNNING.value:
            raise TrajectoryError("cannot terminally settle as running")
        if self._outcome == TurnOutcome.RUNNING.value:
            self._outcome = value
        elif self._outcome != value:
            raise TrajectoryError(
                f"outcome already settled as {self._outcome}, cannot change to {value}")
        return self._outcome


def legacy_transport_ok(outcome: str, *, execution_healthy: bool) -> bool:
    """Compatibility mapping: ``ok`` says transport health, never completion."""

    TurnOutcome(outcome)
    return bool(execution_healthy)
