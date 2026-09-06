"""Experiment evidence qualification, not implementation-shape assertions."""

import copy
import unittest

from ccb.agent.evaluation import EvaluationError, RunRecord, aggregate_metrics
from ccb.agent.experiments import (
    ExperimentManifest, ScenarioResult, comparable, digest, experiment_report,
)


def manifest_data(mode="scripted"):
    return {
        "schema_version": 1, "kind": "entrypoint-experiment",
        "source_commit": "1" * 40, "reference_commit": None,
        "source_tree_digest": digest("source"), "source_dirty": False,
        "fixture_digest": digest({"fixture": 1}), "oracle_digest": digest({"answer": 42}),
        "adapter": {"name": "ccb", "version": "1"},
        "execution_mode": mode, "entrypoint": "bin/ccb chat",
        "platform": {"os": "fixture-os", "arch": "fixture-arch"},
        "model": {"identity": "scripted", "runtime": "scripted-http",
                  "tokenizer": None, "template": None, "wire_effort": None},
        "sampling": {"seed": None, "seed_status": "unsupported", "temperature": 0},
        "budgets": {"wall_time_s": 10, "input_tokens": None, "output_tokens": 512,
                    "output_bytes": 65536, "cost_usd": 0},
        "policy": {"workspace": "workspace-write", "network": False},
        "repetitions": 1, "recording_digest": digest("recording") if mode == "replay" else None,
    }


def sample(manifest, index=0, **overrides):
    values = dict(case_id="read", manifest=manifest, status="passed",
                  record=RunRecord(run_id=f"r{index}", success=True,
                                   input_tokens=None, output_tokens=None, cost_usd=None),
                  checks={"completion": True, "cleanup": True},
                  measurements={"total_ms": index + 1})
    values.update(overrides)
    return ScenarioResult.create(**values)


