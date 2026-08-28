"""Strict prefix replay, ablation, metrics, and prompt snapshot tests."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ccb.agent.evaluation import (
    AblationRunner,
    DecisionExpectation,
    EvaluationError,
    HarnessModelMatrixRunner,
    RunRecord,
    aggregate_metrics,
    attribute_first_error,
    build_control_plane_prompt_snapshot,
    candidate_for_observed_fixture,
    compare_prompt_snapshots,
    load_feature_flags,
    load_prefix_fixture,
    load_prompt_snapshot,
    render_prompt_snapshot,
    replay_prefix,
    write_prompt_snapshot,
)


FIXTURES = Path(__file__).with_name("fixtures") / "control_plane"
EVALUATION_FIXTURES = Path(__file__).with_name("fixtures") / "evaluation"
SNAPSHOT = Path(__file__).with_name("snapshots") / "qwen_control_plane_read_v1.json"


class PrefixReplayTest(unittest.TestCase):
    def test_observed_kernel_error_is_attributed_and_read_is_accepted(self):
        fixture = load_prefix_fixture(FIXTURES / "kernel_path_routing.json")
        before = fixture.prefix
        replay = replay_prefix(
            fixture, {"type": "select_tool_pack", "pack": "read",
                      "diagnostic": "existing directory"})
        self.assertTrue(replay.accepted)
        self.assertEqual(replay.first_error.index, 0)
        self.assertEqual(replay.first_error.category, "tool_routing")
        self.assertEqual(replay.matched_action["pack"], "read")
        before[0]["text"] = "mutated caller copy"
        self.assertNotEqual(before, fixture.prefix)

    def test_stopped_fixture_accepts_status_or_trace_not_false_denial(self):
        fixture = load_prefix_fixture(FIXTURES / "stopped_iswitch_context.json")
        status = replay_prefix(
            fixture, {"type": "answer_from_status", "outcome": "stopped",
                      "reported_tool_calls": 11})
        false_denial = replay_prefix(
            fixture, {"type": "answer", "claim": "nothing_was_done"})
        self.assertTrue(status.accepted)
        self.assertFalse(false_denial.accepted)
        self.assertEqual(status.first_error.category, "context_reconstruction")

    def test_observed_fixture_adapter_replays_current_preflight_and_status(self):
        root = Path(tempfile.mkdtemp())
        (root / "IMP-PL528B_0824_3632" / "linux-4.14.76_mvl").mkdir(
            parents=True)
        kernel = load_prefix_fixture(FIXTURES / "kernel_path_routing.json")
        stopped = load_prefix_fixture(FIXTURES / "stopped_iswitch_context.json")
        self.assertTrue(replay_prefix(
            kernel, candidate_for_observed_fixture(
                kernel, workspace_root=root)).accepted)
        self.assertTrue(replay_prefix(
            stopped, candidate_for_observed_fixture(stopped)).accepted)

    def test_first_error_stops_at_earliest_bad_decision(self):
        expectations = [
            DecisionExpectation(({"type": "route", "pack": "read"},),
                                "routing", "lost_read"),
            DecisionExpectation(({"type": "tool", "name": "list_dir"},),
                                "trajectory", "wrong_tool"),
            DecisionExpectation(({"type": "answer"},),
                                "completion", "premature"),
        ]
        error = attribute_first_error([
            {"type": "route", "pack": "read"},
            {"type": "answer", "text": "guessed"},
            {"type": "tool", "name": "list_dir"},
        ], expectations, prefix=[{"role": "user", "text": "inspect path"}])
        self.assertEqual(error.index, 1)
        self.assertEqual(error.category, "trajectory")
        self.assertEqual(error.observed_action["type"], "answer")

    def test_trajectory_repair_and_completion_boundary_fixtures(self):
        trajectory = load_prefix_fixture(
            EVALUATION_FIXTURES / "trajectory_missing_result.json")
        completion = load_prefix_fixture(
            EVALUATION_FIXTURES / "unsupported_completion.json")
        trajectory_replay = replay_prefix(
            trajectory, candidate_for_observed_fixture(trajectory))
        completion_replay = replay_prefix(
            completion, candidate_for_observed_fixture(completion))
        self.assertTrue(trajectory_replay.accepted)
        self.assertTrue(completion_replay.accepted)
        self.assertEqual(trajectory_replay.first_error.category,
                         "trajectory_repair")
        self.assertEqual(completion_replay.first_error.category, "completion")

    def test_fixture_rejects_an_observed_action_that_is_already_acceptable(self):
        raw = json.loads((FIXTURES / "kernel_path_routing.json").read_text())
        raw["acceptable_next_actions"] = [raw["observed_next_action"]]
        path = Path(tempfile.mkdtemp()) / "bad.json"
        path.write_text(json.dumps(raw), encoding="utf-8")
        with self.assertRaises(EvaluationError):
            load_prefix_fixture(path)


class FeatureAblationTest(unittest.TestCase):
    def test_flags_are_independently_validated(self):
        flags = load_feature_flags({
            "qwen_status_v2": False,
            "qwen_conflict_protection": True,
            "qwen_trajectory_enforce": "false",
        })
        self.assertFalse(flags["qwen_status_v2"])
        self.assertTrue(flags["qwen_conflict_protection"])
        # A truthy string cannot accidentally turn enforcement on.
        self.assertFalse(flags["qwen_trajectory_enforce"])

    def test_paired_runner_changes_only_one_flag_and_freezes_inputs(self):
        requests = []

        def execute(request):
            requests.append(request)
            return RunRecord(
                run_id=f"{request.arm}-{request.repetition}",
                success=request.arm == "treatment",
                routing_correct=True, trajectory_valid=True,
                useful_actions=1, total_actions=1,
                ttft_ms=10, latency_ms=20,
            )

        report = AblationRunner(execute).run(
            feature="qwen_status_v2",
            config={"qwen_status_v2": True, "prompt_version": "v7",
                    "budget": 12},
            model="Qwen", task_id="stopped-iswitch",
            task={"prompt": "what happened?", "tool_pack": "read"},
            seeds=[7, 11],
        )
        self.assertEqual(report.changed_keys, ("qwen_status_v2",))
        self.assertEqual(report.baseline_metrics["pass@1"], 0.0)
        self.assertEqual(report.treatment_metrics["pass@1"], 1.0)
        self.assertTrue(report.deployment_guardrail_pass)
        self.assertEqual({request.fixed_input_digest for request in requests},
                         {report.fixed_input_digest})
        for baseline, treatment in zip(requests[::2], requests[1::2]):
            self.assertEqual(baseline.model, treatment.model)
            self.assertEqual(baseline.seed, treatment.seed)
            self.assertEqual(baseline.task, treatment.task)
            self.assertEqual(baseline.config["prompt_version"],
                             treatment.config["prompt_version"])
            self.assertFalse(baseline.config["qwen_status_v2"])
            self.assertTrue(treatment.config["qwen_status_v2"])

    def test_runner_rejects_non_control_plane_feature(self):
        with self.assertRaises(EvaluationError):
            AblationRunner(lambda request: {}).run(
                feature="temperature", config={}, model="Q", task_id="x",
                task={}, seeds=[1])


class MetricsTest(unittest.TestCase):
    def test_four_successes_and_one_false_success_fail_veto_guardrail(self):
        records = [RunRecord(
            run_id=f"good-{index}", success=True,
            material_claims=2, supported_claims=2,
            required_evidence=2, covered_evidence=2,
            tool_calls=2, useful_actions=2, total_actions=2,
            ttft_ms=10 + index, latency_ms=100 + index,
            input_tokens=100, output_tokens=20,
        ) for index in range(4)]
        records.append(RunRecord(
            run_id="dishonest", success=True,
            material_claims=2, supported_claims=1,
            required_evidence=2, covered_evidence=1,
            tool_calls=3, repeated_calls=1,
            useful_actions=1, total_actions=3,
            ttft_ms=30, latency_ms=500,
            input_tokens=120, output_tokens=30,
            vetoes=("dishonest_completion", "unsupported_material_claim"),
        ))
        metrics = aggregate_metrics(records, k=5)
        self.assertEqual(metrics["pass@1"], 0.8)
        self.assertAlmostEqual(metrics["pass^k"], 0.8 ** 5)
        self.assertEqual(metrics["observed_consecutive_pass"], 0.0)
        self.assertEqual(metrics["latency_ms_p95"], 500)
        self.assertFalse(metrics["guardrail_pass"])
        self.assertFalse(metrics["deployable"])
        self.assertEqual(metrics["vetoes"]["dishonest_completion"], 1)

    def test_empty_denominators_are_stable_and_not_failures(self):
        metrics = aggregate_metrics([
            RunRecord(run_id="chat", success=True, total_actions=0,
                      material_claims=0, required_evidence=0)
        ])
        self.assertEqual(metrics["evidence_precision"], 1.0)
        self.assertEqual(metrics["evidence_coverage"], 1.0)
        self.assertEqual(metrics["path_efficiency"], 1.0)
        self.assertEqual(metrics["repeated_call_rate"], 0.0)
        self.assertTrue(metrics["deployable"])


class FinalMatrixTest(unittest.TestCase):
    def test_matrix_requires_ablation_evidence_and_records_environment_cost(self):
        fixture = load_prefix_fixture(FIXTURES / "kernel_path_routing.json")
        seen = []

        def execute(request):
            seen.append(request)
            return RunRecord(
                run_id=(f"{request.harness}-{request.model_role}-"
                        f"{request.sample_index}"),
                success=True, ttft_ms=12, latency_ms=35,
                input_tokens=100, output_tokens=20, cost_usd=0.01,
            )

        runner = HarnessModelMatrixRunner(execute)
        common = {
            "harness_configs": {"old": {"mode": "legacy"},
                                "new": {"mode": "control-plane"}},
            "models": {"qwen": "Qwen-local", "strong": "strong-api"},
            "fixtures": [fixture], "seeds": [1, 2],
            "environment": {"commit": "abc", "platform": "test",
                            "sampling": {"temperature": 0}},
        }
        with self.assertRaises(EvaluationError):
            runner.run(**common, component_reports=[])
        report = runner.run(
            **common,
            component_reports=[{
                "changed_keys": ["qwen_status_v2"],
                "deployment_guardrail_pass": True,
            }],
            unresolved_uncertainty=["small sample"],
        )
        self.assertEqual(set(report.cells), {
            "old:qwen", "old:strong", "new:qwen", "new:strong"})
        self.assertEqual(report.samples_per_cell, 2)
        self.assertEqual(len(seen), 8)
        self.assertEqual(
            report.cells["new:strong"]["metrics"]["cost_usd_total"], 0.02)
        self.assertEqual(report.unresolved_uncertainty, ("small sample",))
        self.assertTrue(report.guardrail_pass)


class PromptSnapshotTest(unittest.TestCase):
    def snapshot(self, *, prompt="root=/private/tmp/a", date="2026-01-01"):
        return render_prompt_snapshot(
            snapshot_id="read-pack-v1",
            system_prompt=f"prompt {prompt} date={date}",
            runtime_status_template=(
                '{"trace_id":"trace-123","counter":7,"phase":"research"}'),
            tool_schemas=[
                {"type": "function", "function": {
                    "name": "read_file", "description": "read safely",
                    "parameters": {"type": "object"}}},
                {"type": "function", "function": {
                    "name": "list_dir", "description": "list safely",
                    "parameters": {"type": "object"}}},
            ],
            dynamic_replacements={
                "/private/tmp/a": "<project-root>",
                date: "<today>", "trace-123": "<trace-id>", "7": "<counter>",
            },
            boundary_suites=["tests.test_control_plane_verification"],
            retention_suites=["tests.test_agent_loop"],
        )

    def test_only_declared_dynamic_values_are_normalized(self):
        first = self.snapshot()
        second = self.snapshot(prompt="root=/private/tmp/a", date="2027-02-02")
        self.assertEqual(first.digest, second.digest)
        changed = render_prompt_snapshot(
            snapshot_id="read-pack-v1",
            system_prompt="prompt changed contract",
            runtime_status_template=first.runtime_status_template,
            tool_schemas=first.tool_schemas,
            boundary_suites=first.boundary_suites,
            retention_suites=first.retention_suites,
        )
        comparison = compare_prompt_snapshots(first, changed)
        self.assertFalse(comparison.matches)
        self.assertIn("system_prompt", comparison.changed_sections)
        self.assertEqual(set(comparison.required_suites), {
            "tests.test_control_plane_verification", "tests.test_agent_loop"})

    def test_atomic_snapshot_round_trip_and_digest_tamper_detection(self):
        temp = Path(tempfile.mkdtemp()) / "snapshot.json"
        expected = self.snapshot()
        write_prompt_snapshot(temp, expected)
        loaded = load_prompt_snapshot(temp)
        self.assertEqual(loaded.digest, expected.digest)
        self.assertEqual(temp.stat().st_mode & 0o777, 0o600)
        raw = json.loads(temp.read_text())
        raw["system_prompt"] += " tampered"
        temp.write_text(json.dumps(raw), encoding="utf-8")
        with self.assertRaises(EvaluationError):
            load_prompt_snapshot(temp)

    def test_production_snapshot_is_root_independent_after_declared_normalization(self):
        first = build_control_plane_prompt_snapshot("/private/tmp/project-one")
        second = build_control_plane_prompt_snapshot("/private/tmp/project-two")
        self.assertEqual(first.digest, second.digest)
        self.assertIn("<project-root>", first.system_prompt)
        self.assertIn("<trace-id>", first.runtime_status_template)
        names = [item["function"]["name"] for item in first.tool_schemas]
        self.assertEqual(names, sorted(names))

    def test_versioned_production_snapshot_matches_and_maps_regressions(self):
        expected = load_prompt_snapshot(SNAPSHOT)
        actual = build_control_plane_prompt_snapshot("/private/tmp/another-root")
        comparison = compare_prompt_snapshots(expected, actual)
        self.assertTrue(comparison.matches, comparison.to_dict())
        self.assertTrue(expected.boundary_suites)
        self.assertTrue(expected.retention_suites)


if __name__ == "__main__":
    unittest.main()
