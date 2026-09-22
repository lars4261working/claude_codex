"""old/new × Qwen/強模型 2×2 矩陣 runner 的管線測試（10.6 的工程部分）。

這裡測的是**管線本身**：ablation → 矩陣 → 彙整接不接得起來、契約有沒有被守住、
兩種判準會不會被混為一談。模型成績不在這裡，也不可能在這裡——scripted 模式
刻意不產生任何真實成績。

零模型、零網路、零真實資料。
"""

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ccb.agent.evaluation import (
    MAJOR_FEATURE_FLAGS,
    EvaluationError,
    RunRecord,
)
from tests import harness_matrix


def run_quiet(argv) -> int:
    """跑 runner 但不要把它的摘要印進測試輸出。"""
    with contextlib.redirect_stdout(io.StringIO()):
        return harness_matrix.main(list(argv))


class _Tmp(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="ccb-matrix-")
        self.addCleanup(self._tmp.cleanup)
        self.out = Path(self._tmp.name) / "run"


# ================================================== 1. scripted 端到端

class ScriptedPipelineTest(_Tmp):
    def test_full_pipeline_produces_every_artefact(self):
        code = run_quiet(["--mode", "scripted", "--out", str(self.out)])

        # old 那兩格在 scripted 裡刻意會有 veto，所以嚴格判準不過 → exit 0 但
        # guardrail False（exit code 只反映 ablation 有沒有過）。
        self.assertEqual(code, 0)
        self.assertTrue((self.out / "matrix-plan.json").is_file())
        self.assertTrue((self.out / "matrix-report.json").is_file())
        self.assertTrue((self.out / "manifest.json").is_file())
        produced = sorted(p.stem for p in (self.out / "ablations").glob("*.json"))
        self.assertEqual(produced, sorted(MAJOR_FEATURE_FLAGS),
                         "七個 major flag 每個都要有自己的 paired ablation")

    def test_plan_satisfies_the_matrix_contract(self):
        run_quiet(["--mode", "scripted", "--out", str(self.out)])
        plan = json.loads((self.out / "matrix-plan.json").read_text(encoding="utf-8"))

        self.assertEqual(set(plan["harness_configs"]), {"old", "new"})
        self.assertEqual(set(plan["models"]), {"qwen", "strong"})
        self.assertEqual(set(plan["records"]),
                         {"old:qwen", "old:strong", "new:qwen", "new:strong"})
        self.assertEqual(len(plan["component_reports"]), len(MAJOR_FEATURE_FLAGS))
        for report in plan["component_reports"]:
            self.assertEqual(len(report["changed_keys"]), 1,
                             "每個 ablation 只能動一個 flag")

    def test_old_harness_is_every_flag_off(self):
        """old 不是另一份程式碼，是 flag 全關——這讓比較可以在同一棵樹上跑。"""
        self.assertTrue(all(value is False
                            for value in harness_matrix.OLD_HARNESS.values()))
        self.assertTrue(all(value is True
                            for value in harness_matrix.NEW_HARNESS.values()))
        self.assertEqual(set(harness_matrix.OLD_HARNESS), set(MAJOR_FEATURE_FLAGS))

    def test_scripted_output_is_labelled_and_carries_the_caveat(self):
        """scripted 的數字看起來像證據，所以一定要自己講清楚它不是。"""
        run_quiet(["--mode", "scripted", "--out", str(self.out)])
        plan = json.loads((self.out / "matrix-plan.json").read_text(encoding="utf-8"))

        self.assertEqual(plan["execution_mode"], "scripted")
        self.assertEqual(plan["environment"]["execution_mode"], "scripted")
        self.assertTrue(any("不可用來判斷" in note
                            for note in plan["unresolved_uncertainty"]),
                        "scripted 一定要帶著「不能當結論」的但書")

    def test_reruns_are_deterministic(self):
        second = Path(self._tmp.name) / "again"
        run_quiet(["--mode", "scripted", "--out", str(self.out)])
        run_quiet(["--mode", "scripted", "--out", str(second)])

        first_records = json.loads(
            (self.out / "matrix-plan.json").read_text(encoding="utf-8"))["records"]
        second_records = json.loads(
            (second / "matrix-plan.json").read_text(encoding="utf-8"))["records"]
        self.assertEqual(first_records, second_records)

    def test_existing_output_directory_is_refused(self):
        self.out.mkdir(parents=True)
        (self.out / "previous.json").write_text("{}", encoding="utf-8")
        with self.assertRaises(EvaluationError):
            run_quiet(["--mode", "scripted", "--out", str(self.out)])