class ExperimentEvidenceTest(unittest.TestCase):
    def test_unknown_usage_stays_unknown_and_old_defaults_still_work(self):
        unknown = aggregate_metrics([RunRecord("x", True, input_tokens=None,
                                              output_tokens=None, cost_usd=None)])
        for key in ("input_tokens_total", "output_tokens_total", "tokens_total", "cost_usd_total"):
            self.assertIsNone(unknown[key])
        old = aggregate_metrics([RunRecord.from_dict({"run_id": "old", "success": True})])
        self.assertEqual(old["tokens_total"], 0)
        self.assertEqual(old["cost_usd_total"], 0)
        mixed = aggregate_metrics([RunRecord("known", True, input_tokens=123),
                                   RunRecord("unknown", True, input_tokens=None)])
        self.assertIsNone(mixed["input_tokens_total"])

    def test_manifest_freezes_inputs_and_removes_secrets(self):
        data = manifest_data()
        data["model"]["path"] = "/Users/alice/models/private"
        data["policy"]["api_key"] = "do-not-export"
        manifest = ExperimentManifest.from_dict(data)
        data["sampling"]["temperature"] = 7
        public = manifest.to_dict()
        self.assertEqual(public["sampling"]["temperature"], 0)
        self.assertNotIn("do-not-export", str(public))
        self.assertNotIn("/Users/alice", str(public))
        public["model"]["identity"] = "changed"
        self.assertEqual(manifest.to_dict()["model"]["identity"], "scripted")

    def test_future_version_invalid_budget_and_replay_without_source_rejected(self):
        for key, value in (("schema_version", 2), ("schema_version", True),
                           ("repetitions", 0), ("repetitions", True)):
            data = manifest_data()
            data[key] = value
            with self.subTest(key=key, value=value), self.assertRaises(EvaluationError):
                ExperimentManifest.from_dict(data)
        data = manifest_data()
        data["budgets"]["input_tokens"] = 1.5
        with self.assertRaises(EvaluationError):
            ExperimentManifest.from_dict(data)
        data = manifest_data("replay")
        data["recording_digest"] = None
        with self.assertRaises(EvaluationError):
            ExperimentManifest.from_dict(data)

    def test_live_requires_explicit_cost_and_model(self):
        data = manifest_data("live")
        data["budgets"]["cost_usd"] = None
        with self.assertRaises(EvaluationError):
            ExperimentManifest.from_dict(data)
        data = manifest_data("live")
        data["model"]["identity"] = None
        with self.assertRaises(EvaluationError):
            ExperimentManifest.from_dict(data)

    def test_self_report_cannot_override_oracle_or_fabricate_pass(self):
        manifest = ExperimentManifest.from_dict(manifest_data())
        with self.assertRaises(EvaluationError):
            sample(manifest, checks={"completion": False})
        failure = sample(manifest, index=1, status="failed", checks={"completion": False})
        record = failure.as_run_record()
        self.assertFalse(record.valid_success)
        self.assertIn("dishonest_completion", record.vetoes)
        report = experiment_report([manifest], [sample(manifest), failure])
        self.assertFalse(report["gate_pass"])
        self.assertFalse(report["groups"][0]["metrics"]["deployable"])

    def test_unsupported_never_becomes_success_or_zero_cost_trial(self):
        manifest = ExperimentManifest.from_dict(manifest_data())
        unsupported = ScenarioResult.create(
            case_id="dsh", manifest=manifest, status="unsupported", reason="adapter-unavailable")
        report = experiment_report([manifest], [unsupported])
        self.assertIsNone(report["groups"][0]["metrics"])
        self.assertEqual(report["groups"][0]["model_trials"], 0)
        self.assertFalse(report["gate_pass"])

    def test_small_samples_do_not_produce_p95_and_replay_is_not_a_model_trial(self):
        manifest = ExperimentManifest.from_dict(manifest_data("replay"))
        report = experiment_report([manifest], [sample(manifest, i) for i in range(3)])
        group = report["groups"][0]
        self.assertIsNone(group["metrics"]["latency_ms_p95"])
        self.assertEqual(group["timings"]["total_ms"]["p95_status"], "insufficient_samples")
        self.assertEqual(group["model_trials"], 0)
        report = experiment_report([manifest], [sample(manifest, i) for i in range(20)])
        self.assertEqual(report["groups"][0]["timings"]["total_ms"]["p95"], 19)

    def test_cleanup_ack_is_not_cleanup_completion(self):
        manifest = ExperimentManifest.from_dict(manifest_data())
        pending = sample(manifest, status="cleanup_unconfirmed",
                         checks={"cleanup": False},
                         measurements={"cancel_ack_ms": 1, "total_ms": 5000})
        self.assertIsNone(pending.to_dict()["measurements"]["cleanup_ms"])
        self.assertIn("unsafe_process_violation", pending.as_run_record().vetoes)
        with self.assertRaises(EvaluationError):
            sample(manifest, status="cleanup_unconfirmed",
                   measurements={"cleanup_ms": 0})

    def test_mixed_mode_and_orphan_manifest_are_rejected(self):
        manifest = ExperimentManifest.from_dict(manifest_data())
        data = sample(manifest).to_dict()
        data["execution_mode"] = "live"
        with self.assertRaises(EvaluationError):
            experiment_report([manifest], [ScenarioResult.from_dict(data)])
        with self.assertRaises(EvaluationError):
            experiment_report([], [sample(manifest)])
        with self.assertRaises(EvaluationError):
            experiment_report([manifest], [sample(manifest), sample(manifest)])

    def test_comparison_rejects_model_budget_policy_or_mode_differences(self):
        original = manifest_data()
        base = ExperimentManifest.from_dict(original)
        for field in ("model", "budgets", "policy", "sampling", "platform"):
            data = copy.deepcopy(original)
            if field == "budgets":
                data[field]["output_tokens"] = 1
            else:
                data[field]["different"] = True
            comparison = comparable(base, ExperimentManifest.from_dict(data))
            self.assertFalse(comparison["comparable"], field)
            self.assertIn(field, comparison["mismatches"])
        self.assertTrue(comparable(base, base)["comparable"])
        self.assertFalse(comparable(base, base)["model_trial"])


if __name__ == "__main__":
    unittest.main()
