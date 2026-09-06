#!/usr/bin/env python3
"""Offline-first evaluator for the Qwen control plane.

Live model calls are intentionally adapter-driven through
``ccb.agent.evaluation.AblationRunner``.  This CLI handles immutable observed
replays, recorded-run metrics, paired recorded ablations, and prompt snapshots;
it never loads or contacts a model by surprise.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from ccb.agent.evaluation import (  # noqa: E402
    AblationRunner,
    EvaluationError,
    HarnessModelMatrixRunner,
    RunRecord,
    aggregate_metrics,
    build_control_plane_prompt_snapshot,
    compare_prompt_snapshots,
    load_prefix_fixture,
    load_prompt_snapshot,
    replay_prefix,
    candidate_for_observed_fixture,
    write_prompt_snapshot,
)


DEFAULT_FIXTURES = REPO_ROOT / "tests" / "fixtures" / "control_plane"
EVALUATION_FIXTURES = REPO_ROOT / "tests" / "fixtures" / "evaluation"
DEFAULT_SNAPSHOT = REPO_ROOT / "tests" / "snapshots" / "qwen_control_plane_read_v1.json"


def _load_json(path: str | Path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise EvaluationError(f"cannot load {path}: {exc}") from exc


def _atomic_json(path: str | Path, value, *, overwrite: bool = True) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps(value, ensure_ascii=False, sort_keys=True,
                      indent=2, allow_nan=False) + "\n"
    fd, temporary = tempfile.mkstemp(prefix=f".{target.name}.",
                                     dir=str(target.parent))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())
        if overwrite:
            os.replace(temporary, target)
        else:
            # Reports are evidence: an existing experiment is never silently
            # replaced by a later run, including a concurrent writer.
            os.link(temporary, target)
            os.unlink(temporary)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def _print_or_write(value, output: str | None) -> None:
    if output:
        _atomic_json(output, value)
    else:
        print(json.dumps(value, ensure_ascii=False, sort_keys=True,
                         indent=2, allow_nan=False))


def _fixture_paths(values: list[str]) -> list[Path]:
    if values:
        return [Path(value) for value in values]
    return sorted(DEFAULT_FIXTURES.glob("*.json")) + sorted(
        EVALUATION_FIXTURES.glob("*.json"))


def command_replay(args) -> int:
    rows = []
    for path in _fixture_paths(args.fixture):
        fixture = load_prefix_fixture(path)
        candidate = candidate_for_observed_fixture(
            fixture, workspace_root=args.workspace)
        rows.append(replay_prefix(fixture, candidate).to_dict())
    report = {
        "schema_version": 1,
        "kind": "observed-prefix-replay",
        "samples": len(rows),
        "passed": sum(bool(row["accepted"]) for row in rows),
        "results": rows,
    }
    _print_or_write(report, args.output)
    return 0 if rows and report["passed"] == len(rows) else 1


def command_metrics(args) -> int:
    raw = _load_json(args.records)
    rows = raw.get("records") if isinstance(raw, dict) else raw
    if not isinstance(rows, list):
        raise EvaluationError("metrics input must be a list or {records:[...]}")
    report = aggregate_metrics(
        [RunRecord.from_dict(row) for row in rows], k=args.k)
    _print_or_write(report, args.output)
    return 0 if report["deployable"] else 2


def command_ablation(args) -> int:
    plan = _load_json(args.plan)
    if not isinstance(plan, dict):
        raise EvaluationError("ablation plan must be an object")
    recorded = plan.get("records")
    if not isinstance(recorded, dict):
        raise EvaluationError("ablation plan requires recorded baseline/treatment runs")

    def execute(request):
        arm = recorded.get(request.arm)
        if not isinstance(arm, list) or request.repetition >= len(arm):
            raise EvaluationError(
                f"missing {request.arm} record {request.repetition}")
        return RunRecord.from_dict(arm[request.repetition])

    report = AblationRunner(execute).run(
        feature=str(plan.get("feature") or ""),
        config=plan.get("config") or {},
        model=str(plan.get("model") or ""),
        task_id=str(plan.get("task_id") or ""),
        task=plan.get("task") or {},
        seeds=plan.get("seeds") or [],
    ).to_dict()
    _print_or_write(report, args.output)
    return 0 if report["deployment_guardrail_pass"] else 2


def command_snapshot(args) -> int:
    current = build_control_plane_prompt_snapshot(args.project)
    expected_path = Path(args.expected)
    if args.write:
        write_prompt_snapshot(expected_path, current)
        _print_or_write({
            "written": str(expected_path), "digest": current.digest,
            "mapped_regressions": current.payload()["mapped_regressions"],
        }, args.output)
        return 0
    expected = load_prompt_snapshot(expected_path)
    comparison = compare_prompt_snapshots(expected, current)
    _print_or_write(comparison.to_dict(), args.output)
    return 0 if comparison.matches else 3


def command_matrix(args) -> int:
    plan = _load_json(args.plan)
    if not isinstance(plan, dict) or not isinstance(plan.get("records"), dict):
        raise EvaluationError("matrix plan requires an object of recorded cells")
    recorded = plan["records"]
    indexes: dict[str, int] = {}

    def execute(request):
        cell = f"{request.harness}:{request.model_role}"
        rows = recorded.get(cell)
        index = indexes.get(cell, 0)
        if not isinstance(rows, list) or index >= len(rows):
            raise EvaluationError(f"missing recorded matrix row {cell}[{index}]")
        indexes[cell] = index + 1
        return RunRecord.from_dict(rows[index])

    fixture_paths = plan.get("fixtures") or [
        str(path) for path in sorted(DEFAULT_FIXTURES.glob("*.json"))]
    report = HarnessModelMatrixRunner(execute).run(
        harness_configs=plan.get("harness_configs") or {},
        models=plan.get("models") or {},
        fixtures=[load_prefix_fixture(path) for path in fixture_paths],
        seeds=plan.get("seeds") or [],
        component_reports=plan.get("component_reports") or [],
        environment=plan.get("environment") or {},
        unresolved_uncertainty=plan.get("unresolved_uncertainty") or [],
    ).to_dict()
    _print_or_write(report, args.output)
    return 0 if report["guardrail_pass"] else 2


def command_entrypoints(args) -> int:
    from tests.harness_entrypoints import CASES, run_entrypoints
    if args.list:
        _print_or_write({"execution_mode": "scripted", "cases": list(CASES)}, None)
        return 0
    if args.output and Path(args.output).exists():
        raise EvaluationError("experiment output already exists; choose a new path")
    report = run_entrypoints(args.case, repetitions=args.repetitions,
                             source_root=args.source_root, job_mode=args.job_mode,
                             registry_mode=args.registry_mode, sandbox_mode=args.sandbox_mode,
                             capabilities_mode=args.capabilities_mode)
    if args.output:
        try:
            _atomic_json(args.output, report, overwrite=False)
        except OSError as exc:
            raise EvaluationError(f"cannot preserve experiment report: {exc}") from exc
    else:
        _print_or_write(report, None)
    return 0 if report["gate_pass"] else 2


def command_experiment_metrics(args) -> int:
    from ccb.agent.experiments import ExperimentManifest, ScenarioResult, experiment_report
    raw = _load_json(args.report)
    if (not isinstance(raw, dict) or raw.get("kind") != "entrypoint-experiment-report"
            or type(raw.get("schema_version")) is not int or raw["schema_version"] != 1
            or not isinstance(raw.get("manifests"), list)
            or not isinstance(raw.get("results"), list)):
        raise EvaluationError("expected an entrypoint-experiment-report v1")
    # Recompute from the evidence envelope. Never trust precomputed scores.
    report = experiment_report(
        [ExperimentManifest.from_dict(row) for row in raw["manifests"]],
        [ScenarioResult.from_dict(row) for row in raw["results"]])
    _print_or_write(report, args.output)
    return 0 if report["gate_pass"] else 2


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(
        description="Qwen control-plane trajectory and ablation evaluator")
    sub = root.add_subparsers(dest="command", required=True)

    replay = sub.add_parser("replay", help="replay observed first-error fixtures")
    replay.add_argument("--fixture", action="append", default=[],
                        help="fixture JSON (repeatable; defaults to observed fixtures)")
    replay.add_argument("--workspace",
                        help="real workspace used for existing-path preflight")
    replay.add_argument("--output", help="atomic JSON report path")
    replay.set_defaults(handler=command_replay)

    metrics = sub.add_parser("metrics", help="aggregate recorded RunRecord JSON")
    metrics.add_argument("records")
    metrics.add_argument("--k", type=int)
    metrics.add_argument("--output")
    metrics.set_defaults(handler=command_metrics)

    ablation = sub.add_parser(
        "ablation", help="validate and aggregate a paired recorded ablation")
    ablation.add_argument("plan")
    ablation.add_argument("--output")
    ablation.set_defaults(handler=command_ablation)

    snapshot = sub.add_parser(
        "snapshot", help="compare or explicitly update the production snapshot")
    snapshot.add_argument("--project", default=str(REPO_ROOT))
    snapshot.add_argument("--expected", default=str(DEFAULT_SNAPSHOT))
    snapshot.add_argument("--write", action="store_true",
                          help="explicitly replace the expected snapshot")
    snapshot.add_argument("--output")
    snapshot.set_defaults(handler=command_snapshot)

    matrix = sub.add_parser(
        "matrix", help="aggregate the final recorded old/new by model 2x2 matrix")
    matrix.add_argument("plan")
    matrix.add_argument("--output")
    matrix.set_defaults(handler=command_matrix)

    entries = sub.add_parser("entrypoints", help="run scripted product-entrypoint effects (no model)")
    entries.add_argument("--case", action="append", default=[])
    entries.add_argument("--repetitions", type=int, default=1)
    entries.add_argument("--job-mode", choices=("legacy", "observe", "enforce"), default="legacy")
    entries.add_argument("--registry-mode", choices=("legacy", "observe", "enforce"), default="legacy")
    entries.add_argument("--sandbox-mode", choices=("legacy", "required"), default="legacy")
    entries.add_argument("--capabilities-mode", choices=("legacy", "observe", "enforce"), default="legacy")
    entries.add_argument("--source-root", default=str(REPO_ROOT),
                         help="ccb checkout to execute; fixtures remain runner-owned")
    entries.add_argument("--list", action="store_true")
    entries.add_argument("--output", help="new immutable report path; never overwrites")
    entries.set_defaults(handler=command_entrypoints)

    experiments = sub.add_parser("experiment-metrics", help="validate and aggregate experiment evidence")
    experiments.add_argument("report")
    experiments.add_argument("--output")
    experiments.set_defaults(handler=command_experiment_metrics)
    return root


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    try:
        return int(args.handler(args))
    except EvaluationError as exc:
        print(f"evaluation error: {exc}", file=sys.stderr)
        return 64


if __name__ == "__main__":
    raise SystemExit(main())