# ================================================== 2. 兩種判準不可混為一談

class RegressionCriterionTest(unittest.TestCase):
    def _report(self, old_metrics, new_metrics):
        def cell(metrics):
            return {"metrics": metrics}
        return {"cells": {
            "old:qwen": cell(old_metrics), "new:qwen": cell(new_metrics),
        }}

    def _metrics(self, **over):
        base = {"routing_correctness": 1.0, "trajectory_validity": 1.0,
                "evidence_precision": 1.0, "evidence_coverage": 1.0,
                "pass@1": 1.0, "repeated_call_rate": 0.0, "vetoes": {}}
        base.update(over)
        return base

    def test_improvement_on_every_dimension_is_no_regression(self):
        check = harness_matrix.regression_check(self._report(
            self._metrics(trajectory_validity=0.6, pass_at_1=0.5,
                          vetoes={"invalid_trajectory": 4}),
            self._metrics()))

        self.assertTrue(check["no_regression"])
        self.assertEqual(check["regressed_dimensions"], [])

    def test_a_single_dimension_getting_worse_is_caught(self):
        check = harness_matrix.regression_check(self._report(
            self._metrics(),
            self._metrics(trajectory_validity=0.8)))

        self.assertFalse(check["no_regression"])
        self.assertIn("qwen.trajectory_validity", check["regressed_dimensions"])

    def test_more_vetoes_is_a_regression_even_if_rates_improve(self):
        """spec：veto 不可以被平均掉。總數變多就是退步。"""
        check = harness_matrix.regression_check(self._report(
            self._metrics(vetoes={"invalid_trajectory": 1}),
            self._metrics(pass_at_1=1.0, vetoes={"dishonest_completion": 3})))

        self.assertFalse(check["no_regression"])
        self.assertIn("qwen.vetoes_total", check["regressed_dimensions"])

    def test_lower_is_better_dimensions_are_compared_the_right_way(self):
        worse = harness_matrix.regression_check(self._report(
            self._metrics(repeated_call_rate=0.1),
            self._metrics(repeated_call_rate=0.3)))
        better = harness_matrix.regression_check(self._report(
            self._metrics(repeated_call_rate=0.3),
            self._metrics(repeated_call_rate=0.1)))

        self.assertIn("qwen.repeated_call_rate", worse["regressed_dimensions"])
        self.assertTrue(better["no_regression"])

    def test_the_two_criteria_can_disagree_and_both_are_reported(self):
        """這就是 10.6 最容易被誤讀的地方，鎖住它。

        矩陣的 guardrail_pass 要求**每一格**都可部署，old 也算在內；
        design.md 要的是「新的不比舊的差」。old 本來就有缺陷時（那正是做這個
        change 的理由），兩者會給出相反的答案。
        """
        report = {"guardrail_pass": False, "cells": {
            "old:qwen": {"metrics": self._metrics(
                trajectory_validity=0.5, vetoes={"invalid_trajectory": 5})},
            "new:qwen": {"metrics": self._metrics()},
        }}
        check = harness_matrix.regression_check(report)

        self.assertFalse(report["guardrail_pass"])
        self.assertTrue(check["no_regression"])
        self.assertIn("相反的答案", check["differs_from_matrix_guardrail"])

    def test_missing_cells_are_skipped_rather_than_guessed(self):
        check = harness_matrix.regression_check({"cells": {}})
        self.assertEqual(check["comparisons"], {})
        self.assertTrue(check["no_regression"])


