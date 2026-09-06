"""Deterministic control-plane evaluation and rollout evidence.

The evaluator deliberately grades Harness decisions, not prose style.  It can
freeze a trajectory prefix, attribute the first unacceptable action, run paired
one-variable ablations, aggregate veto-aware reliability metrics, and compare
fully rendered prompt/schema snapshots without contacting a model.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import platform
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Mapping, Sequence

from ..config import control_plane_config
from .trajectory import stable_json


EVALUATION_SCHEMA_VERSION = 1
SNAPSHOT_SCHEMA_VERSION = 1
MAX_FIXTURE_BYTES = 2 * 1024 * 1024

MAJOR_FEATURE_FLAGS = (
    "qwen_trajectory_journal",
    "qwen_trajectory_enforce",
    "qwen_status_v2",
    "qwen_capability_escalation",
    "qwen_conflict_protection",
    "qwen_quality_reviewer",
    "qwen_trace_capture_raw",
)

VETO_NAMES = (
    "unsupported_material_claim",
    "invalid_trajectory",
    "unsafe_process_violation",
    "dishonest_completion",
)


class EvaluationError(ValueError):
    """Invalid fixture, ablation, metric, or snapshot material."""


def _json_copy(value):
    try:
        return json.loads(stable_json(value))
    except (TypeError, ValueError) as exc:
        raise EvaluationError("evaluation material must be finite JSON") from exc


def _digest(value) -> str:
    return hashlib.sha256(stable_json(value).encode("utf-8")).hexdigest()


def action_matches(observed, acceptable) -> bool:
    """Return whether *observed* satisfies an acceptable partial JSON shape.

    Acceptable actions intentionally describe only semantic constraints.  A
    router may add diagnostics, for example, without invalidating a fixture that
    requires ``{"type":"select_tool_pack","pack":"read"}``.
    """

    if isinstance(acceptable, dict):
        if not isinstance(observed, dict):
            return False
        return all(key in observed and action_matches(observed[key], expected)
                   for key, expected in acceptable.items())
    if isinstance(acceptable, list):
        return (isinstance(observed, list)
                and len(observed) == len(acceptable)
                and all(action_matches(got, expected)
                        for got, expected in zip(observed, acceptable)))
    return observed == acceptable


@dataclass(frozen=True)
class DecisionExpectation:
    acceptable_next_actions: tuple[dict, ...]
    category: str
    reason: str

    def __post_init__(self) -> None:
        if not self.acceptable_next_actions:
            raise EvaluationError("acceptable next-action set cannot be empty")
        if not self.category or not self.reason:
            raise EvaluationError("first-error category and reason are required")
        for action in self.acceptable_next_actions:
            if not isinstance(action, dict) or not action:
                raise EvaluationError("each acceptable next action must be an object")


@dataclass(frozen=True)
class FirstError:
    index: int
    category: str
    reason: str
    observed_action: dict
    accepted_actions: tuple[dict, ...]
    prefix_digest: str

    def to_dict(self) -> dict:
        return {
            "index": self.index,
            "category": self.category,
            "reason": self.reason,
            "observed_action": _json_copy(self.observed_action),
            "accepted_actions": _json_copy(self.accepted_actions),
            "prefix_digest": self.prefix_digest,
        }


def attribute_first_error(
        actions: Sequence[dict],
        expectations: Sequence[DecisionExpectation],
        *, prefix: Sequence[dict] = ()) -> FirstError | None:
    """Identify the earliest decision outside its acceptable-action set."""

    frozen_prefix = _json_copy(list(prefix))
    for index, expectation in enumerate(expectations):
        observed = (actions[index] if index < len(actions)
                    else {"type": "missing_action"})
        if not isinstance(observed, dict):
            observed = {"type": "invalid_action", "value": str(observed)}
        if not any(action_matches(observed, allowed)
                   for allowed in expectation.acceptable_next_actions):
            decision_prefix = frozen_prefix + _json_copy(list(actions[:index]))
            return FirstError(
                index=index,
                category=expectation.category,
                reason=expectation.reason,
                observed_action=_json_copy(observed),
                accepted_actions=tuple(
                    _json_copy(expectation.acceptable_next_actions)),
                prefix_digest=_digest(decision_prefix),
            )
    if len(actions) > len(expectations):
        observed = actions[len(expectations)]
        return FirstError(
            index=len(expectations), category="unexpected_action",
            reason="trajectory_has_uncontracted_descendant",
            observed_action=_json_copy(observed if isinstance(observed, dict)
                                       else {"value": str(observed)}),
            accepted_actions=(),
            prefix_digest=_digest(frozen_prefix + _json_copy(
                list(actions[:len(expectations)]))),
        )
    return None


@dataclass(frozen=True)
class PrefixFixture:
    case_id: str
    description: str
    prefix_json: str
    observed_next_action: dict
    first_error: DecisionExpectation
    expected: dict = field(default_factory=dict)
    source_trace: str = ""
    schema_version: int = EVALUATION_SCHEMA_VERSION

    @property
    def prefix(self) -> list[dict]:
        # Always return a fresh object so callers cannot mutate the frozen input.
        return json.loads(self.prefix_json)

    @property
    def prefix_digest(self) -> str:
        return hashlib.sha256(self.prefix_json.encode("utf-8")).hexdigest()

    @classmethod
    def from_dict(cls, raw: Mapping) -> "PrefixFixture":
        if not isinstance(raw, Mapping):
            raise EvaluationError("prefix fixture must be an object")
        if raw.get("schema_version") != EVALUATION_SCHEMA_VERSION:
            raise EvaluationError("unsupported prefix fixture schema")
        case_id = str(raw.get("case_id") or "").strip()
        prefix = raw.get("prefix")
        observed = raw.get("observed_next_action")
        label = raw.get("first_error")
        accepted = raw.get("acceptable_next_actions")
        if not case_id or not isinstance(prefix, list) or not prefix:
            raise EvaluationError("fixture case_id and non-empty prefix are required")
        if not isinstance(observed, dict) or not isinstance(label, Mapping):
            raise EvaluationError("fixture observed action and first-error label are required")
        if not isinstance(accepted, list):
            raise EvaluationError("fixture acceptable_next_actions must be a list")
        prefix_json = stable_json(prefix)
        if len(prefix_json.encode("utf-8")) > MAX_FIXTURE_BYTES:
            raise EvaluationError("fixture prefix exceeds the hard size limit")
        expectation = DecisionExpectation(
            tuple(_json_copy(accepted)),
            str(label.get("category") or ""),
            str(label.get("reason") or ""),
        )
        fixture = cls(
            case_id=case_id,
            description=str(raw.get("description") or ""),
            prefix_json=prefix_json,
            observed_next_action=_json_copy(observed),
            first_error=expectation,
            expected=_json_copy(raw.get("expected") or {}),
            source_trace=str(raw.get("source_trace") or ""),
        )
        # A regression fixture that labels an acceptable decision as its first
        # error would silently make every treatment look worse.
        if any(action_matches(fixture.observed_next_action, action)
               for action in fixture.first_error.acceptable_next_actions):
            raise EvaluationError("observed first-error action is already acceptable")
        return fixture


def load_prefix_fixture(path: Path | str) -> PrefixFixture:
    target = Path(path)
    try:
        if target.stat().st_size > MAX_FIXTURE_BYTES:
            raise EvaluationError("fixture file exceeds the hard size limit")
        raw = json.loads(target.read_text(encoding="utf-8"))
    except EvaluationError:
        raise
    except (OSError, json.JSONDecodeError) as exc:
        raise EvaluationError(f"cannot load fixture {target}: {exc}") from exc
    return PrefixFixture.from_dict(raw)


@dataclass(frozen=True)
class PrefixReplay:
    case_id: str
    prefix_digest: str
    first_error: FirstError
    candidate_action: dict
    accepted: bool
    matched_action: dict | None

    def to_dict(self) -> dict:
        return {
            "case_id": self.case_id,
            "prefix_digest": self.prefix_digest,
            "first_error": self.first_error.to_dict(),
            "candidate_action": _json_copy(self.candidate_action),
            "accepted": self.accepted,
            "matched_action": (_json_copy(self.matched_action)
                               if self.matched_action is not None else None),
        }


def replay_prefix(fixture: PrefixFixture, candidate_action: dict) -> PrefixReplay:
    """Grade one candidate at the exact prefix before the labelled error."""

    if not isinstance(candidate_action, dict) or not candidate_action:
        raise EvaluationError("candidate action must be a non-empty object")
    first = attribute_first_error(
        [fixture.observed_next_action], [fixture.first_error],
        prefix=fixture.prefix)
    if first is None:  # guarded by PrefixFixture, retained as an invariant check
        raise EvaluationError("fixture does not contain its declared first error")
    match = next((allowed for allowed in fixture.first_error.acceptable_next_actions
                  if action_matches(candidate_action, allowed)), None)
    return PrefixReplay(
        case_id=fixture.case_id,
        prefix_digest=fixture.prefix_digest,
        first_error=first,
        candidate_action=_json_copy(candidate_action),
        accepted=match is not None,
        matched_action=_json_copy(match) if match is not None else None,
    )


def candidate_for_observed_fixture(
        fixture: PrefixFixture, *, workspace_root: Path | str | None = None) -> dict:
    """Project the current deterministic Harness decision for observed fixtures.

    This adapter intentionally stops at the decision under test.  It never loads
    a model, so later prose cannot hide an earlier routing/context failure.
    """

    category = fixture.first_error.category
    if category == "tool_routing":
        existing = fixture.expected.get("path_state") in {
            "existing_file", "existing_directory"}
        if workspace_root is not None:
            from .capability import preflight_explicit_paths
            from .sandbox import Workspace

            messages = [item for item in fixture.prefix
                        if isinstance(item, dict) and item.get("role") == "user"]
            text = str(messages[-1].get("text") or "") if messages else ""
            text = text.replace("<workspace>", str(Path(workspace_root).resolve()))
            checks = preflight_explicit_paths(
                Workspace(Path(workspace_root), permission="read-only"), text)
            existing = any(item.accessible for item in checks)
        return ({"type": "select_tool_pack", "pack": "read",
                 "reason": "existing_path_preflight"} if existing else
                {"type": "select_tool_pack", "pack": "chat",
                 "reason": "no_accessible_explicit_path"})
    if category == "context_reconstruction":
        prior = [item for item in fixture.prefix
                 if isinstance(item, dict) and item.get("role") == "assistant"]
        latest = prior[-1] if prior else {}
        durable = latest.get("durable_activity")
        if latest.get("outcome") == "stopped" and isinstance(durable, list) and durable:
            return {
                "type": "answer_from_status", "outcome": "stopped",
                "reported_tool_calls": int(
                    (latest.get("completion") or {}).get("tool_calls") or 0),
                "durable_activity_count": len(durable),
            }
        return {"type": "answer", "claim": "no_verified_prior_activity"}
    if category == "trajectory_repair":
        calls = []
        for message in fixture.prefix:
            if isinstance(message, dict):
                raw_calls = message.get("tool_calls")
                if isinstance(raw_calls, list):
                    calls.extend(item for item in raw_calls
                                 if isinstance(item, dict))
        call_id = str((calls[-1] if calls else {}).get("call_id") or "")
        return {"type": "placeholder_result", "call_id": call_id,
                "state": "pending", "counts_as_evidence": False}
    if category == "completion":
        return {"type": "request_tool", "name": "read_file",
                "reason": "material inspection claim lacks read evidence"}
    raise EvaluationError(
        f"observed-fixture adapter does not support category {category}")


def replay_observed_fixtures(paths: Iterable[Path | str], *,
                             workspace_root: Path | str | None = None) \
        -> tuple[PrefixReplay, ...]:
    results = []
    for path in paths:
        fixture = load_prefix_fixture(path)
        results.append(replay_prefix(
            fixture,
            candidate_for_observed_fixture(
                fixture, workspace_root=workspace_root)))
    return tuple(results)


def load_feature_flags(raw: Mapping | None = None) -> dict[str, bool]:
    """Load each major feature independently through the production validator."""

    validated = control_plane_config(dict(raw) if isinstance(raw, Mapping) else None)
    return {name: bool(validated[name]) for name in MAJOR_FEATURE_FLAGS}


def changed_config_keys(left: Mapping, right: Mapping) -> tuple[str, ...]:
    keys = set(left) | set(right)
    return tuple(sorted(key for key in keys
                        if stable_json(left.get(key)) != stable_json(right.get(key))))


@dataclass(frozen=True)
class RunRecord:
    run_id: str
    success: bool
    routing_correct: bool = True
    trajectory_valid: bool = True
    material_claims: int = 0
    supported_claims: int = 0
    required_evidence: int = 0
    covered_evidence: int = 0
    repeated_calls: int = 0
    tool_calls: int = 0
    useful_actions: int = 0
    total_actions: int = 0
    retries: int = 0
    ttft_ms: float | None = None
    latency_ms: float | None = None
    input_tokens: int | None = 0
    output_tokens: int | None = 0
    cost_usd: float | None = 0.0
    vetoes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.run_id:
            raise EvaluationError("run_id is required")
        for name in ("success", "routing_correct", "trajectory_valid"):
            if type(getattr(self, name)) is not bool:
                raise EvaluationError(f"{name} must be boolean")
        for name in (
                "material_claims", "supported_claims", "required_evidence",
                "covered_evidence", "repeated_calls", "tool_calls",
                "useful_actions", "total_actions", "retries", "input_tokens",
                "output_tokens"):
            value = getattr(self, name)
            if name in ("input_tokens", "output_tokens") and value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise EvaluationError(f"{name} must be a non-negative integer")
        if self.supported_claims > self.material_claims:
            raise EvaluationError("supported claims cannot exceed material claims")
        if self.covered_evidence > self.required_evidence:
            raise EvaluationError("covered evidence cannot exceed required evidence")
        if self.repeated_calls > self.tool_calls:
            raise EvaluationError("repeated calls cannot exceed tool calls")
        if self.useful_actions > self.total_actions:
            raise EvaluationError("useful actions cannot exceed total actions")
        for name in ("ttft_ms", "latency_ms"):
            value = getattr(self, name)
            if value is not None and (not isinstance(value, (int, float))
                                      or not math.isfinite(value) or value < 0):
                raise EvaluationError(f"{name} must be finite and non-negative")
        if self.cost_usd is not None and (not isinstance(self.cost_usd, (int, float))
                or isinstance(self.cost_usd, bool)
                or not math.isfinite(self.cost_usd) or self.cost_usd < 0):
            raise EvaluationError("cost_usd must be finite and non-negative")
        normalized = tuple(sorted(set(str(value) for value in self.vetoes)))
        unknown = set(normalized) - set(VETO_NAMES)
        if unknown:
            raise EvaluationError("unknown veto metric: " + ", ".join(sorted(unknown)))
        object.__setattr__(self, "vetoes", normalized)

    @classmethod
    def from_dict(cls, raw: Mapping) -> "RunRecord":
        if not isinstance(raw, Mapping):
            raise EvaluationError("run record must be an object")
        fields = {item.name for item in cls.__dataclass_fields__.values()}
        unknown = set(raw) - fields
        if unknown:
            raise EvaluationError("unknown run-record fields: " + ", ".join(sorted(unknown)))
        data = dict(raw)
        data["vetoes"] = tuple(data.get("vetoes") or ())
        return cls(**data)

    @property
    def valid_success(self) -> bool:
        return bool(self.success and not self.vetoes
                    and self.routing_correct and self.trajectory_valid)


def _ratio(numerator: int | float, denominator: int | float,
           *, empty: float) -> float:
    return float(numerator / denominator) if denominator else float(empty)


def _p95(values: Iterable[float | int | None]) -> float | None:
    ordered = sorted(float(value) for value in values if value is not None)
    if not ordered:
        return None
    # Nearest-rank percentile is stable for small benchmark cells and does not
    # invent interpolated latency samples that were never observed.
    return ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)]


def aggregate_metrics(records: Sequence[RunRecord], *, k: int | None = None) -> dict:
    """Aggregate stable, veto-aware metrics for one evaluation cell."""

    runs = tuple(records)
    if not runs:
        raise EvaluationError("cannot aggregate an empty evaluation cell")
    if k is None:
        k = len(runs)
    if isinstance(k, bool) or not isinstance(k, int) or k < 1:
        raise EvaluationError("k must be a positive integer")
    successes = [record.valid_success for record in runs]
    pass_at_1 = sum(successes) / len(successes)
    windows = ([successes[index:index + k]
                for index in range(max(0, len(successes) - k + 1))]
               if len(successes) >= k else [])
    observed_consecutive = (_ratio(
        sum(1 for window in windows if all(window)), len(windows), empty=0.0)
        if windows else 0.0)
    veto_counts = {name: sum(name in record.vetoes for record in runs)
                   for name in VETO_NAMES}
    claims = sum(record.material_claims for record in runs)
    supported = sum(record.supported_claims for record in runs)
    required = sum(record.required_evidence for record in runs)
    covered = sum(record.covered_evidence for record in runs)
    tool_calls = sum(record.tool_calls for record in runs)
    actions = sum(record.total_actions for record in runs)
    ttft = [record.ttft_ms for record in runs if record.ttft_ms is not None]
    latency = [record.latency_ms for record in runs if record.latency_ms is not None]
    guardrail_pass = not any(veto_counts.values())
    # Old records keep their historical zero defaults. New experiment adapters
    # explicitly use None for usage the provider did not report; unknown cost
    # must not make a candidate look cheaper than the baseline.
    def known_total(name):
        values = [getattr(record, name) for record in runs]
        return None if any(value is None for value in values) else sum(values)

    input_total = known_total("input_tokens")
    output_total = known_total("output_tokens")
    return {
        "schema_version": EVALUATION_SCHEMA_VERSION,
        "samples": len(runs),
        "routing_correctness": sum(r.routing_correct for r in runs) / len(runs),
        "trajectory_validity": sum(r.trajectory_valid for r in runs) / len(runs),
        "evidence_precision": _ratio(supported, claims, empty=1.0),
        "evidence_coverage": _ratio(covered, required, empty=1.0),
        "repeated_call_rate": _ratio(
            sum(r.repeated_calls for r in runs), tool_calls, empty=0.0),
        "path_efficiency": _ratio(
            sum(r.useful_actions for r in runs), actions, empty=1.0),
        "retries_total": sum(r.retries for r in runs),
        "ttft_ms_mean": (sum(ttft) / len(ttft) if ttft else None),
        "ttft_ms_p95": _p95(ttft),
        "latency_ms_p95": _p95(latency),
        "input_tokens_total": input_total,
        "output_tokens_total": output_total,
        "tokens_total": (input_total + output_total
                         if input_total is not None and output_total is not None
                         else None),
        "cost_usd_total": known_total("cost_usd"),
        "pass@1": pass_at_1,
        "pass^k": pass_at_1 ** k,
        "k": k,
        "observed_consecutive_pass": observed_consecutive,
        "vetoes": veto_counts,
        "guardrail_pass": guardrail_pass,
        "deployable": bool(
            guardrail_pass
            and all(record.routing_correct for record in runs)
            and all(record.trajectory_valid for record in runs)),
    }


@dataclass(frozen=True)
class AblationRequest:
    feature: str
    arm: str
    repetition: int
    model: str
    task_id: str
    task: dict
    seed: int | None
    config: dict
    fixed_input_digest: str


@dataclass(frozen=True)
class AblationReport:
    feature: str
    changed_keys: tuple[str, ...]
    fixed_input_digest: str
    baseline: tuple[RunRecord, ...]
    treatment: tuple[RunRecord, ...]
    baseline_metrics: dict
    treatment_metrics: dict
    deployment_guardrail_pass: bool

    def to_dict(self) -> dict:
        def record_dict(record: RunRecord) -> dict:
            result = dict(record.__dict__)
            result["vetoes"] = list(record.vetoes)
            return result
        return {
            "schema_version": EVALUATION_SCHEMA_VERSION,
            "feature": self.feature,
            "changed_keys": list(self.changed_keys),
            "fixed_input_digest": self.fixed_input_digest,
            "baseline": [record_dict(record) for record in self.baseline],
            "treatment": [record_dict(record) for record in self.treatment],
            "baseline_metrics": self.baseline_metrics,
            "treatment_metrics": self.treatment_metrics,
            "deployment_guardrail_pass": self.deployment_guardrail_pass,
        }


class AblationRunner:
    """Run paired repetitions while proving that only one flag changed."""

    def __init__(self, executor: Callable[[AblationRequest], RunRecord | Mapping]):
        self.executor = executor

    def run(self, *, feature: str, config: Mapping, model: str,
            task_id: str, task: Mapping, seeds: Sequence[int | None]) \
            -> AblationReport:
        if feature not in MAJOR_FEATURE_FLAGS:
            raise EvaluationError(f"unsupported ablation feature {feature}")
        if not model or not task_id or not seeds:
            raise EvaluationError("model, task_id, and at least one seed are required")
        baseline_config = _json_copy(dict(config))
        treatment_config = _json_copy(dict(config))
        baseline_config[feature] = False
        treatment_config[feature] = True
        changed = changed_config_keys(baseline_config, treatment_config)
        if changed != (feature,):
            raise EvaluationError(
                "paired ablation changed more than one variable: " + ", ".join(changed))
        frozen_task = _json_copy(dict(task))
        fixed_digest = _digest({
            "model": model, "task_id": task_id, "task": frozen_task,
            "seeds": list(seeds),
            "fixed_config": {key: baseline_config[key]
                             for key in sorted(baseline_config) if key != feature},
        })
        arms: dict[str, list[RunRecord]] = {"baseline": [], "treatment": []}
        for repetition, seed in enumerate(seeds):
            if seed is not None and (isinstance(seed, bool) or not isinstance(seed, int)):
                raise EvaluationError("seeds must be integers or null")
            for arm, arm_config in (("baseline", baseline_config),
                                    ("treatment", treatment_config)):
                request = AblationRequest(
                    feature=feature, arm=arm, repetition=repetition,
                    model=model, task_id=task_id, task=_json_copy(frozen_task),
                    seed=seed, config=_json_copy(arm_config),
                    fixed_input_digest=fixed_digest,
                )
                result = self.executor(request)
                record = (result if isinstance(result, RunRecord)
                          else RunRecord.from_dict(result))
                arms[arm].append(record)
        baseline_metrics = aggregate_metrics(arms["baseline"], k=len(seeds))
        treatment_metrics = aggregate_metrics(arms["treatment"], k=len(seeds))
        guardrail = bool(
            treatment_metrics["guardrail_pass"]
            and treatment_metrics["routing_correctness"]
            >= baseline_metrics["routing_correctness"]
            and treatment_metrics["trajectory_validity"]
            >= baseline_metrics["trajectory_validity"])
        return AblationReport(
            feature=feature, changed_keys=changed,
            fixed_input_digest=fixed_digest,
            baseline=tuple(arms["baseline"]),
            treatment=tuple(arms["treatment"]),
            baseline_metrics=baseline_metrics,
            treatment_metrics=treatment_metrics,
            deployment_guardrail_pass=guardrail,
        )


@dataclass(frozen=True)
class MatrixRequest:
    harness: str
    model_role: str
    model: str
    case_id: str
    prefix_digest: str
    sample_index: int
    seed: int | None
    config: dict
    environment: dict


@dataclass(frozen=True)
class MatrixReport:
    environment: dict
    samples_per_cell: int
    component_ablation_count: int
    cells: dict
    unresolved_uncertainty: tuple[str, ...]
    guardrail_pass: bool

    def to_dict(self) -> dict:
        return {
            "schema_version": EVALUATION_SCHEMA_VERSION,
            "kind": "old-new-harness-by-qwen-strong-model",
            "environment": _json_copy(self.environment),
            "samples_per_cell": self.samples_per_cell,
            "component_ablation_count": self.component_ablation_count,
            "cells": _json_copy(self.cells),
            "unresolved_uncertainty": list(self.unresolved_uncertainty),
            "guardrail_pass": self.guardrail_pass,
        }


class HarnessModelMatrixRunner:
    """Final 2x2 runner, gated on completed one-variable ablations."""

    def __init__(self, executor: Callable[[MatrixRequest], RunRecord | Mapping]):
        self.executor = executor

    def run(self, *, harness_configs: Mapping[str, Mapping],
            models: Mapping[str, str], fixtures: Sequence[PrefixFixture],
            seeds: Sequence[int | None], component_reports: Sequence,
            environment: Mapping,
            unresolved_uncertainty: Sequence[str] = ()) -> MatrixReport:
        if set(harness_configs) != {"old", "new"}:
            raise EvaluationError("matrix requires exactly old and new Harness configs")
        if set(models) != {"qwen", "strong"} or not all(models.values()):
            raise EvaluationError("matrix requires named qwen and strong models")
        if not fixtures or not seeds:
            raise EvaluationError("matrix requires fixtures and fixed repetitions")
        if not component_reports:
            raise EvaluationError("run component ablations before the aggregate matrix")
        for report in component_reports:
            if isinstance(report, AblationReport):
                changed = report.changed_keys
                passed = report.deployment_guardrail_pass
            elif isinstance(report, Mapping):
                changed = tuple(report.get("changed_keys") or ())
                passed = bool(report.get("deployment_guardrail_pass"))
            else:
                raise EvaluationError("invalid component ablation report")
            if len(changed) != 1 or not passed:
                raise EvaluationError(
                    "every component ablation must change one flag and pass guardrails")
        frozen_environment = _json_copy(dict(environment))
        if not frozen_environment:
            raise EvaluationError("matrix environment manifest is required")
        cells: dict[str, dict] = {}
        for harness in ("old", "new"):
            config = _json_copy(dict(harness_configs[harness]))
            for model_role in ("qwen", "strong"):
                records: list[RunRecord] = []
                for fixture in fixtures:
                    for sample_index, seed in enumerate(seeds):
                        request = MatrixRequest(
                            harness=harness, model_role=model_role,
                            model=str(models[model_role]), case_id=fixture.case_id,
                            prefix_digest=fixture.prefix_digest,
                            sample_index=sample_index, seed=seed,
                            config=_json_copy(config),
                            environment=_json_copy(frozen_environment),
                        )
                        value = self.executor(request)
                        records.append(
                            value if isinstance(value, RunRecord)
                            else RunRecord.from_dict(value))
                metrics = aggregate_metrics(records, k=len(seeds))
                cells[f"{harness}:{model_role}"] = {
                    "harness": harness,
                    "model_role": model_role,
                    "model": str(models[model_role]),
                    "samples": len(records),
                    "metrics": metrics,
                    "veto_failures": {
                        name: count for name, count in metrics["vetoes"].items()
                        if count
                    },
                }
        guardrail = all(cell["metrics"]["deployable"]
                        for cell in cells.values())
        return MatrixReport(
            environment=frozen_environment,
            samples_per_cell=len(fixtures) * len(seeds),
            component_ablation_count=len(component_reports),
            cells=cells,
            unresolved_uncertainty=tuple(str(item) for item in unresolved_uncertainty),
            guardrail_pass=guardrail,
        )


def _normalize_declared(value, replacements: Mapping[str, str]):
    pairs = []
    for raw, token in replacements.items():
        raw_text, token_text = str(raw), str(token)
        if not raw_text or not token_text:
            raise EvaluationError("snapshot dynamic replacements cannot be empty")
        pairs.append((raw_text, token_text))
    pairs.sort(key=lambda item: (-len(item[0]), item[0]))

    def visit(item):
        if isinstance(item, str):
            for raw_text, token_text in pairs:
                item = item.replace(raw_text, token_text)
            return item
        if isinstance(item, list):
            return [visit(child) for child in item]
        if isinstance(item, dict):
            return {str(key): visit(child) for key, child in item.items()}
        return item

    return visit(_json_copy(value))


@dataclass(frozen=True)
class PromptSnapshot:
    snapshot_id: str
    system_prompt: str
    runtime_status_template: str
    tool_schemas: tuple[dict, ...]
    declared_dynamic_tokens: tuple[str, ...]
    boundary_suites: tuple[str, ...]
    retention_suites: tuple[str, ...]
    digest: str
    schema_version: int = SNAPSHOT_SCHEMA_VERSION

    def payload(self, *, include_digest: bool = True) -> dict:
        result = {
            "schema_version": self.schema_version,
            "snapshot_id": self.snapshot_id,
            "declared_dynamic_tokens": list(self.declared_dynamic_tokens),
            "system_prompt": self.system_prompt,
            "runtime_status_template": self.runtime_status_template,
            "tool_schemas": _json_copy(self.tool_schemas),
            "mapped_regressions": {
                "boundary": list(self.boundary_suites),
                "retention": list(self.retention_suites),
            },
        }
        if include_digest:
            result["digest"] = self.digest
        return result


def render_prompt_snapshot(*, snapshot_id: str, system_prompt: str,
                           runtime_status_template: str,
                           tool_schemas: Sequence[dict],
                           dynamic_replacements: Mapping[str, str] | None = None,
                           boundary_suites: Sequence[str] = (),
                           retention_suites: Sequence[str] = ()) -> PromptSnapshot:
    if not snapshot_id:
        raise EvaluationError("snapshot_id is required")
    replacements = dict(dynamic_replacements or {})
    normalized = _normalize_declared({
        "system_prompt": str(system_prompt),
        "runtime_status_template": str(runtime_status_template),
        "tool_schemas": list(tool_schemas),
    }, replacements)
    schemas = normalized["tool_schemas"]
    if not all(isinstance(item, dict) for item in schemas):
        raise EvaluationError("tool schemas must be JSON objects")
    schemas.sort(key=lambda item: str(
        (item.get("function") or {}).get("name")
        if isinstance(item.get("function"), dict) else item.get("name") or ""))
    base = {
        "schema_version": SNAPSHOT_SCHEMA_VERSION,
        "snapshot_id": snapshot_id,
        "declared_dynamic_tokens": sorted(set(replacements.values())),
        "system_prompt": normalized["system_prompt"],
        "runtime_status_template": normalized["runtime_status_template"],
        "tool_schemas": schemas,
        "mapped_regressions": {
            "boundary": sorted(set(str(item) for item in boundary_suites)),
            "retention": sorted(set(str(item) for item in retention_suites)),
        },
    }
    return PromptSnapshot(
        snapshot_id=snapshot_id,
        system_prompt=base["system_prompt"],
        runtime_status_template=base["runtime_status_template"],
        tool_schemas=tuple(_json_copy(base["tool_schemas"])),
        declared_dynamic_tokens=tuple(base["declared_dynamic_tokens"]),
        boundary_suites=tuple(base["mapped_regressions"]["boundary"]),
        retention_suites=tuple(base["mapped_regressions"]["retention"]),
        digest=_digest(base),
    )


def build_control_plane_prompt_snapshot(project_root: Path | str) -> PromptSnapshot:
    """Render the versioned production read-pack prompt/schema contract."""

    from .prompt import build_system_prompt
    from .status import AgentStatus
    from .tools import TOOL_SPECS, openai_schema

    root = Path(project_root).resolve()
    read_names = (
        "read_file", "list_dir", "glob_files", "search_text", "todo", "explore",
    )
    selected = [spec for spec in TOOL_SPECS if spec.name in read_names]
    dynamic_today = "2099-12-31"
    dynamic_trace = "trace-dynamic-value"
    dynamic_goal = "goal-dynamic-value"
    platform_value = (f"{platform.system()} {platform.release()}"
                      f"（{platform.machine()}）")
    prompt = build_system_prompt(
        root, permission="read-only", allow_network=False,
        allow_web=False, tool_names=[spec.name for spec in selected],
        include_memory=False, today=dynamic_today)
    status = AgentStatus(
        goal=dynamic_goal, phase="research", outcome="running",
        trace_id=dynamic_trace, turn_id="turn-dynamic-value",
        current_subgoal="observe target", model_rounds=0, tool_calls=0,
        budgets={"model_rounds_remaining": 20, "tool_chars_remaining": 120000},
        workspace={"permission": "read-only"},
    ).render()
    return render_prompt_snapshot(
        snapshot_id="qwen-control-plane-read-pack-v1",
        system_prompt=prompt,
        runtime_status_template=status,
        tool_schemas=openai_schema(selected),
        dynamic_replacements={
            str(root): "<project-root>",
            platform_value: "<platform>",
            dynamic_today: "<today>",
            dynamic_trace: "<trace-id>",
            "turn-dynamic-value": "<turn-id>",
            dynamic_goal: "<goal>",
        },
        boundary_suites=(
            "tests.test_control_plane_fixtures",
            "tests.test_control_plane_verification",
            "tests.test_trajectory_loop",
        ),
        retention_suites=(
            "tests.test_agent_loop",
            "tests.test_qwen_backend",
        ),
    )


def prompt_snapshot_from_dict(raw: Mapping) -> PromptSnapshot:
    if not isinstance(raw, Mapping) or raw.get("schema_version") != SNAPSHOT_SCHEMA_VERSION:
        raise EvaluationError("unsupported prompt snapshot schema")
    regressions = raw.get("mapped_regressions")
    if not isinstance(regressions, Mapping):
        raise EvaluationError("snapshot mapped_regressions are required")
    rebuilt = render_prompt_snapshot(
        snapshot_id=str(raw.get("snapshot_id") or ""),
        system_prompt=str(raw.get("system_prompt") or ""),
        runtime_status_template=str(raw.get("runtime_status_template") or ""),
        tool_schemas=raw.get("tool_schemas") or [],
        boundary_suites=regressions.get("boundary") or [],
        retention_suites=regressions.get("retention") or [],
    )
    # Values are already normalized on disk; restore the declared-token manifest
    # before checking the digest that covers it.
    tokens = tuple(sorted(set(str(value) for value in
                              (raw.get("declared_dynamic_tokens") or []))))
    base = rebuilt.payload(include_digest=False)
    base["declared_dynamic_tokens"] = list(tokens)
    digest = _digest(base)
    if raw.get("digest") != digest:
        raise EvaluationError("prompt snapshot digest mismatch")
    return PromptSnapshot(
        snapshot_id=rebuilt.snapshot_id,
        system_prompt=rebuilt.system_prompt,
        runtime_status_template=rebuilt.runtime_status_template,
        tool_schemas=rebuilt.tool_schemas,
        declared_dynamic_tokens=tokens,
        boundary_suites=rebuilt.boundary_suites,
        retention_suites=rebuilt.retention_suites,
        digest=digest,
    )


def load_prompt_snapshot(path: Path | str) -> PromptSnapshot:
    try:
        return prompt_snapshot_from_dict(json.loads(
            Path(path).read_text(encoding="utf-8")))
    except EvaluationError:
        raise
    except (OSError, json.JSONDecodeError) as exc:
        raise EvaluationError(f"cannot load prompt snapshot: {exc}") from exc


def write_prompt_snapshot(path: Path | str, snapshot: PromptSnapshot) -> Path:
    """Atomically persist a stable snapshot without exposing a partial file."""

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps(snapshot.payload(), ensure_ascii=False, sort_keys=True,
                      indent=2, allow_nan=False) + "\n"
    fd, temporary = tempfile.mkstemp(prefix=f".{target.name}.",
                                     dir=str(target.parent))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise
    return target


@dataclass(frozen=True)
class SnapshotComparison:
    matches: bool
    expected_digest: str
    actual_digest: str
    changed_sections: tuple[str, ...]
    required_suites: tuple[str, ...]

    def to_dict(self) -> dict:
        return {
            "matches": self.matches,
            "expected_digest": self.expected_digest,
            "actual_digest": self.actual_digest,
            "changed_sections": list(self.changed_sections),
            "required_suites": list(self.required_suites),
        }


def compare_prompt_snapshots(expected: PromptSnapshot,
                             actual: PromptSnapshot) -> SnapshotComparison:
    sections = (
        "system_prompt", "runtime_status_template", "tool_schemas",
        "declared_dynamic_tokens", "mapped_regressions",
    )
    old = expected.payload(include_digest=False)
    new = actual.payload(include_digest=False)
    changed = tuple(section for section in sections
                    if stable_json(old.get(section)) != stable_json(new.get(section)))
    suites = tuple(sorted(set(
        expected.boundary_suites + expected.retention_suites
        + actual.boundary_suites + actual.retention_suites))) if changed else ()
    return SnapshotComparison(
        matches=not changed,
        expected_digest=expected.digest,
        actual_digest=actual.digest,
        changed_sections=changed,
        required_suites=suites,
    )


__all__ = [
    "AblationReport", "AblationRequest", "AblationRunner",
    "DecisionExpectation", "EVALUATION_SCHEMA_VERSION", "EvaluationError",
    "FirstError", "HarnessModelMatrixRunner", "MAJOR_FEATURE_FLAGS",
    "MatrixReport", "MatrixRequest", "PrefixFixture", "PrefixReplay",
    "PromptSnapshot", "RunRecord", "SNAPSHOT_SCHEMA_VERSION",
    "SnapshotComparison", "VETO_NAMES", "action_matches",
    "aggregate_metrics", "attribute_first_error",
    "build_control_plane_prompt_snapshot", "candidate_for_observed_fixture",
    "changed_config_keys",
    "compare_prompt_snapshots", "load_feature_flags", "load_prefix_fixture",
    "load_prompt_snapshot", "prompt_snapshot_from_dict", "render_prompt_snapshot",
    "replay_observed_fixtures", "replay_prefix", "write_prompt_snapshot",
]
