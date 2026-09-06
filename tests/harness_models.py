"""Supplemental model/variant oracle using the existing E product fixture.

No inference: the real bin/ccb, HTTP UI and tokenizer interfaces talk only to
local scripted fixtures. --serve supports a real browser QA pass on that app.
"""
import argparse
import json
import time
from contextlib import contextmanager
from pathlib import Path

from ccb.agent.experiments import digest
from ccb.config import MODEL_VARIANTS, VARIANT_LIMIT_KEYS, variant_settings
from tests.harness_entrypoints import (ROOT, Events, _api, _process, _stop_process,
                                       _wait, fixture, supplemental_report)


@contextmanager
def model_fixture(mode="enforce"):
    with fixture("dispatch") as ctx:
        cfg = ctx["cfg"]
        cfg.update(job_runtime_mode="enforce", model_capabilities_mode=mode,
                   qwen_exact_tokens=False, qwen_tools=False,
                   qwen_enable_thinking=True, qwen_reasoning_effort="medium")
        models = [{"backend":b,"model":"limited-fixture","efforts":["","low"]}
                  for b in ("claude","codex")]
        for variant,key in MODEL_VARIANTS.items():
            path = ctx["root"] / ("weights-" + variant)
            path.mkdir()
            cfg[key] = str(path)
            models.append({"backend":"qwen","model":str(path),"variant":variant,
                "runtime":"mlx_vlm","efforts":["low","medium"],"tools":True,
                "image_input":True,"source":"scripted interface fixture"})
        metadata = ctx["root"] / "model-capabilities.json"
        metadata.write_text(json.dumps({"schema_version":1,"models":models}))
        cfg["model_capability_metadata"] = str(metadata)
        (ctx["workspace"] / ".ai-shared/config.json").write_text(json.dumps(cfg))
        ctx["cli_args"] = ["--job-runtime","enforce","--tool-registry","enforce",
                           "--model-capabilities",mode]
        yield ctx


def wire_receipts(ctx):
    rows = []
    for request in ctx["handler"].raw_requests:
        row = {"model":Path(request.get("model", "")).name,
               "thinking":request.get("enable_thinking"),
               "effort":request.get("reasoning_effort"),
               "max_tokens":request.get("max_tokens"),"digest":digest(request)}
        rows.append(row)
    return rows


def run_model_drill(legacy_source=ROOT, mode="enforce"):
    checks, variants, observations = {}, [], []
    with model_fixture(mode) as ctx:
        proc,base,log = _process(ctx)
        events = Events(base)
        try:
            for variant in ("flash_next","flash_next_reap","original","mlx_6bit","mlx_8bit"):
                setting = _api(base,"/api/settings",{"qwen_model_variant":variant})
                catalog = setting["settings"]["capabilities"]["backends"]["qwen"]
                start = len(ctx["handler"].raw_requests)
                _api(base,"/api/send",{"backend":"qwen","text":"Hello, report fixture completion."})
                state = _wait(lambda: (s if not (s := _api(base,"/api/state"))["busy"] else None))
                assistant = state["current"]["messages"][-1]
                requests = ctx["handler"].raw_requests[start:]
                disk = json.loads((ctx["workspace"] / ".ai-shared/config.json").read_text())
                rows = {"variant":variant,"requests":len(requests),
                        "revision":catalog["revision"],
                        "ok":assistant.get("ok") is True,
                        "wire_identity":bool(requests) and all(r["model"]==ctx["cfg"][MODEL_VARIANTS[variant]] for r in requests),
                        "effort":bool(requests) and all(r.get("reasoning_effort")==("medium" if r.get("enable_thinking") else None) for r in requests),
                        "budgets":all(disk[key]==value for key,value in variant_settings(variant).items())}
                variants.append(rows)
            completed = [e for e in [row for _,row in list(events.rows)] if e.get("type")=="assistant_done"]
            checks["five_variants"] = len(variants)==5 and all(all(row[key] for key in ("ok","wire_identity","effort","budgets")) for row in variants)
            checks["frozen_revisions"] = len(completed)==5 and [e.get("model_profile",{}).get("revision") for e in completed]==[r["revision"] for r in variants]
            observations = [r for event in completed for r in event.get("profile_diagnostics",[])]
            checks["observed_wire"] = len(observations)>=5 and any(r["phase"]=="chat-http" for r in observations)
            jobs = _api(base,"/api/jobs")["snapshot"]
            checks["released"] = bool(jobs) and all(row["state"] in {"succeeded","failed","cancelled"} and row["resource"] in {"released","unacquired"} for row in jobs)
            checks["known_choice_removed"] = [r["value"] for r in _api(base,"/api/capabilities?backend=codex&model=limited-fixture")["backends"]["codex"]["effort"]["options"]]==(["","low"] if mode=="enforce" else ["","minimal","low","medium","high","xhigh"])
            conv_file = ctx["workspace"] / ".ai-shared/chat" / (state["current"]["id"]+".json")
            original = conv_file.read_bytes()
            _stop_process(proc)
            log.close()
            ctx["source_root"],ctx["cli_args"] = Path(legacy_source),[]
            # Disable the new layer using original keys; old code ignores the
            # still-present capability metadata without a migration.
            disk["model_capabilities_mode"] = "legacy"
            disk["job_runtime_mode"] = "legacy"
            (ctx["workspace"] / ".ai-shared/config.json").write_text(json.dumps(disk))
            old,old_base,old_log = _process(ctx)
            try:
                restored = _api(old_base,"/api/state")
                checks["rollback_read"] = conv_file.read_bytes()==original and restored["current"]["id"]==state["current"]["id"]
                start = len(ctx["handler"].raw_requests)
                _api(old_base,"/api/send",{"backend":"qwen","text":"Continue the fixture."})
                restored = _wait(lambda: (s if not (s := _api(old_base,"/api/state"))["busy"] else None))
                checks["rollback_dispatch"] = restored["current"]["messages"][-1].get("ok") is True and len(ctx["handler"].raw_requests)>start
            finally:
                _stop_process(old)
                old_log.close()
        finally:
            events.close()
            _stop_process(proc)
            log.close()
        wires = wire_receipts(ctx)
    return {"schema_version":1,"execution":"scripted","mode":mode,"checks":checks,
            "variants":variants,"observations":observations,"wire":wires,
            "legacy_source":str(legacy_source),"models_loaded":False}