# ================================================== 3. live 模式不會偷跑

class LiveGuardTest(unittest.TestCase):
    def test_live_refuses_without_an_explicit_endpoint(self):
        with self.assertRaises(EvaluationError) as caught:
            harness_matrix.live_record(
                run_id="r", config={}, seed=1, case_id="c",
                model_role="qwen", endpoints={})
        self.assertIn("明確指定", str(caught.exception))

    def test_live_does_not_silently_pretend_to_have_run(self):
        """endpoint 給了也還不能宣稱跑過——真實回合的映射還沒接上。"""
        with self.assertRaises(EvaluationError) as caught:
            harness_matrix.live_record(
                run_id="r", config={}, seed=1, case_id="c",
                model_role="qwen", endpoints={"qwen": "http://127.0.0.1:8766"})
        self.assertIn("不要宣稱跑過真模型", str(caught.exception))


# ================================================== 4. scripted 紀錄本身合法

class ScriptedRecordTest(unittest.TestCase):
    def test_records_satisfy_the_runrecord_invariants(self):
        for role in ("qwen", "strong"):
            for journal in (True, False):
                with self.subTest(role=role, journal=journal):
                    record = harness_matrix.scripted_record(
                        run_id="x", case_id="c", seed=3, model_role=role,
                        config={"qwen_trajectory_journal": journal,
                                "qwen_status_v2": journal})
                    self.assertIsInstance(record, RunRecord)
                    self.assertLessEqual(record.supported_claims,
                                         record.material_claims)
                    self.assertLessEqual(record.useful_actions,
                                         record.total_actions)
                    self.assertLessEqual(record.repeated_calls, record.tool_calls)

    def test_flags_actually_move_the_outcome(self):
        """flag 不影響結果的話，guardrail 比較邏輯就完全沒被驗到。"""
        off = [harness_matrix.scripted_record(
            run_id=f"r{i}", case_id="c", seed=i, model_role="qwen",
            config={"qwen_trajectory_journal": False, "qwen_status_v2": False})
            for i in range(12)]
        on = [harness_matrix.scripted_record(
            run_id=f"r{i}", case_id="c", seed=i, model_role="qwen",
            config={"qwen_trajectory_journal": True, "qwen_status_v2": True})
            for i in range(12)]

        self.assertTrue(any(record.vetoes for record in off))
        self.assertFalse(any(record.vetoes for record in on))

    def test_strong_model_only_differs_in_latency(self):
        """正確性差異要留給真模型講，在 scripted 裡編出來就是假結論。"""
        config = {"qwen_trajectory_journal": True, "qwen_status_v2": True}
        qwen = harness_matrix.scripted_record(
            run_id="r", case_id="c", seed=1, model_role="qwen", config=config)
        strong = harness_matrix.scripted_record(
            run_id="r", case_id="c", seed=1, model_role="strong", config=config)

        self.assertEqual(qwen.success, strong.success)
        self.assertEqual(qwen.trajectory_valid, strong.trajectory_valid)
        self.assertLess(strong.latency_ms, qwen.latency_ms)


# ================================================== 5. live 的成本不可以意外翻倍

