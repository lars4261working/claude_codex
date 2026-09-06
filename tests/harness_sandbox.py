"""Supplemental S admission/rollback oracle using E's real product fixtures."""

import hashlib
import json
import subprocess
from pathlib import Path

from tests.harness_entrypoints import (ROOT, Events, _api, _process, _stop_process,
                                       _wait, fixture, turn)
from ccb.agent.experiments import digest


def run_admission_drill(*, legacy_source_root=ROOT):
    checks = {}
    with fixture("dispatch") as ctx:
        ctx["handler"].script = [turn(tool_calls=[("run_bash", {"command": "printf x >> marker"})]),
                                 turn(text="The command has been handled according to the execution policy.")]
        ctx["cli_args"] = ["--job-runtime", "enforce", "--tool-registry", "enforce",
                           "--process-sandbox", "required"]
        proc, base, log = _process(ctx)
        events = None
        try:
            events = Events(base)
            _api(base, "/api/send", {"backend": "qwen", "text": "Run the local command fixture."})
            _wait(lambda: not _api(base, "/api/state")["busy"])
            done = _wait(lambda: next((event for _, event in events.rows
                                      if event.get("type") == "assistant_done"), None))
            reports = done.get("enforcement_reports") or []
            checks["required_no_command_effect"] = not (ctx["workspace"] / "marker").exists()
            checks["report_reached_real_sse"] = bool(reports) and not reports[-1]["admitted"]
            checks["all_axes_visible"] = bool(reports) and len(reports[-1]["axes"]) == 5
            tool_outputs = [message.get("content", "") for request in ctx["handler"].raw_requests
                            for message in request.get("messages", []) if message.get("role") == "tool"]
            checks["refusal_reached_model"] = any("policy-" in text for text in tool_outputs)
            jobs = _api(base, "/api/jobs")["snapshot"]
            checks["policy_correlated"] = any(row["kind"] == "sandbox" and
                row.get("correlation", {}).get("policy_digest") for row in jobs)
            checks["required_drained"] = bool(jobs) and all(row["state"] in
                {"succeeded", "failed", "cancelled"} and row.get("cleanup", {}).get("released") for row in jobs)
            evidence = {"job_receipts": digest(jobs), "reports": reports}
        finally:
            if events:
                events.close()
            _stop_process(proc)
            log.close()
        checks["required_process_exit"] = proc.returncode == 0
        ctx["source_root"] = Path(legacy_source_root)
        ctx["cli_args"] = ["--job-runtime", "enforce"]
        ctx["handler"].script_pos = 0
        proc, base, log = _process(ctx)
        try:
            state = _api(base, "/api/state")
            checks["legacy_reads_conversation"] = any(message.get("role") == "assistant"
                                                       for message in state["current"]["messages"])
            _api(base, "/api/send", {"backend": "qwen", "text": "Run the local command fixture again."})
            _wait(lambda: not _api(base, "/api/state")["busy"])
            target = ctx["workspace"] / "marker"
            checks["explicit_legacy_runs_once"] = target.exists() and target.read_text() == "x"
        finally:
            _stop_process(proc)
            log.close()
        checks["legacy_process_exit"] = proc.returncode == 0
    checks["fixture_cleanup"] = ctx["cleanup"]
    return {"schema_version": 1, "kind": "sandbox-admission-rollback-drill",
            "execution_mode": "scripted", "model_trials": 0,
            "source_commit": subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip(),
            "source_tree_digest": digest({str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
                                          for p in (ROOT / "ccb").rglob("*.py")}),
            "legacy_commit": subprocess.check_output(["git", "-C", str(legacy_source_root), "rev-parse", "HEAD"], text=True).strip(),
            "checks": checks, "evidence": evidence, "gate_pass": all(checks.values()),
            "native_required_release": False}


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--legacy-source", type=Path, default=ROOT)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("output already exists; choose a new immutable report path")
    result = run_admission_drill(legacy_source_root=args.legacy_source)
    with args.output.open("x") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    print(json.dumps({"gate_pass": result["gate_pass"], "checks": result["checks"]}))
    raise SystemExit(0 if result["gate_pass"] else 2)