def serve_fixture(ready, output, stop, timeout=900):
    with model_fixture() as ctx:
        proc,base,log = _process(ctx)
        events = Events(base)
        try:
            ready.write_text(json.dumps({"base":base,"workspace":str(ctx["workspace"]),
                                         "question":ctx["question"]}))
            deadline = time.monotonic()+timeout
            while not stop.exists() and time.monotonic()<deadline and proc.poll() is None:
                time.sleep(.1)
            state = _api(base,"/api/state")
            data = {"schema_version":1,"execution":"scripted-browser","wire":wire_receipts(ctx),
                    "catalog":_api(base,"/api/capabilities"),
                    "completed":[{key:e.get(key) for key in ("ok","model_profile","profile_diagnostics")}
                                 for e in [row for _,row in list(events.rows)] if e.get("type")=="assistant_done"],
                    "assistant_ok":[m.get("ok") for m in state["current"]["messages"] if m["role"]=="assistant"]}
            output.write_text(json.dumps(data,ensure_ascii=False,indent=2)+"\n")
        finally:
            events.close()
            _stop_process(proc)
            log.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--serve",action="store_true")
    parser.add_argument("--ready",type=Path)
    parser.add_argument("--stop",type=Path)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--legacy-source",type=Path,default=ROOT)
    parser.add_argument("--mode",choices=("observe","enforce"),default="enforce")
    parser.add_argument("--experiment-output",type=Path)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("output already exists; preserve previous evidence")
    if args.experiment_output and (args.experiment_output.exists() or args.experiment_output==args.output):
        parser.error("experiment output must be a new independent path")
    if args.serve:
        if not args.ready or not args.stop:
            parser.error("--serve requires --ready and --stop")
        serve_fixture(args.ready,args.output,args.stop)
    else:
        result = run_model_drill(args.legacy_source,args.mode)
        if args.experiment_output:
            report = supplemental_report("model-variants-and-rollback", result,
                fixture_path=Path(__file__), oracle=run_model_drill,
                policy={"job_runtime_mode":"enforce","qwen_tool_registry_mode":"enforce",
                        "model_capabilities_mode":args.mode,"sandbox":"legacy"})
            with args.experiment_output.open("x") as stream:
                stream.write(json.dumps(report,ensure_ascii=False,indent=2)+"\n")
        with args.output.open("x") as stream:
            stream.write(json.dumps(result,ensure_ascii=False,indent=2)+"\n")
        print(json.dumps(result["checks"]))
        raise SystemExit(0 if all(result["checks"].values()) else 1)
