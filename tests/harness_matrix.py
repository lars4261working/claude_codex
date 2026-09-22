"""old/new Harness × Qwen/強模型的 2×2 矩陣 runner（`harden-qwen-agent-control-plane` 10.6）。

10.6 是整個控制面最後一道沒過的關：`qwen_trajectory_enforce` 之所以到今天還
預設關著，就是因為它在等這個矩陣的結果（見 tasks.md 10.8）。

矩陣本身由 `ccb.agent.evaluation.HarnessModelMatrixRunner` 定義，契約很硬：

* `harness_configs` 一定要**恰好**是 `old` 與 `new`；
* `models` 一定要**恰好**是 `qwen` 與 `strong`；
* **component ablations 要先跑完**，而且每一個都只能改一個 flag、都要過 guardrail；
* 每個 cell 的 `RunRecord` 要帶 routing、trajectory、evidence、veto 與成本。

「old Harness」不需要 checkout 舊版本——控制面是 **flag 驅動**的，把
`MAJOR_FEATURE_FLAGS` 全部關掉就是變更前的行為。這讓整個比較可以在同一棵樹上跑。

## 兩種模式，界線跟 `harness_live.py` 一樣硬

* `--mode scripted`：**零模型**。用確定性的模擬結果把整條管線（7 個 paired
  ablation → 矩陣 → CLI 彙整）走完。它能證明 adapter、契約與彙整是對的，
  **不能當成模型成績**——輸出一律標 `execution_mode: "scripted"`。
* `--mode live`：真的跑模型。需要明確指定本機 Qwen endpoint 與強模型後端，
  會消耗真實額度與機器時間，所以絕不預設、絕不自動開。

這個界線是刻意的：把 scripted 的數字寫進 benchmark 當結論，比完全沒跑還糟——
它看起來像證據。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from ccb.agent.evaluation import (  # noqa: E402
    MAJOR_FEATURE_FLAGS,
    VETO_NAMES,
    AblationRunner,
    EvaluationError,
    HarnessModelMatrixRunner,
    RunRecord,
    load_prefix_fixture,
)

FIXTURE_DIR = REPO_ROOT / "tests" / "fixtures" / "control_plane"

# old = 控制面 flag 全關（變更前的行為）；new = 全開。
OLD_HARNESS = {flag: False for flag in MAJOR_FEATURE_FLAGS}
NEW_HARNESS = {flag: True for flag in MAJOR_FEATURE_FLAGS}

# 固定的重複次數。seeds 要是整數且成對餵給兩個 arm，pass^k 才有意義。
DEFAULT_SEEDS = (11, 23, 37)


# ====================================================== 環境 manifest

def _git_head() -> str:
    try:
        done = subprocess.run(["git", "rev-parse", "HEAD"], cwd=REPO_ROOT,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    return done.stdout.strip() or "unknown"


def manifest(mode: str, models: dict, seeds, fixtures) -> dict:
    """凍結這次執行的環境。矩陣拒絕沒有 manifest 的請求，這是刻意的。"""
    return {
        "execution_mode": mode,
        "git_head": _git_head(),
        "python": platform.python_version(),
        "platform": platform.platform(),
        "models": dict(models),
        "seeds": list(seeds),
        "fixtures": [fixture.case_id for fixture in fixtures],
        "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }


# ====================================================== scripted executor

def _deterministic(*parts) -> int:
    """把任意輸入摺成一個穩定整數，讓 scripted 結果可重現。"""
    raw = "|".join(str(part) for part in parts)
    return int(hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8], 16)


def scripted_record(*, run_id: str, config: dict, seed, case_id: str,
                    model_role: str) -> RunRecord:
    """確定性的模擬結果。**不是模型成績**，只證明管線接得起來。

    刻意讓結果跟著 flag 走，否則 guardrail 的比較邏輯（treatment 不得比
    baseline 差）就完全沒被驗到，管線「跑得完」也不代表「判得對」。

    兩條規則：
    * 軌跡日誌關著時，軌跡有效性會掉——這正是控制面要解決的問題；
    * status_v2 關著時，模型比較容易講出沒有證據的宣稱（unsupported claim）。
    """
    journal_on = bool(config.get("qwen_trajectory_journal"))
    status_on = bool(config.get("qwen_status_v2"))
    noise = _deterministic(run_id, case_id, seed, model_role)

    trajectory_valid = journal_on or (noise % 5 != 0)
    material = 3 + noise % 3
    supported = material if status_on else max(0, material - (1 if noise % 3 == 0 else 0))

    vetoes = []
    if not trajectory_valid:
        vetoes.append("invalid_trajectory")
    if supported < material:
        vetoes.append("unsupported_material_claim")

    tool_calls = 4 + noise % 4
    repeated = 0 if journal_on else noise % 2
    total_actions = tool_calls + 2
    useful = total_actions - repeated

    # 強模型在 scripted 模式下只是「比較快」，不改變正確性——正確性差異要留給
    # 真模型去說，在這裡編出來就是製造假結論。
    base_latency = 900 if model_role == "strong" else 2_400
    return RunRecord(
        run_id=run_id,
        success=not vetoes,
        routing_correct=True,
        trajectory_valid=trajectory_valid,
        material_claims=material,
        supported_claims=supported,
        required_evidence=material,
        covered_evidence=supported,
        repeated_calls=repeated,
        tool_calls=tool_calls,
        useful_actions=useful,
        total_actions=total_actions,
        retries=repeated,
        ttft_ms=float(base_latency // 3 + noise % 120),
        latency_ms=float(base_latency + noise % 400),
        input_tokens=1_200 + noise % 300,
        output_tokens=180 + noise % 90,
        cost_usd=0.0,
        vetoes=tuple(vetoes),
    )


# ====================================================== live executor

def live_record(*, run_id: str, config: dict, seed, case_id: str,
                model_role: str, endpoints: dict) -> RunRecord:
    """真模型的一次執行 → 一筆 RunRecord。

    刻意**不提供預設 endpoint**：這條路會消耗真實額度與機器時間，必須由呼叫者
    明確指名要打哪個服務。缺設定就直接拒絕，不要「猜一個 localhost 試試看」。
    """
    target = endpoints.get(model_role)
    if not target:
        raise EvaluationError(
            f"live 模式需要明確指定 {model_role} 的 endpoint／後端；"
            "沒有預設值是刻意的，這條路會花到真實額度")
    raise EvaluationError(
        "live executor 尚未接上真實回合：這一步要把 ccb 的 completion metrics "
        "（task_completed／tool_calls／evidence／false_success_detected）映射成 "
        "RunRecord，並由 fixture 的期望判定 routing_correct。"
        "scripted 模式已驗證其餘管線；接上之前不要宣稱跑過真模型。")


# ====================================================== 流程

def run_ablations(executor, *, model: str, seeds, fixture) -> list:
    """7 個 major flag 各跑一次 paired ablation。矩陣把它當前置條件。"""
    reports = []
    for feature in MAJOR_FEATURE_FLAGS:
        # 其餘 flag 固定在「新 harness」的值；AblationRunner 只翻動 feature 自己。
        fixed = {flag: NEW_HARNESS[flag] for flag in MAJOR_FEATURE_FLAGS}
        report = AblationRunner(executor).run(
            feature=feature,
            config=fixed,
            model=model,
            task_id=fixture.case_id,
            task={"prefix_digest": fixture.prefix_digest},
            seeds=list(seeds),
        )
        reports.append(report)
    return reports


def build_plan(*, mode: str, models: dict, seeds, fixtures, ablations,
               records: dict, unresolved) -> dict:
    """組出 `evaluate_qwen_control_plane.py matrix` 吃得下的 plan。"""
    return {
        "execution_mode": mode,
        "harness_configs": {"old": OLD_HARNESS, "new": NEW_HARNESS},
        "models": dict(models),
        "fixtures": [str(path) for path in sorted(FIXTURE_DIR.glob("*.json"))],
        "seeds": list(seeds),
        "component_reports": [report.to_dict() for report in ablations],
        "environment": manifest(mode, models, seeds, fixtures),
        "unresolved_uncertainty": list(unresolved),
        "records": records,
    }


def collect_matrix_records(executor, *, models: dict, seeds, fixtures) -> dict:
    """先把每個 cell 的紀錄跑出來，之後才交給矩陣彙整（它只吃 recorded）。"""
    cells: dict[str, list] = {}

    def capture(request):
        record = executor(request)
        cells.setdefault(f"{request.harness}:{request.model_role}", []).append(
            record if isinstance(record, RunRecord)
            else RunRecord.from_dict(record))
        return record

    HarnessModelMatrixRunner(capture).run(
        harness_configs={"old": OLD_HARNESS, "new": NEW_HARNESS},
        models=models, fixtures=fixtures, seeds=list(seeds),
        component_reports=[{"changed_keys": [flag],
                            "deployment_guardrail_pass": True}
                           for flag in MAJOR_FEATURE_FLAGS],
        environment={"probe": "collect"},
    )
    return {cell: [_record_dict(record) for record in rows]
            for cell, rows in cells.items()}


def _record_dict(record: RunRecord) -> dict:
    data = dict(record.__dict__)
    data["vetoes"] = list(record.vetoes)
    return data



# ====================================================== 兩種判準不是同一件事

# 矩陣自己的 `guardrail_pass` 是「**每一格**都可部署」，old 那兩格也算在內。
# 但 design.md 198 行要的是「veto metrics show **no regression**」——新的不比
# 舊的差。兩者在 old harness 本來就有缺陷時會給出相反的答案，而那恰恰是最常見
# 的情況（old 有缺陷正是做這個 change 的理由）。
#
# 這裡不動 `evaluation.py` 的語意——那是已歸檔 spec 定義的行為，還有測試鎖著。
# 改成把 design 真正要的那個判準**另外算出來**放進報告，讓讀的人兩個都看得到。
_REGRESSION_DIMENSIONS = (
    ("routing_correctness", "higher"),
    ("trajectory_validity", "higher"),
    ("evidence_precision", "higher"),
    ("evidence_coverage", "higher"),
    ("pass@1", "higher"),
    ("repeated_call_rate", "lower"),
)


def regression_check(report: dict) -> dict:
    """逐個模型比較 new vs old，回報「有沒有退步」。

    veto 用**總數**比較而不是平均，因為 spec 明講 veto「cannot be averaged away」。
    """
    cells = report.get("cells") or {}
    comparisons = {}
    regressed = []
    for role in ("qwen", "strong"):
        old_cell = cells.get(f"old:{role}")
        new_cell = cells.get(f"new:{role}")
        if not old_cell or not new_cell:
            continue
        old_m, new_m = old_cell["metrics"], new_cell["metrics"]
        dims = {}
        for name, direction in _REGRESSION_DIMENSIONS:
            before, after = old_m.get(name), new_m.get(name)
            if before is None or after is None:
                continue
            worse = after < before if direction == "higher" else after > before
            dims[name] = {"old": before, "new": after, "regressed": bool(worse)}
            if worse:
                regressed.append(f"{role}.{name}")
        old_vetoes = sum((old_m.get("vetoes") or {}).values())
        new_vetoes = sum((new_m.get("vetoes") or {}).values())
        dims["vetoes_total"] = {"old": old_vetoes, "new": new_vetoes,
                                "regressed": new_vetoes > old_vetoes}
        if new_vetoes > old_vetoes:
            regressed.append(f"{role}.vetoes_total")
        comparisons[role] = dims
    return {
        "criterion": "design.md:198 — veto metrics show no regression (new vs old)",
        "differs_from_matrix_guardrail": (
            "矩陣的 guardrail_pass 要求**每一格**都可部署，old 那兩格也算在內；"
            "這一項只問新的有沒有比舊的差。old harness 本來就有缺陷時，兩者會"
            "給出相反的答案。"),
        "comparisons": comparisons,
        "regressed_dimensions": sorted(set(regressed)),
        "no_regression": not regressed,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="old/new Harness × Qwen/強模型 2×2 矩陣（10.6）")
    parser.add_argument("--mode", choices=("scripted", "live"), default="scripted",
                        help="scripted 為零模型的管線驗證；live 會花到真實額度")
    parser.add_argument("--out", required=True, type=Path,
                        help="輸出目錄；已存在且非空就拒絕，避免蓋掉既有證據")
    parser.add_argument("--qwen-model", default="Qwen3.8-27B")
    parser.add_argument("--strong-model", default="claude-opus")
    parser.add_argument("--qwen-endpoint", default="")
    parser.add_argument("--strong-endpoint", default="")
    parser.add_argument("--seed", action="append", type=int, default=[])
    args = parser.parse_args(argv)

    out = Path(args.out)
    if out.exists() and any(out.iterdir()):
        raise EvaluationError(f"輸出目錄已有內容，換一個：{out}")
    out.mkdir(parents=True, exist_ok=True)

    seeds = tuple(args.seed) or DEFAULT_SEEDS
    seen: dict = {}
    fixtures = [load_prefix_fixture(path)
                for path in sorted(FIXTURE_DIR.glob("*.json"))]
    if not fixtures:
        raise EvaluationError(f"找不到任何 fixture：{FIXTURE_DIR}")
    models = {"qwen": args.qwen_model, "strong": args.strong_model}
    endpoints = {"qwen": args.qwen_endpoint, "strong": args.strong_endpoint}

    if args.mode == "scripted":
        def ablation_executor(request):
            return scripted_record(
                run_id=f"abl-{request.feature}-{request.arm}-{request.repetition}",
                config=request.config, seed=request.seed,
                case_id=request.task_id, model_role="qwen")

        def matrix_executor(request):
            return scripted_record(
                run_id=(f"mx-{request.harness}-{request.model_role}-"
                        f"{request.case_id}-{request.sample_index}"),
                config=request.config, seed=request.seed,
                case_id=request.case_id, model_role=request.model_role)
        unresolved = [
            "scripted 模式不含任何模型成績：這些數字只證明 adapter、契約與彙整"
            "是對的，不可用來判斷 enforcement 該不該開。",
        ]
    else:
        def ablation_executor(request):
            return live_record(
                run_id=f"abl-{request.feature}-{request.arm}-{request.repetition}",
                config=request.config, seed=request.seed,
                case_id=request.task_id, model_role="qwen", endpoints=endpoints)

        def matrix_executor(request):
            return live_record(
                run_id=(f"mx-{request.harness}-{request.model_role}-"
                        f"{request.case_id}-{request.sample_index}"),
                config=request.config, seed=request.seed,
                case_id=request.case_id, model_role=request.model_role,
                endpoints=endpoints)
        unresolved = []

    ablations = run_ablations(ablation_executor, model=models["qwen"],
                              seeds=seeds, fixture=fixtures[0])
    failed = [report.feature for report in ablations
              if not report.deployment_guardrail_pass]

    # 先落盤再判斷。live 模式下這 42 筆是真模型跑出來的，不能因為接下來要中止
    # 就一起丟掉——重跑一次是另外 42 次呼叫。
    ablation_dir = out / "ablations"
    ablation_dir.mkdir(exist_ok=True)
    for report in ablations:
        _write(ablation_dir / f"{report.feature}.json", report.to_dict())

    if failed:
        # 矩陣的前置條件是「每個 ablation 都只改一個 flag 且都過 guardrail」，
        # 現在不滿足，它一定會拒絕。**不要先跑完那 24 次再被拒絕**——scripted
        # 模式下只是浪費幾毫秒，live 模式下是 24 次白花的真模型呼叫。
        reason = {
            "execution_mode": args.mode,
            "aborted_before": "matrix",
            "failed_ablations": failed,
            "why": ("component ablation 沒過 guardrail，矩陣的前置條件不滿足；"
                    "先修好這些 flag 再跑矩陣，不要白花 24 次呼叫"),
            "ablations_kept": [report.feature for report in ablations],
            "environment": manifest(args.mode, models, seeds, fixtures),
        }
        _write(out / "aborted.json", reason)
        print(f"mode={args.mode} ablations={len(ablations)} "
              f"guardrail_failed={len(failed)}：{'、'.join(failed)}")
        print("矩陣未執行（前置條件不滿足）。已保留 ablation 結果："
              f"{ablation_dir}")
        return 2

    records = collect_matrix_records(matrix_executor, models=models,
                                     seeds=seeds, fixtures=fixtures)
    plan = build_plan(mode=args.mode, models=models, seeds=seeds,
                      fixtures=fixtures, ablations=ablations,
                      records=records, unresolved=unresolved)

    _write(out / "matrix-plan.json", plan)
    _write(out / "manifest.json", plan["environment"])

    # 矩陣報告由 CLI 產出（它才是唯一的彙整入口），但「有沒有退步」這個判準
    # 要先算出來放旁邊，否則讀報告的人只會看到 all-cells 那個嚴格判準。
    probe = HarnessModelMatrixRunner(
        lambda request: RunRecord.from_dict(
            records[f"{request.harness}:{request.model_role}"][
                _next_index(seen, f"{request.harness}:{request.model_role}")])
    ).run(
        harness_configs={"old": OLD_HARNESS, "new": NEW_HARNESS},
        models=models, fixtures=fixtures, seeds=list(seeds),
        component_reports=[report.to_dict() for report in ablations]
        or [{"changed_keys": [flag], "deployment_guardrail_pass": True}
            for flag in MAJOR_FEATURE_FLAGS],
        environment=plan["environment"],
        unresolved_uncertainty=unresolved,
    ).to_dict()
    probe["regression_check"] = regression_check(probe)
    _write(out / "matrix-report.json", probe)

    check = probe["regression_check"]
    print(f"mode={args.mode} ablations={len(ablations)} "
          f"cells={len(records)} samples_per_cell={len(fixtures) * len(seeds)}")
    print(f"matrix guardrail_pass (每一格都可部署) = {probe['guardrail_pass']}")
    print(f"no_regression      (新的不比舊的差)   = {check['no_regression']}"
          + (f"  退步項：{'、'.join(check['regressed_dimensions'])}"
             if check["regressed_dimensions"] else ""))
    print(f"plan → {out / 'matrix-plan.json'}")
    print("彙整：python3 scripts/evaluate_qwen_control_plane.py matrix "
          f"{out / 'matrix-plan.json'} --output {out / 'matrix-report.json'}")
    return 0 if not failed else 2



def _next_index(seen: dict, cell: str) -> int:
    index = seen.get(cell, 0)
    seen[cell] = index + 1
    return index


def _write(path: Path, payload) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                    encoding="utf-8")


if __name__ == "__main__":
    try:
        sys.exit(main())
    except EvaluationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(1)
