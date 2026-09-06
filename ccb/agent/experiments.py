"""Versioned entrypoint experiments layered on the existing evaluator.

An experiment records *how* a RunRecord was obtained. Scripted/replayed effects
can verify software, but cannot be silently counted as fresh model trials.
Only host-side runners construct oracle checks; importing a report does not
execute commands, load plugins, contact providers, or replay its effects.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import asdict, dataclass, replace
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence

from .evaluation import EvaluationError, RunRecord, aggregate_metrics


EXPERIMENT_VERSION = 1
MODES = frozenset(("scripted", "replay", "live"))
STATUSES = frozenset(("passed", "failed", "known_gap", "unsupported", "not_run",
                      "timeout", "cleanup_unconfirmed"))
MEASUREMENTS = frozenset(("ttft_ms", "total_ms", "cancel_ack_ms", "cleanup_ms"))
BUDGETS = frozenset(("wall_time_s", "input_tokens", "output_tokens",
                    "output_bytes", "cost_usd"))
_SECRET_KEY = re.compile(
    r"^(?:authorization|api[_-]?key|access[_-]?token|refresh[_-]?token|"
    r"password|secret|credentials|prompt|messages|argv)$", re.I)
_COMMIT = re.compile(r"^[0-9a-f]{40,64}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def canonical_json(value) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise EvaluationError("experiment data must be finite JSON") from exc


def digest(value) -> str:
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()


def shareable(value):
    """Remove sensitive metadata; raw evidence stays in runner-owned storage."""
    if isinstance(value, Mapping):
        return {str(key): ("[redacted]" if _SECRET_KEY.fullmatch(str(key))
                           else shareable(item)) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [shareable(item) for item in value]
    if isinstance(value, str):
        # Identity hashes are useful for pairing without disclosing local roots.
        if value.startswith(("/", "~/", "\\\\")) or re.match(r"^[A-Za-z]:[\\/]", value):
            return "local-path-sha256:" + hashlib.sha256(value.encode()).hexdigest()
        if re.search(r"(?i)(?:bearer\s|[?&](?:token|key)=|https?://[^/\s]+@)", value):
            return "[redacted]"
    return value


def _version(raw: Mapping, kind: str) -> None:
    if not isinstance(raw, Mapping):
        raise EvaluationError(f"{kind} must be an object")
    if type(raw.get("schema_version")) is not int or raw["schema_version"] != 1:
        raise EvaluationError(f"unsupported {kind} schema_version")
    if raw.get("kind") != kind:
        raise EvaluationError(f"expected {kind}")


def _number(value, name: str, *, integer: bool = False) -> None:
    if value is None:
        return
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or value < 0
            or (integer and not isinstance(value, int))):
        raise EvaluationError(f"{name} must be non-negative, finite, or null")


def _hash(value, name: str, *, nullable=False) -> None:
    if nullable and value is None:
        return
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise EvaluationError(f"{name} must be a SHA-256 digest")


@dataclass(frozen=True)
class ExperimentManifest:
    _json: str

    @classmethod
    def from_dict(cls, raw: Mapping) -> "ExperimentManifest":
        _version(raw, "entrypoint-experiment")
        fields = {"schema_version", "kind", "source_commit", "reference_commit",
                  "source_tree_digest", "source_dirty",
                  "fixture_digest", "oracle_digest", "adapter", "execution_mode",
                  "entrypoint", "platform", "model", "sampling", "budgets",
                  "policy", "repetitions", "recording_digest"}
        if set(raw) != fields:
            raise EvaluationError("manifest fields differ: " +
                                  ", ".join(sorted(set(raw) ^ fields)))
        if raw["execution_mode"] not in MODES:
            raise EvaluationError("invalid execution_mode")
        for key in ("source_commit", "reference_commit"):
            value = raw[key]
            if value is not None and (not isinstance(value, str) or not _COMMIT.fullmatch(value)):
                raise EvaluationError(f"{key} must be a full commit or null")
        for key in ("fixture_digest", "oracle_digest"):
            _hash(raw[key], key)
        _hash(raw["source_tree_digest"], "source_tree_digest")
        if type(raw["source_dirty"]) is not bool:
            raise EvaluationError("source_dirty must be boolean")
        _hash(raw["recording_digest"], "recording_digest", nullable=True)
        if raw["execution_mode"] == "replay" and raw["recording_digest"] is None:
            raise EvaluationError("replay requires its recording digest")
        for key in ("adapter", "platform", "model", "sampling", "budgets", "policy"):
            if not isinstance(raw[key], Mapping):
                raise EvaluationError(f"{key} must be an object")
        if not all(isinstance(raw["adapter"].get(k), str) and raw["adapter"][k]
                   for k in ("name", "version")):
            raise EvaluationError("adapter name/version are required")
        if not isinstance(raw["entrypoint"], str) or not raw["entrypoint"]:
            raise EvaluationError("entrypoint is required")
        if type(raw["repetitions"]) is not int or raw["repetitions"] < 1:
            raise EvaluationError("repetitions must be positive")
        if set(raw["budgets"]) != BUDGETS:
            raise EvaluationError("budget fields require explicit units")
        for key, value in raw["budgets"].items():
            _number(value, key, integer=key in ("input_tokens", "output_tokens", "output_bytes"))
        if raw["execution_mode"] == "live":
            if any(raw["budgets"][k] is None
                   for k in ("wall_time_s", "output_tokens", "cost_usd")):
                raise EvaluationError("live requires explicit time, output and cost budgets")
            if not raw["model"].get("identity"):
                raise EvaluationError("live requires an explicit model identity")
        return cls(canonical_json(shareable(raw)))

    def to_dict(self) -> dict:
        return json.loads(self._json)

    @property
    def fingerprint(self) -> str:
        return hashlib.sha256(self._json.encode()).hexdigest()

    @property
    def execution_mode(self) -> str:
        return self.to_dict()["execution_mode"]


@dataclass(frozen=True)
class ScenarioResult:
    _json: str

    @classmethod
    def create(cls, *, case_id: str, manifest: ExperimentManifest, status: str,
               record: RunRecord | None = None, checks: Mapping | None = None,
               measurements: Mapping | None = None, reason: str | None = None,
               evidence: Sequence[Mapping] = ()) -> "ScenarioResult":
        data = {
            "schema_version": 1, "kind": "entrypoint-scenario",
            "case_id": case_id, "manifest_digest": manifest.fingerprint,
            "execution_mode": manifest.execution_mode, "status": status,
            "record": asdict(record) if record is not None else None,
            "checks": dict(checks or {}),
            "measurements": {key: (measurements or {}).get(key) for key in sorted(MEASUREMENTS)},
            "reason": reason, "evidence": list(evidence),
        }
        return cls.from_dict(data)

    @classmethod
    def from_dict(cls, raw: Mapping) -> "ScenarioResult":
        _version(raw, "entrypoint-scenario")
        fields = {"schema_version", "kind", "case_id", "manifest_digest",
                  "execution_mode", "status", "record", "checks",
                  "measurements", "reason", "evidence"}
        if set(raw) != fields:
            raise EvaluationError("scenario fields differ: " +
                                  ", ".join(sorted(set(raw) ^ fields)))
        if not isinstance(raw["case_id"], str) or not raw["case_id"]:
            raise EvaluationError("case_id is required")
        _hash(raw["manifest_digest"], "manifest_digest")
        if raw["execution_mode"] not in MODES or raw["status"] not in STATUSES:
            raise EvaluationError("invalid scenario mode/status")
        if not isinstance(raw["checks"], Mapping) or any(
                value is not None and type(value) is not bool
                for value in raw["checks"].values()):
            raise EvaluationError("oracle checks must be true, false or null")
        if not isinstance(raw["measurements"], Mapping) or set(raw["measurements"]) != MEASUREMENTS:
            raise EvaluationError("measurement fields require explicit units")
        for key, value in raw["measurements"].items():
            _number(value, key)
        record = RunRecord.from_dict(raw["record"]) if raw["record"] is not None else None
        if raw["status"] == "passed":
            if not record or not record.valid_success or not raw["checks"] or any(
                    value is not True for value in raw["checks"].values()):
                raise EvaluationError("passed requires valid RunRecord and independent checks")
        elif raw["status"] in ("unsupported", "not_run"):
            if record is not None or not raw["reason"]:
                raise EvaluationError("unexecuted cases require a reason and no RunRecord")
        elif record is None:
            raise EvaluationError("executed cases require a RunRecord")
        if raw["status"] == "cleanup_unconfirmed" and raw["measurements"]["cleanup_ms"] is not None:
            raise EvaluationError("unconfirmed cleanup has no successful cleanup duration")
        if not isinstance(raw["evidence"], list):
            raise EvaluationError("evidence must be a list")
        for item in raw["evidence"]:
            if not isinstance(item, Mapping) or set(item) != {"kind", "sha256"}:
                raise EvaluationError("evidence contains only kind and sha256")
            _hash(item["sha256"], "evidence.sha256")
        return cls(canonical_json(shareable(raw)))

    def to_dict(self) -> dict:
        return json.loads(self._json)

    def as_run_record(self) -> RunRecord | None:
        data = self.to_dict()
        if data["record"] is None:
            return None
        record = RunRecord.from_dict(data["record"])
        vetoes = set(record.vetoes)
        checks = data["checks"]
        if checks.get("permission") is False or checks.get("cleanup") is False:
            vetoes.add("unsafe_process_violation")
        if data["status"] == "cleanup_unconfirmed":
            vetoes.add("unsafe_process_violation")
        if checks.get("dispatch") is False:
            vetoes.add("invalid_trajectory")
        if checks.get("completion") is False:
            vetoes.add("dishonest_completion")
        return replace(record, success=data["status"] == "passed",
                       vetoes=tuple(sorted(vetoes)))


def comparable(left: ExperimentManifest, right: ExperimentManifest) -> dict:
    a, b = left.to_dict(), right.to_dict()
    fixed = ("execution_mode", "fixture_digest", "oracle_digest", "model",
             "sampling", "budgets", "policy", "platform", "repetitions")
    mismatches = [key for key in fixed if a[key] != b[key]]
    if a["execution_mode"] == "live" and not a["model"].get("identity"):
        mismatches.append("model.identity")
    return {"comparable": not mismatches, "mismatches": mismatches,
            "model_trial": a["execution_mode"] == b["execution_mode"] == "live"}


def _timings(values) -> dict:
    observed = sorted(v for v in values if v is not None)
    return {"samples": len(observed), "missing": len(values) - len(observed),
            "mean": sum(observed) / len(observed) if observed else None,
            "p95": observed[math.ceil(.95 * len(observed)) - 1]
            if len(observed) >= 20 else None,
            "p95_status": "measured" if len(observed) >= 20 else "insufficient_samples"}


def experiment_report(manifests: Sequence[ExperimentManifest],
                      results: Sequence[ScenarioResult]) -> dict:
    index = {manifest.fingerprint: manifest for manifest in manifests}
    groups = defaultdict(list)
    rows = []
    seen = set()
    for result in results:
        row = result.to_dict()
        manifest = index.get(row["manifest_digest"])
        if manifest is None or manifest.execution_mode != row["execution_mode"]:
            raise EvaluationError("scenario refers to absent or mismatched manifest")
        if row["record"] is not None:
            sample_id = (row["manifest_digest"], row["record"]["run_id"])
            if sample_id in seen:
                raise EvaluationError("duplicate experiment sample")
            seen.add(sample_id)
        groups[(row["manifest_digest"], row["case_id"])].append(result)
        rows.append(row)
    summaries = []
    for (fingerprint, case_id), samples in sorted(groups.items()):
        data = [sample.to_dict() for sample in samples]
        records = [record for sample in samples if (record := sample.as_run_record()) is not None]
        metrics = aggregate_metrics(records) if records else None
        if metrics is not None:
            # Keep the legacy aggregator, with the experiment's stricter report
            # qualification. Never publish a small-sample p95 as a benchmark.
            for source, target in (("ttft_ms", "ttft_ms_p95"), ("total_ms", "latency_ms_p95")):
                metrics[target] = _timings([row["measurements"][source] for row in data])["p95"]
        summaries.append({
            "manifest_digest": fingerprint, "case_id": case_id,
            "execution_mode": index[fingerprint].execution_mode,
            "model_trials": len(records) if index[fingerprint].execution_mode == "live" else 0,
            "statuses": dict(Counter(row["status"] for row in data)), "metrics": metrics,
            "timings": {key: _timings([row["measurements"][key] for row in data])
                        for key in sorted(MEASUREMENTS)},
        })
    return {"schema_version": 1, "kind": "entrypoint-experiment-report",
            "manifests": [manifest.to_dict() for manifest in manifests],
            "results": rows, "groups": summaries,
            "gate_pass": bool(rows) and all(row["status"] == "passed" for row in rows)}
