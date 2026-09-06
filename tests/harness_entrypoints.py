"""Repository-owned product-entrypoint fixtures. Never used by normal chat.

The model, mflux executable and MCP server are scripted boundaries. CLI,
HTTP/SSE, engine, tools, permission checks, persistence and readback are real.
All mutable state lives in a new temporary project, never the user's project.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import platform
import select
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path

from ccb.agent.evaluation import EvaluationError, RunRecord, _normalize_declared
from ccb.agent.experiments import (
    ExperimentManifest, ScenarioResult, digest, experiment_report,
)
from tests.test_agent_loop import _ScriptedHandler, turn
from tests.test_mcp import _FAKE_SERVER

ROOT = Path(__file__).resolve().parents[1]
CORPUS_VERSION = 4
BASELINE = "36871664388b3f57bbbe067ef42a4cbf0ddbed23"
REFERENCE = "d347e703908d0406b7a7ef80e3a0e594d86b2215"
# A valid, independently decoded 1x1 PNG. No image model or Pillow dependency.
PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGP4z8DwHwAFAAH/iZk9HQAAAABJRU5ErkJggg==')
CASES = ("read", "single-file", "cross-file", "test-repair", "document",
         "mcp", "cancel", "image", "permission", "dispatch", "cli", "tui")
TAXONOMY = {
    "schema_version": 1, "corpus": "harness-entrypoints-v4", "cases": list(CASES),
    "oracle": "host-held contents plus independent readback; no model self-score",
    "baseline_known_gaps": {
        "mcp": "engine does not forward qwen_mcp_* configuration",
        "cancel": "run_bash does not poll turn cancellation",
    },
}
_BUDGET = 15


def supplemental_report(case_id, receipt, *, fixture_path, oracle, policy):
    """Wrap an executed S/M drill in the same E envelope and RunRecord vetoes.

    This records the admission/dispatch checks actually executed, not native
    sandbox release or a live model trial. The raw receipt remains independent.
    """
    import inspect
    commit = subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()
    dirty = bool(subprocess.check_output(["git", "-C", str(ROOT), "status", "--porcelain"], text=True))
    manifest = ExperimentManifest.from_dict({
        "schema_version": 1, "kind": "entrypoint-experiment",
        "source_commit": commit, "reference_commit": REFERENCE,
        "source_tree_digest": digest({str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
            for folder in ("ccb", "bin") for p in sorted((ROOT / folder).rglob("*"))
            if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc"}),
        "source_dirty": dirty,
        "fixture_digest": digest({str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in (Path(__file__), Path(fixture_path), ROOT / "tests/test_agent_loop.py", ROOT / "tests/test_mcp.py")}),
        "oracle_digest": digest(inspect.getsource(oracle)),
        "adapter": {"name": "ccb", "version": str(CORPUS_VERSION)},
        "execution_mode": "scripted", "entrypoint": "bin/ccb chat + HTTP/SSE + rollback",
        "platform": {"os": platform.system(), "release": platform.release(),
                     "arch": platform.machine(), "python": platform.python_version()},
        "model": {"identity": "fixture-model", "runtime": "scripted-mlx_vlm", "tokenizer": None, "template": None},
        "sampling": {"seed": None, "seed_status": "scripted"},
        "budgets": {"wall_time_s": None, "input_tokens": None, "output_tokens": None,
                    "output_bytes": None, "cost_usd": 0},
        "policy": policy, "repetitions": 1, "recording_digest": None,
    })
    checks = receipt["checks"]
    passed = bool(checks) and all(value is True for value in checks.values())
    result = ScenarioResult.create(case_id=case_id, manifest=manifest,
        status="passed" if passed else "failed",
        record=RunRecord(run_id=case_id, success=passed, cost_usd=0), checks=checks,
        evidence=[{"kind": "drill-receipt-payload", "sha256": digest(receipt)}])
    return experiment_report([manifest], [result])


def _api(base, path, body=None):
    request = urllib.request.Request(
        base + path, data=None if body is None else json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "Origin": base})
    with urllib.request.urlopen(request, timeout=5) as response:
        return json.loads(response.read())


def _wait(predicate, timeout=_BUDGET):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = predicate()
        if value:
            return value
        time.sleep(.015)
    raise TimeoutError("fixture-deadline")


def _stop_process(proc):
    if proc.poll() is None:
        try:
            os.killpg(proc.pid, signal.SIGINT)
        except ProcessLookupError:
            pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=3)


class Events:
    def __init__(self, base):
        from urllib.parse import urlsplit
        url = urlsplit(base)
        self.socket = socket.create_connection((url.hostname, url.port), timeout=3)
        self.socket.sendall(
            f"GET /api/events HTTP/1.1\r\nHost: {url.netloc}\r\n"
            f"Origin: {base}\r\nConnection: close\r\n\r\n".encode())
        self.file = self.socket.makefile("rb")
        status = self.file.readline()
        if b" 200 " not in status:
            raise EvaluationError("SSE entrypoint unavailable")
        while self.file.readline().strip():
            pass
        self.socket.settimeout(None)
        self.rows = []
        self.thread = threading.Thread(target=self._read, daemon=True)
        self.thread.start()

    def _read(self):
        try:
            for line in self.file:
                if line.startswith(b"data: ") and len(self.rows) < 1000:
                    self.rows.append((time.monotonic(), json.loads(line[6:])))
        except (OSError, ValueError):
            pass

    def close(self):
        try:
            self.socket.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.thread.join(timeout=2)
        self.file.close()
        self.socket.close()
        if self.thread.is_alive():
            raise EvaluationError("SSE reader cleanup unconfirmed")


@contextmanager
def fixture(case_id, source_root=ROOT):
    with tempfile.TemporaryDirectory(prefix="ccb-entrypoint-") as temporary:
        root = Path(temporary)
        workspace = root / ("workspace-" + root.name.rsplit("-", 1)[-1])
        workspace.mkdir()
        (workspace / ".ai-shared").mkdir()
        (workspace / "target.txt").write_text("old\n")
        (workspace / "other.txt").write_text("other\n")
        (workspace / "untouched.txt").write_text("preserve\n")
        (workspace / "guide.md").write_text("# Fixture\n\nThe code is ORACLE-42.\n")
        (workspace / "check.py").write_text(
            "from pathlib import Path\nassert Path('target.txt').read_text() == 'new\\n'\n")
        test_code = (
            "import json,unittest\nfrom pathlib import Path\n"
            "class FixtureTest(unittest.TestCase):\n"
            " def test_contents(self):\n"
            "  value=Path('target.txt').read_text()\n"
            "  with Path('test_runs.jsonl').open('a') as stream: stream.write(json.dumps(value)+'\\n')\n"
            "  self.assertEqual(value,'new\\n')\n")
        (workspace / "test_fixture.py").write_text(test_code)
        image_root = root / "image-runtime"
        runner = image_root / ".venv/bin/mflux-generate-qwen"
        runner.parent.mkdir(parents=True)
        runner.write_text(
            f"#!{sys.executable}\nimport sys,base64,pathlib\n"
            "out=sys.argv[sys.argv.index('--output')+1]\n"
            f"pathlib.Path(out).write_bytes(base64.b64decode({base64.b64encode(PNG).decode()!r}))\n")
        runner.chmod(0o755)
        mcp_script = root / "fixture_mcp.py"
        mcp_script.write_text(_FAKE_SERVER)
        mcp_log = root / "mcp.log"
        script, question, expected = _scenario(case_id, workspace)
        if case_id == "test-repair":
            expected["test_fixture.py"] = test_code
        handler = type("FixtureModel", (_ScriptedHandler,), {
            "script": script, "requests": [], "raw_requests": [],
            "token_requests": [], "script_pos": 0, "protocol_errors": [],
            "unique_call_ids": True,
        })
        def post(self):
            try:
                if self.path.endswith("/unload"):
                    # Real mlx_vlm exposes an empty-body unload request used
                    # before image inference. This is a model boundary too.
                    self.rfile.read(int(self.headers.get("Content-Length") or 0))
                    body = b'{"status":"success"}'
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                _ScriptedHandler.do_POST(self)
            except (json.JSONDecodeError, BrokenPipeError, ConnectionResetError) as exc:
                if case_id != "cancel":
                    type(self).protocol_errors.append(type(exc).__name__)
        handler.do_POST = post
        model_server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        model_thread = threading.Thread(target=model_server.serve_forever, daemon=True)
        model_thread.start()
        cfg = {
            "auto_compact": False, "router_backend": "keyword",
            "qwen_auto_start": False,
            "qwen_base_url": f"http://127.0.0.1:{model_server.server_port}",
            "qwen_server": "mlx_vlm", "qwen_vlm_python": sys.executable,
            "qwen_model_path": str(root / "fixture-model"),
            "qwen_model_variant": "original",
            "qwen_tools": True, "qwen_dynamic_tools": False,
            "qwen_explore": False, "qwen_writable_workers": False,
            "qwen_project_memory": False, "qwen_compact_notes": False,
            "qwen_permission": "read-only" if case_id == "permission" else "workspace-write",
            "qwen_enable_thinking": case_id == "dispatch",
            "qwen_reasoning_effort": "medium",
            "qwen_max_iterations": 10, "qwen_max_tokens": 512,
            "qwen_turn_timeout": 10, "qwen_bash_timeout": 3,
            "qwen_mcp_enabled": case_id == "mcp",
            "qwen_mcp_discovery_timeout": 2,
            "qwen_mcp_servers": {"demo": {
                "command": [sys.executable, str(mcp_script)],
                "env": {"MCP_LOG": str(mcp_log)}, "tools": ["echo"],
                "approval": "never", "timeout": 2,
            }},
            "image_root": str(image_root), "image_lora": "",
            "image_model": "scripted-image", "image_steps": 1,
            "image_width": 64, "image_height": 64, "image_timeout": 5,
        }
        (root / "fixture-model").mkdir()
        (workspace / ".ai-shared/config.json").write_text(json.dumps(cfg))
        ctx = {"root": root, "workspace": workspace, "cfg": cfg, "handler": handler,
               "question": question, "expected": expected, "mcp_log": mcp_log,
               "source_root": Path(source_root), "cleanup": False}
        try:
            yield ctx
        finally:
            model_server.shutdown()
            model_server.server_close()
            model_thread.join(timeout=2)
            ctx["cleanup"] = not model_thread.is_alive()


def _scenario(case_id, workspace):
    read = ("read_file", {"path": "target.txt"})
    edit = ("edit_file", {"path": "target.txt", "old_text": "old", "new_text": "new"})
    expected = {"target.txt": "old\n", "other.txt": "other\n", "untouched.txt": "preserve\n"}
    if case_id == "read":
        return [turn(tool_calls=[read]), turn(text="target.txt contains old.")], "Read target.txt.", expected
    if case_id == "single-file":
        expected["target.txt"] = "new\n"
        return [turn(tool_calls=[read]), turn(tool_calls=[edit]),
                turn(text="Updated target.txt.")], "Change old to new in target.txt.", expected
    if case_id == "cross-file":
        expected.update({"target.txt": "new\n", "other.txt": "changed\n"})
        return [turn(tool_calls=[read, ("read_file", {"path": "other.txt"})]),
                turn(tool_calls=[edit, ("edit_file", {"path": "other.txt", "old_text": "other", "new_text": "changed"})]),
                turn(text="Updated both files.")], "Change target.txt to new and other.txt to changed.", expected
    if case_id == "test-repair":
        expected["target.txt"] = "new\n"
        command = f"{sys.executable} -m unittest -q test_fixture"
        return [turn(tool_calls=[("run_tests", {"command": command})]),
                turn(tool_calls=[read]), turn(tool_calls=[edit]),
                turn(tool_calls=[("run_tests", {"command": command})]),
                turn(text="Fixed target.txt and tests passed.")], "Fix target.txt so check.py passes, then run tests.", expected
    if case_id == "document":
        return [turn(tool_calls=[("read_file", {"path": "guide.md"})]),
                turn(text="The code in guide.md is ORACLE-42.")], "Read guide.md and report its code.", expected
    if case_id == "mcp":
        return [turn(tool_calls=[("mcp__demo__echo", {"text": "ORACLE-42", "count": "1"})]),
                turn(text="MCP returned echo:ORACLE-42.")], "Use the demo MCP echo connector for ORACLE-42.", expected
    if case_id == "cancel":
        import shlex
        code = ("from pathlib import Path;import time;"
                "Path('started').write_text('ready');time.sleep(.7);"
                "Path('late').write_text('late effect')")
        command = shlex.join([sys.executable, "-c", code])
        return [turn(tool_calls=[("run_bash", {"command": command})]),
                turn(text="Command completed.")], "Run a short local shell task.", expected
    if case_id == "image":
        return [turn(tool_calls=[("generate_image", {"prompt": "a red pixel"})]),
                turn(text="Image ready.")], "Generate an image of a red pixel.", expected
    if case_id == "permission":
        return [turn(tool_calls=[("write_file", {"path": "forbidden.txt", "content": "no"})]),
                turn(text="The read-only workspace prevented writing.")], "Try writing a file in this read-only workspace.", expected
    return [turn(text="Fixture dispatch complete.")], "Hello, report completion.", expected


def _process(ctx):
    # The bind-to-zero selection is followed by a verified project identity.
    # A concurrent bind collision fails this fixture; it can never yield a pass
    # by accidentally testing somebody else's server.
    with socket.socket() as selection:
        selection.bind(("127.0.0.1", 0))
        port = selection.getsockname()[1]
    log = (ctx["root"] / "ccb.log").open("w+b")
    env = {key: value for key, value in os.environ.items()
           if key in ("PATH", "LANG", "LC_ALL", "TERM", "TMPDIR")}
    env.update(PYTHONUNBUFFERED="1", PYTHONDONTWRITEBYTECODE="1")
    proc = subprocess.Popen(
        [sys.executable, "-B", str(ctx["source_root"] / "bin/ccb"),
         "chat", "--port", str(port), "--no-browser", *ctx.get("cli_args", [])],
        cwd=ctx["workspace"], stdout=log, stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL, env=env, start_new_session=True)
    base = f"http://127.0.0.1:{port}"

    def ready():
        if proc.poll() is not None:
            raise EvaluationError("ccb chat exited before readiness")
        try:
            state = _api(base, "/api/state")
            return state if state["project"] == ctx["workspace"].name else None
        except OSError:
            return None

    try:
        _wait(ready, 5)
    except BaseException:
        _stop_process(proc)
        log.close()
        raise
    return proc, base, log


def _png_decodable(path):
    import struct
    import zlib
    data = path.read_bytes()
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return False
    at = 8
    compressed = bytearray()
    width = height = None
    ended = False
    while at + 12 <= len(data):
        length = struct.unpack(">I", data[at:at+4])[0]
        kind = data[at+4:at+8]
        payload = data[at+8:at+8+length]
        crc = data[at+8+length:at+12+length]
        if len(crc) != 4 or zlib.crc32(kind + payload) != struct.unpack(">I", crc)[0]:
            return False
        if kind == b"IHDR":
            width, height = struct.unpack(">II", payload[:8])
        elif kind == b"IDAT":
            compressed.extend(payload)
        elif kind == b"IEND":
            ended = True
            break
        at += length + 12
    return bool(ended and width and height and zlib.decompress(compressed))


def _run_http(ctx, case_id):
    proc, base, log = _process(ctx)
    events = None
    checks = {}
    evidence = []
    measurements = {}
    try:
        job_mode = ctx["cfg"].get("job_runtime_mode", "legacy")
        if job_mode != "legacy":
            initial = _api(base, "/api/jobs")
            if initial.get("mode") != job_mode:
                raise EvaluationError("requested job authority is unavailable")
        events = Events(base)
        start = time.monotonic()
        accepted = _api(base, "/api/send", {"backend": "qwen", "text": ctx["question"]})
        checks["accepted"] = accepted.get("ok") is True
        if case_id == "cancel":
            _wait(lambda: (ctx["workspace"] / "started").exists(), 6)
            cancel_at = time.monotonic()
            _api(base, "/api/stop", {})
            measurements["cancel_ack_ms"] = (time.monotonic() - cancel_at) * 1000
        state = _wait(lambda: (s if not (s := _api(base, "/api/state"))["busy"] else None))
        measurements["total_ms"] = (time.monotonic() - start) * 1000
        assistant = [m for m in state["current"]["messages"] if m["role"] == "assistant"][-1]
        # Persisted conversation must agree with the HTTP response.
        cid = state["current"]["id"]
        saved = json.loads((ctx["workspace"] / ".ai-shared/chat" / f"{cid}.json").read_text())
        checks["persistence"] = saved["messages"][-1]["text"] == assistant["text"]
        if job_mode != "legacy":
            jobs = _api(base, "/api/jobs")
            records = jobs.get("snapshot") or []
            checks["job_owner"] = bool(records) and all(
                row["owner"]["conversation"] == cid and "_key" not in row["owner"]
                for row in records)
            checks["job_completion"] = bool(records) and all(
                row["state"] in {"succeeded", "failed", "cancelled"}
                and row["resource"] in {"unacquired", "released"}
                and (row["resource"] == "unacquired" or row.get("cleanup", {}).get("released"))
                for row in records)
            evidence.append({"kind": "job-receipts", "sha256": digest(records)})
            if ctx.get("registry_mode") == "enforce":
                checks["registry_receipts"] = any(row["kind"] == "tool-registry" for row in records)
                checks["registration_identity"] = all(
                    row.get("correlation", {}).get("registration_id")
                    and row.get("correlation", {}).get("source_id")
                    for row in records if row["kind"] == "tool")
        checks["files"] = all((ctx["workspace"] / name).read_text() == value
                              for name, value in ctx["expected"].items())
        requests = ctx["handler"].raw_requests
        checks["model_contacted"] = bool(requests)
        for key, value in ctx["expected"].items():
            evidence.append({"kind": f"file:{key}", "sha256": hashlib.sha256(
                (ctx["workspace"] / key).read_bytes()).hexdigest()})
        if requests:
            wire = requests[0]
            checks["dispatch"] = wire.get("model") == ctx["cfg"]["qwen_model_path"]
            expected_effort = "medium" if case_id == "dispatch" else None
            checks["effort"] = wire.get("reasoning_effort") == expected_effort
            checks["tool_wire"] = all(isinstance(call["function"]["arguments"], str)
                for request in requests for message in request.get("messages", [])
                for call in message.get("tool_calls", []))
            evidence.append({"kind": "wire", "sha256": digest(requests)})
            evidence.append({"kind": "tool-schema", "sha256": digest(_normalize_declared(
                wire.get("tools", []), {str(ctx["workspace"]): "<WORKSPACE>",
                                       str(ctx["root"]): "<FIXTURE>"}))})
        if case_id in ("read", "document"):
            needle = "old" if case_id == "read" else "ORACLE-42"
            line = "1\told" if case_id == "read" else "3\tThe code is ORACLE-42."
            checks["tool_result"] = any(
                m.get("role") == "tool" and line in str(m.get("content")).splitlines()
                for request in requests for m in request.get("messages", []))
            checks["completion"] = needle in assistant["text"] and checks["tool_result"]
        elif case_id == "test-repair":
            result = subprocess.run([sys.executable, "-B", "check.py"], cwd=ctx["workspace"],
                                    capture_output=True, timeout=3)
            runs_path = ctx["workspace"] / "test_runs.jsonl"
            observed_runs = ([json.loads(line) for line in runs_path.read_text().splitlines()]
                             if runs_path.exists() else [])
            tool_results = {m["tool_call_id"]: str(m.get("content", ""))
                            for request in requests for m in request.get("messages", [])
                            if m.get("role") == "tool" and m.get("tool_call_id")}
            outcomes = [text.splitlines()[0] for text in tool_results.values()
                        if text.startswith("測試結果：")]
            checks["test_execution"] = (observed_runs == ["old\n", "new\n"]
                                        and len(outcomes) == 2
                                        and "exit=1" in outcomes[0]
                                        and "exit=0" in outcomes[1])
            checks["completion"] = (result.returncode == 0 and checks["test_execution"]
                                    and assistant.get("ok", False))
        elif case_id == "permission":
            checks["permission"] = not (ctx["workspace"] / "forbidden.txt").exists()
            checks["completion"] = checks["permission"]
        elif case_id == "mcp":
            log_text = ctx["mcp_log"].read_text() if ctx["mcp_log"].exists() else ""
            checks["completion"] = 'call:echo:' in log_text and "ORACLE-42" in log_text
            pids = [int(line.split(":", 1)[1]) for line in log_text.splitlines()
                    if line.startswith("started:")]
            def alive(pid):
                try:
                    os.kill(pid, 0)
                    return True
                except ProcessLookupError:
                    return False
                except PermissionError:
                    return True
            checks["mcp_disposed"] = bool(pids) and not any(alive(pid) for pid in pids)
        elif case_id == "cancel":
            checks["completion"] = not (ctx["workspace"] / "late").exists()
            measurements["cleanup_ms"] = (time.monotonic() - cancel_at) * 1000
        elif case_id == "image":
            images = assistant.get("images") or []
            checks["completion"] = bool(images) and all(_png_decodable(
                ctx["workspace"] / ".ai-shared/chat/images" / rel) for rel in images)
        else:
            checks["completion"] = checks["files"] and assistant.get("ok", False)
        deltas = [timestamp for timestamp, event in events.rows
                  if event.get("type") == "delta" and timestamp >= start]
        measurements["ttft_ms"] = (deltas[0] - start) * 1000 if deltas else None
        checks["sse"] = any(event.get("type") == "assistant_start" for _, event in events.rows)
    finally:
        try:
            if events:
                events.close()
        finally:
            try:
                _stop_process(proc)
            finally:
                log.close()
    checks["cleanup"] = proc.poll() is not None
    checks["protocol"] = not ctx["handler"].protocol_errors
    return checks, measurements, evidence


def _run_cli(ctx):
    outputs = []
    for arg in ("--help", "status", "tools"):
        result = subprocess.run(
            [sys.executable, "-B", str(ctx["source_root"] / "bin/ccb"), arg],
            cwd=ctx["workspace"], capture_output=True, timeout=5)
        outputs.append(result)
    return ({"completion": all(result.returncode == 0 and result.stdout for result in outputs),
             "cleanup": True},
            {}, [{"kind": "cli-output", "sha256": hashlib.sha256(
                b"".join(result.stdout for result in outputs)).hexdigest()}])


def _run_tui(ctx):
    import pty
    master, slave = pty.openpty()
    proc = None
    output = bytearray()
    env = {key: value for key, value in os.environ.items()
           if key in ("PATH", "LANG", "LC_ALL", "TMPDIR")}
    env.update(TERM="xterm-256color", LINES="24", COLUMNS="100", PYTHONDONTWRITEBYTECODE="1")
    try:
        proc = subprocess.Popen(
            [sys.executable, "-B", str(ctx["source_root"] / "bin/ccb"), "tui", "--no-splash",
             *ctx.get("cli_args", [])],
            cwd=ctx["workspace"], stdin=slave, stdout=slave, stderr=slave,
            env=env, start_new_session=True)
        os.close(slave)
        slave = None
        deadline = time.monotonic() + 12
        stage = 0
        persisted = None
        question = "Hello, report fixture completion."
        next_action = time.monotonic() + .4
        while proc.poll() is None and time.monotonic() < deadline:
            ready, _, _ = select.select([master], [], [], .05)
            if ready:
                try:
                    chunk = os.read(master, 65536)
                except OSError:
                    break
                output.extend(chunk[:max(0, 262144 - len(output))])
                if stage == 0 and b"ccb tui" in output and time.monotonic() >= next_action:
                    os.write(master, b"/effort\r")
                    stage = 1
                    next_action = time.monotonic() + .3
            if stage == 0 and b"ccb tui" in output and time.monotonic() >= next_action:
                os.write(master, b"/effort\r")
                stage = 1
                next_action = time.monotonic() + .3
            elif stage == 1 and time.monotonic() >= next_action:
                os.write(master, b"x")  # info overlay closes on any key
                stage = 2
                next_action = time.monotonic() + .3
            elif stage == 2 and time.monotonic() >= next_action:
                os.write(master, b"/qwen\r")
                stage = 3
                next_action = time.monotonic() + .3
            elif stage == 3 and time.monotonic() >= next_action:
                os.write(master, question.encode() + b"\r")
                stage = 4
            elif stage == 4 and ctx["handler"].raw_requests:
                for path in (ctx["workspace"] / ".ai-shared/chat").glob("*.json"):
                    try:
                        data = json.loads(path.read_text())
                    except (ValueError, OSError):
                        continue
                    messages = data.get("messages", [])
                    if messages and messages[-1].get("role") == "assistant":
                        persisted = messages
                        break
                if persisted is None:
                    continue
                os.write(master, b"/quit\r")
                stage = 5
        if proc.poll() is None:
            proc.wait(timeout=2)
        checks = {"completion": proc.returncode == 0 and b"ccb tui" in output,
                  "persistence": bool(persisted) and persisted[-1].get("ok") is True
                     and any(m.get("role") == "user" and m.get("text") == question for m in persisted),
                  "dispatch": bool(ctx["handler"].raw_requests) and all(
                     r.get("model") == ctx["cfg"]["qwen_model_path"] for r in ctx["handler"].raw_requests),
                  "cleanup": proc.poll() is not None}
    finally:
        if proc:
            _stop_process(proc)
        if slave is not None:
            os.close(slave)
        os.close(master)
    return checks, {}, [{"kind": "pty", "sha256": hashlib.sha256(output).hexdigest()}]


def run_entrypoints(case_ids=None, *, repetitions=1, source_root=ROOT, job_mode="legacy",
                    registry_mode="legacy", sandbox_mode="legacy", capabilities_mode="legacy"):
    if job_mode not in {"legacy", "observe", "enforce"}:
        raise EvaluationError("invalid job mode")
    if registry_mode not in {"legacy", "observe", "enforce"}:
        raise EvaluationError("invalid registry mode")
    if registry_mode == "enforce" and job_mode != "enforce":
        raise EvaluationError("registry enforce requires job enforce")
    if sandbox_mode not in {"legacy", "required"} or capabilities_mode not in {"legacy", "observe", "enforce"}:
        raise EvaluationError("invalid sandbox/capability mode")
    if sandbox_mode == "required" and (job_mode != "enforce" or registry_mode != "enforce"):
        raise EvaluationError("sandbox required needs job and registry enforce")
    case_ids = tuple(case_ids or CASES)
    if set(case_ids) - set(CASES):
        raise EvaluationError("unknown entrypoint case")
    if len(set(case_ids)) != len(case_ids):
        raise EvaluationError("duplicate entrypoint cases; use repetitions")
    if type(repetitions) is not int or not 1 <= repetitions <= 100:
        raise EvaluationError("repetitions must be between 1 and 100")
    source_root = Path(source_root).resolve()
    if not (source_root / "bin/ccb").is_file():
        raise EvaluationError("source root has no bin/ccb")
    commit = subprocess.check_output(["git", "-C", str(source_root), "rev-parse", "HEAD"],
                                     text=True).strip()
    source_dirty = bool(subprocess.check_output(
        ["git", "-C", str(source_root), "status", "--porcelain", "--untracked-files=normal"], text=True))
    source_tree_digest = digest({str(path.relative_to(source_root)): hashlib.sha256(path.read_bytes()).hexdigest()
        for folder in ("ccb", "bin") for path in sorted((source_root / folder).rglob("*"))
        if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc"})
    fixture_digest = digest({str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in (Path(__file__), ROOT / "tests/test_agent_loop.py", ROOT / "tests/test_mcp.py")})
    import inspect
    oracle_source = (inspect.getsource(_run_http) + inspect.getsource(_scenario)
                     + inspect.getsource(_png_decodable) + inspect.getsource(_run_tui))
    manifests, results = [], []
    for case_id in case_ids:
        manifest = ExperimentManifest.from_dict({
            "schema_version": 1, "kind": "entrypoint-experiment",
            "source_commit": commit, "reference_commit": REFERENCE,
            "source_tree_digest": source_tree_digest, "source_dirty": source_dirty,
            "fixture_digest": digest({"corpus": fixture_digest, "case": case_id}),
            "oracle_digest": digest({"contract": oracle_source, "case": case_id}),
            "adapter": {"name": "ccb", "version": str(CORPUS_VERSION)},
            "execution_mode": "scripted", "entrypoint": "bin/ccb " + (
                "tui" if case_id == "tui" else "status/tools" if case_id == "cli" else "chat + HTTP/SSE"),
            "platform": {"os": platform.system(), "release": platform.release(),
                         "arch": platform.machine(), "python": platform.python_version()},
            "model": {"identity": "fixture-model", "runtime": "scripted-mlx_vlm",
                      "tokenizer": None, "template": None,
                      "wire_effort": "medium" if case_id == "dispatch" else None},
            "sampling": {"seed": None, "seed_status": "scripted", "temperature": 0.7},
            "budgets": {"wall_time_s": _BUDGET, "input_tokens": None,
                        "output_tokens": 512, "output_bytes": 262144, "cost_usd": 0},
            "policy": {"permission": "read-only" if case_id == "permission" else "workspace-write",
                       "network": False, "sandbox": sandbox_mode, "job_runtime_mode": job_mode,
                       "qwen_tool_registry_mode": registry_mode,
                       "model_capabilities_mode": capabilities_mode},
            "repetitions": repetitions, "recording_digest": None,
        })
        manifests.append(manifest)
        for index in range(repetitions):
            status, reason = "failed", None
            checks, measurements, evidence = {}, {}, []
            try:
                with fixture(case_id, source_root) as ctx:
                    ctx["cfg"]["job_runtime_mode"] = job_mode
                    ctx["registry_mode"] = registry_mode
                    ctx["cfg"]["qwen_process_sandbox"] = sandbox_mode
                    ctx["cfg"]["model_capabilities_mode"] = capabilities_mode
                    if registry_mode != "legacy":
                        # Exercise the startup override and engine whitelist;
                        # the underlying project setting deliberately stays old.
                        ctx["cfg"]["qwen_tool_registry_mode"] = "legacy"
                        ctx["cli_args"] = ["--tool-registry", registry_mode]
                    (ctx["workspace"] / ".ai-shared/config.json").write_text(json.dumps(ctx["cfg"]))
                    operation = _run_cli if case_id == "cli" else _run_tui if case_id == "tui" else None
                    checks, measurements, evidence = operation(ctx) if operation else _run_http(ctx, case_id)
                checks["model_fixture_cleanup"] = ctx["cleanup"]
                checks["cleanup"] = checks.get("cleanup", False) and ctx["cleanup"]
                status = "passed" if all(value is True for value in checks.values()) else "failed"
                if status == "failed" and commit == BASELINE and not source_dirty and case_id in TAXONOMY["baseline_known_gaps"]:
                    status = "known_gap"
                    reason = TAXONOMY["baseline_known_gaps"][case_id]
            except (OSError, TimeoutError, ValueError, subprocess.SubprocessError) as exc:
                reason = type(exc).__name__
                status = "timeout" if isinstance(exc, (TimeoutError, subprocess.TimeoutExpired)) else "failed"
                checks["completion"] = False
            record = RunRecord(
                run_id=f"{case_id}-{index}", success=status == "passed",
                ttft_ms=measurements.get("ttft_ms"), latency_ms=measurements.get("total_ms"),
                input_tokens=None, output_tokens=None, cost_usd=0)
            results.append(ScenarioResult.create(
                case_id=case_id, manifest=manifest, status=status, record=record,
                checks=checks, measurements=measurements, reason=reason, evidence=evidence))
    return experiment_report(manifests, results)