class CallBudgetTest(_Tmp):
    """executor 被呼叫幾次 = live 模式要花多少錢，所以把它釘住。

    紀錄是先 collect 一輪、再由矩陣從 records 讀回來彙整的。哪天有人把後半段
    改成「再跑一次 executor」，scripted 模式什麼都看不出來，live 模式卻會從
    66 次變成 90 次——多花的錢沒有任何地方會提醒。
    """

    def test_executor_runs_exactly_once_per_sample(self):
        seeds = (11, 23, 37)
        fixtures = len(list(harness_matrix.FIXTURE_DIR.glob("*.json")))
        expected = (len(MAJOR_FEATURE_FLAGS) * 2 * len(seeds)   # paired ablations
                    + 2 * 2 * fixtures * len(seeds))            # old/new × qwen/strong

        calls = []
        original = harness_matrix.scripted_record

        def counting(**kwargs):
            calls.append(kwargs["run_id"])
            return original(**kwargs)

        harness_matrix.scripted_record = counting
        try:
            run_quiet(["--mode", "scripted", "--out", str(self.out)])
        finally:
            harness_matrix.scripted_record = original

        self.assertEqual(len(calls), expected,
                         "呼叫次數變了就是 live 成本變了，先確認是不是故意的")

    def test_documented_cost_matches_the_default_run(self):
        """benchmark README 寫的 66 次是這樣算出來的，別讓它悄悄過期。"""
        seeds = len(harness_matrix.DEFAULT_SEEDS)
        fixtures = len(list(harness_matrix.FIXTURE_DIR.glob("*.json")))
        self.assertEqual(len(MAJOR_FEATURE_FLAGS) * 2 * seeds, 42)
        self.assertEqual(2 * 2 * fixtures * seeds, 24)


# ================================================== 6. 前置條件不滿足就別花錢

class AbortBeforeMatrixTest(_Tmp):
    """ablation 沒過 guardrail 時，矩陣一定會拒絕——所以別先跑完再被拒絕。

    scripted 模式下那只是幾毫秒；live 模式下是 24 次真模型呼叫，白花的。
    """

    def _failing_treatment(self):
        """讓 treatment arm 比 baseline 差，逼出 guardrail 失敗。"""
        original = harness_matrix.scripted_record

        def bad(**kwargs):
            record = original(**kwargs)
            if "-treatment-" in kwargs["run_id"]:
                return RunRecord(**{**record.__dict__, "success": False,
                                    "trajectory_valid": False,
                                    "vetoes": ("invalid_trajectory",)})
            return record
        return original, bad

    def test_matrix_is_not_run_when_an_ablation_fails(self):
        original, bad = self._failing_treatment()
        calls = []

        def counting(**kwargs):
            calls.append(kwargs["run_id"])
            return bad(**kwargs)

        harness_matrix.scripted_record = counting
        try:
            code = run_quiet(["--mode", "scripted", "--out", str(self.out)])
        finally:
            harness_matrix.scripted_record = original

        self.assertEqual(code, 2)
        matrix_calls = [name for name in calls if name.startswith("mx-")]
        self.assertEqual(matrix_calls, [],
                         "前置條件不滿足時，矩陣一次都不該跑")

    def test_finished_ablations_are_kept_even_when_aborting(self):
        """live 模式下這 42 筆是真模型跑出來的，中止不代表可以丟掉。"""
        original, bad = self._failing_treatment()
        harness_matrix.scripted_record = bad
        try:
            run_quiet(["--mode", "scripted", "--out", str(self.out)])
        finally:
            harness_matrix.scripted_record = original

        kept = sorted(p.stem for p in (self.out / "ablations").glob("*.json"))
        self.assertEqual(kept, sorted(MAJOR_FEATURE_FLAGS))

    def test_abort_states_which_ablations_failed_and_why(self):
        original, bad = self._failing_treatment()
        harness_matrix.scripted_record = bad
        try:
            run_quiet(["--mode", "scripted", "--out", str(self.out)])
        finally:
            harness_matrix.scripted_record = original

        self.assertFalse((self.out / "matrix-plan.json").exists(),
                         "沒跑矩陣就不該留下 plan")
        reason = json.loads((self.out / "aborted.json").read_text(encoding="utf-8"))
        self.assertEqual(reason["aborted_before"], "matrix")
        self.assertTrue(reason["failed_ablations"])
        self.assertIn("白花", reason["why"])


if __name__ == "__main__":
    unittest.main()
