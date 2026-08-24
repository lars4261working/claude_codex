"""server.py API 測試：用假後端跑真 HTTP 伺服器（不呼叫任何真實模型）。"""

import json
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import ccb.chat.engine as engine_mod
import ccb.chat.server as server_mod
from ccb import imagejobs
from ccb.config import Project
from tests.fake_backend import make_fake


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_server(backends: dict) -> tuple[str, "server_mod.ChatServer"]:
    """在 daemon 執行緒啟動 serve()，回傳 (base_url, hub)。"""
    tmp = Path(tempfile.mkdtemp(prefix="ccb-srv-"))
    (tmp / ".ai-shared").mkdir()
    project = Project(tmp)
    port = free_port()
    engine_mod.BACKEND_CLASSES = backends   # 回合邏輯已移到 engine，patch 這裡

    hub_box = {}
    original = server_mod.ChatServer

    def capture(project_):
        hub = original(project_)
        hub_box["hub"] = hub
        return hub

    server_mod.ChatServer = capture
    try:
        threading.Thread(target=server_mod.serve, daemon=True,
                         args=(project, port, False)).start()
        deadline = time.time() + 5
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(
                        f"http://127.0.0.1:{port}/api/state", timeout=1) as res:
                    res.read()
                break
            except OSError:
                time.sleep(0.05)
    finally:
        server_mod.ChatServer = original
    return f"http://127.0.0.1:{port}", hub_box["hub"]


def api(base: str, path: str, body=None, headers=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(base + path, data=data,
                                 headers={"Content-Type": "application/json",
                                          **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=10) as res:
            return json.loads(res.read().decode())
    except urllib.error.HTTPError as exc:
        # 多數測試只要 status code；Python 3.14 若不關 HTTPError 會在
        # suite 尾端才冒 ResourceWarning，難以對應到真正的 request。
        exc.close()
        raise


def wait_idle(base: str, timeout=10):
    deadline = time.time() + timeout
    while time.time() < deadline:
        st = api(base, "/api/state")
        if not st["busy"]:
            return st
        time.sleep(0.05)
    raise TimeoutError


def terminal_snapshot(job_id: str, error: str = "runner failed"):
    now = time.time()
    return imagejobs.ImageJobSnapshot(
        id=job_id, mode="generate", prompt_summary=job_id, source_count=0,
        state=imagejobs.FAILED, queue_position=None, submitted_at=now,
        started_at=now, finished_at=now, updated_at=now, elapsed=0.1,
        step=None, total=None, output=None, error=error,
        cancel_requested=False)


@unittest.skipUnless(shutil.which("node"), "需要 Node.js 執行前端 renderer 回歸")
class FrontendRendererTest(unittest.TestCase):
    """直接執行 index.html 裡的真實 renderer，不複製一份測試實作。"""

    @classmethod
    def setUpClass(cls):
        html = (Path(server_mod.__file__).parent / "static" / "index.html").read_text(
            encoding="utf-8")
        start = html.index("function esc(s) {")
        end = html.index("// ---------------- 訊息渲染", start)
        cls.renderer_source = html[start:end]

    def render(self, value: str) -> str:
        script = (self.renderer_source
                  + "\nconst input = JSON.parse(process.argv[1]);"
                  + "\nprocess.stdout.write(JSON.stringify(renderMarkdown(input)));\n")
        result = subprocess.run(
            [shutil.which("node"), "-e", script, json.dumps(value)],
            check=True, capture_output=True, text=True, timeout=5,
        )
        return json.loads(result.stdout)

    def render_streaming(self, value: str) -> str:
        script = (self.renderer_source
                  + "\nconst input = JSON.parse(process.argv[1]);"
                  + "\nprocess.stdout.write(JSON.stringify(renderMarkdown(input, false)));\n")
        result = subprocess.run(
            [shutil.which("node"), "-e", script, json.dumps(value)],
            check=True, capture_output=True, text=True, timeout=5,
        )
        return json.loads(result.stdout)

    def test_https_source_link_is_clickable_and_isolated(self):
        output = self.render(
            "[S1 Official](https://example.com/a%28b%29?q=x%27y)")
        self.assertIn('<a href="https://example.com/', output)
        self.assertIn('target="_blank"', output)
        self.assertIn('rel="noopener noreferrer nofollow"', output)

    def test_unsafe_links_and_labels_cannot_become_markup(self):
        for value in (
            "[bad](javascript:alert(1))",
            "[bad](data:text/html,boom)",
            "[bad](https://user:pass@example.com/)",
            '[bad](https://example.com/" onmouseover="alert(1))',
        ):
            with self.subTest(value=value):
                output = self.render(value)
                self.assertNotIn("<a ", output)

        label = self.render(
            '[<img src=x onerror=alert(1)>](https://example.com/)')
        self.assertIn("<a ", label)
        self.assertNotIn("<img", label.lower())
        self.assertIn("&lt;img", label.lower())

    def test_code_fence_never_linkifies_source_syntax(self):
        output = self.render("```\n[S1](https://example.com/)\n```")
        self.assertIn("<pre><code>", output)
        self.assertNotIn("<a ", output)

    def test_inline_code_never_linkifies_source_syntax(self):
        output = self.render("`[S1](https://hallucinated.example/)`")
        self.assertIn("<code>", output)
        self.assertIn("https://hallucinated.example/", output)
        self.assertNotIn("<a ", output)

    def test_streaming_source_syntax_is_not_clickable_before_verification(self):
        output = self.render_streaming("[R1](https://candidate.example/)")
        self.assertNotIn("<a ", output)
        self.assertIn("https://candidate.example/", output)


@unittest.skipUnless(shutil.which("node"), "需要 Node.js 執行圖片工作前端回歸")
class FrontendImageJobTest(unittest.TestCase):
    """執行 index.html 的真實 job/shortcut JavaScript，不複製產品邏輯。"""

    @classmethod
    def setUpClass(cls):
        html = (Path(server_mod.__file__).parent / "static" / "index.html").read_text(
            encoding="utf-8")
        jobs_start = html.index("function hasActiveImageJobs()")
        jobs_end = html.index("// ---------------- API ----------------", jobs_start)
        cls.jobs_source = html[jobs_start:jobs_end]
        send_start = html.index("async function send()")
        send_end = html.index("// ---------------- SSE ----------------", send_start)
        cls.send_source = html[send_start:send_end]

    @staticmethod
    def run_node(script):
        result = subprocess.run(
            [shutil.which("node"), "-e", script], check=True,
            capture_output=True, text=True, timeout=5)
        return json.loads(result.stdout)

    def test_job_cards_render_queue_progress_terminal_and_exact_cancel(self):
        prelude = r"""
class Element {
  constructor(tag) {
    this.tag = tag; this.children = []; this.className = "";
    this.textContent = ""; this.style = {}; this._innerHTML = "";
    this.toggles = {}; this.promptNode = { title: "" };
    this.classList = { toggle: (name, value) => { this.toggles[name] = value; } };
  }
  set innerHTML(value) {
    this._innerHTML = String(value);
    if (value === "") this.children = [];
  }
  get innerHTML() { return this._innerHTML; }
  appendChild(child) { this.children.push(child); return child; }
  querySelector(selector) {
    return selector === ".jobPrompt" ? this.promptNode : null;
  }
}
const tray = new Element("div");
const document = { createElement: tag => new Element(tag) };
function $(id) { if (id === "imageJobs") return tray; throw new Error(id); }
function esc(value) {
  return String(value == null ? "" : value)
    .replaceAll("&", "&amp;").replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;").replaceAll('"', "&quot;");
}
let imageJobs = new Map();
const apiCalls = [];
const busyCalls = [];
async function api(path, body) { apiCalls.push({ path, body }); return {}; }
function alert(message) { throw new Error(message); }
function setBusy(on, label) { busyCalls.push({ on, label }); }
"""
        exercise = r"""
(async () => {
  renderImageJobs([
    { id: "img-done", state: "succeeded", submitted_at: 1,
      prompt_summary: "完成圖", elapsed: 20 },
    { id: "img-queued", state: "queued", submitted_at: 2,
      prompt_summary: "排隊圖", queue_position: 2, elapsed: 0 },
    { id: "img-running", state: "running", submitted_at: 3,
      prompt_summary: "進度圖", step: 3, total: 8, elapsed: 12.6 },
    { id: "img-stopping", state: "running", submitted_at: 4,
      prompt_summary: "停止圖", cancel_requested: true, elapsed: 14 },
  ]);
  const byId = id => tray.children.find(card => card.innerHTML.includes(id));
  await byId("img-running").children[0].onclick();
  const output = {
    queued: byId("img-queued").innerHTML,
    running: byId("img-running").innerHTML,
    stopping: byId("img-stopping").innerHTML,
    done: byId("img-done").innerHTML,
    activeButtons: ["img-queued", "img-running", "img-stopping"]
      .map(id => byId(id).children.length),
    doneButtons: byId("img-done").children.length,
    apiCalls,
    trayOn: tray.toggles.on,
    busy: busyCalls[busyCalls.length - 1],
  };
  process.stdout.write(JSON.stringify(output));
})().catch(error => { console.error(error); process.exit(1); });
"""
        output = self.run_node(prelude + self.jobs_source + exercise)
        self.assertIn("排隊第 2 位", output["queued"])
        self.assertIn("3/8 步 · 13s", output["running"])
        self.assertIn("停止並清理中", output["stopping"])
        self.assertIn("完成", output["done"])
        self.assertEqual(output["activeButtons"], [1, 1, 1])
        self.assertEqual(output["doneButtons"], 0)
        self.assertEqual(output["apiCalls"], [{
            "path": "/api/image/jobs/img-running/cancel", "body": {}}])
        self.assertTrue(output["trayOn"])
        self.assertTrue(output["busy"]["on"])

    def test_image_slash_shortcut_posts_trimmed_prompt_and_renders_job(self):
        prelude = r"""
const input = { value: "  /image   一隻排隊中的橘貓  ", style: { height: "9px" } };
function $(id) { if (id === "textInput") return input; throw new Error(id); }
const apiCalls = [];
const rendered = [];
const alerts = [];
let busy = false, backend = "auto", currentId = "conv-1", autoScroll = false;
async function api(path, body) {
  apiCalls.push({ path, body });
  return { job: { id: "img-shortcut", state: "queued" } };
}
function renderImageJobs(rows) { rendered.push(rows); }
function alert(message) { alerts.push(message); }
"""
        exercise = r"""
(async () => {
  await send();
  process.stdout.write(JSON.stringify({
    apiCalls, rendered, alerts, value: input.value, height: input.style.height,
  }));
})().catch(error => { console.error(error); process.exit(1); });
"""
        output = self.run_node(prelude + self.send_source + exercise)
        self.assertEqual(output["apiCalls"], [{
            "path": "/api/image/jobs",
            "body": {"prompt": "一隻排隊中的橘貓"},
        }])
        self.assertEqual(output["rendered"], [[{
            "id": "img-shortcut", "state": "queued"}]])
        self.assertEqual(output["alerts"], [])
        self.assertEqual(output["value"], "")
        self.assertEqual(output["height"], "auto")


@unittest.skipUnless(shutil.which("node"), "需要 Node.js 執行設定面板前端回歸")
class FrontendSettingsTest(unittest.TestCase):
    """直接執行 index.html 的真實設定 renderer 與 onchange 綁定。"""

    @classmethod
    def setUpClass(cls):
        html = (Path(server_mod.__file__).parent / "static" / "index.html").read_text(
            encoding="utf-8")
        start = html.index("const BIAS_NOTE =")
        end = html.index("\nsetBackend(backend);", start)
        cls.settings_source = html[start:end]
        cls.element_ids = sorted(set(re.findall(r'id="([^"]+)"', html)))

    @staticmethod
    def run_node(script):
        result = subprocess.run(
            [shutil.which("node"), "-e", script], check=True,
            capture_output=True, text=True, timeout=5)
        return json.loads(result.stdout)

    def test_writable_worker_toggle_renders_and_posts_boolean_patch(self):
        prelude = f"""
class Element {{
  constructor(id) {{
    this.id = id; this.value = ""; this.innerHTML = "";
    this.textContent = ""; this.disabled = false; this.style = {{}};
    this.classList = {{
      contains: () => false, add: () => {{}}, remove: () => {{}},
    }};
  }}
}}
const knownIds = new Set({json.dumps(self.element_ids)});
const elements = new Map();
function $(id) {{
  if (!knownIds.has(id)) throw new Error(`missing HTML element: ${{id}}`);
  if (!elements.has(id)) elements.set(id, new Element(id));
  return elements.get(id);
}}
const document = {{ addEventListener: () => {{}} }};
function esc(value) {{
  return String(value == null ? "" : value)
    .replaceAll("&", "&amp;").replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;").replaceAll('"', "&quot;");
}}
const apiCalls = [];
async function api(path, body) {{
  apiCalls.push({{ path, body }});
  return {{ ok: true, message: "saved" }};
}}
"""
        exercise = r"""
(async () => {
  const settings = {
    profiles: [], routes: {}, route_bias: "balanced",
    qwen_writable_workers: true,
  };
  renderSettings(settings);
  const worker = $("setWorkers");
  const initialOn = worker.value;

  renderSettings({ ...settings, qwen_writable_workers: false });
  const initialOff = worker.value;

  worker.value = "on";
  await worker.onchange({ target: worker });
  worker.value = "off";
  await worker.onchange({ target: worker });

  process.stdout.write(JSON.stringify({ initialOn, initialOff, apiCalls }));
})().catch(error => { console.error(error); process.exit(1); });
"""
        output = self.run_node(prelude + self.settings_source + exercise)
        self.assertEqual(output["initialOn"], "on")
        self.assertEqual(output["initialOff"], "off")
        self.assertEqual(output["apiCalls"], [
            {"path": "/api/settings", "body": {"qwen_writable_workers": True}},
            {"path": "/api/settings", "body": {"qwen_writable_workers": False}},
        ])


class ServerTest(unittest.TestCase):
    def test_full_flow_and_watermarks(self):
        base, _ = start_server({
            "claude": make_fake(reply="來自假claude"),
            "codex": make_fake(reply="來自假codex", session_id="tid-9"),
        })
        st = api(base, "/api/new", {})
        cid = st["current"]["id"]

        api(base, "/api/send", {"text": "問1", "backend": "claude", "conv_id": cid})
        st = wait_idle(base)
        msgs = st["current"]["messages"]
        self.assertEqual([m["text"] for m in msgs], ["問1", "來自假claude"])
        self.assertTrue(msgs[1]["ok"])
        self.assertEqual(st["current"]["backends"]["claude"]["seen"], 2)
        self.assertEqual(st["current"]["backends"]["claude"]["session_id"],
                         "fake-session-1")

        api(base, "/api/send", {"text": "問2", "backend": "codex", "conv_id": cid})
        st = wait_idle(base)
        self.assertEqual(st["current"]["backends"]["codex"]["seen"], 4)
        # codex 收到的 prompt 應含交接前言（帶問1與假claude回覆）
        prompt = engine_mod.BACKEND_CLASSES["codex"].last_call["prompt"]
        self.assertIn("問1", prompt)
        self.assertIn("來自假claude", prompt)

    def test_qwen_is_selectable_and_reports_default_model(self):
        qwen = make_fake(reply="Qwen 本機回覆", session_id=None)
        base, _ = start_server({
            "claude": make_fake(), "codex": make_fake(), "qwen": qwen,
        })
        st = api(base, "/api/new", {})
        cid = st["current"]["id"]
        self.assertEqual(st["default_models"]["qwen"], "Qwen3.8-27B")

        api(base, "/api/send", {
            "text": "本機測試", "backend": "qwen", "model": "不應生效",
            "conv_id": cid,
        })
        st = wait_idle(base)
        last = st["current"]["messages"][-1]
        self.assertEqual(last["backend"], "qwen")
        self.assertEqual(last["model"], "Qwen3.8-27B")
        self.assertEqual(last["text"], "Qwen 本機回覆")
        self.assertEqual(qwen.last_call["model"], "Qwen3.8-27B")

    def test_busy_gates(self):
        base, _ = start_server({
            "claude": make_fake(reply="慢", delay=1.0),
            "codex": make_fake(),
        })
        cid = api(base, "/api/new", {})["current"]["id"]
        api(base, "/api/send", {"text": "慢問", "backend": "claude", "conv_id": cid})
        time.sleep(0.1)   # 讓 worker 起跑

        for path, body in (("/api/send", {"text": "x", "backend": "claude", "conv_id": cid}),
                           ("/api/new", {}), ("/api/select", {"id": cid}),
                           ("/api/delete", {"id": cid})):
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                api(base, path, body)
            self.assertEqual(ctx.exception.code, 409, path)

        api(base, "/api/stop", {})
        st = wait_idle(base)
        self.assertFalse(st["current"]["messages"][-1]["ok"])   # 停止 → 失敗回覆

    def test_exception_releases_busy(self):
        base, _ = start_server({"claude": make_fake(raise_exc=True), "codex": make_fake()})
        cid = api(base, "/api/new", {})["current"]["id"]
        api(base, "/api/send", {"text": "炸", "backend": "claude", "conv_id": cid})
        st = wait_idle(base)   # busy 必須被釋放
        self.assertFalse(st["busy"])

    def test_resume_failed_resets_backend(self):
        base, _ = start_server({
            "claude": make_fake(ok=False, error="resume炸", resume_failed=True,
                                session_id="dead-sid"),
            "codex": make_fake(),
        })
        cid = api(base, "/api/new", {})["current"]["id"]
        api(base, "/api/send", {"text": "問", "backend": "claude", "conv_id": cid})
        st = wait_idle(base)
        self.assertEqual(st["current"]["backends"]["claude"],
                         {"session_id": None, "seen": 0})
        self.assertIn("已自動重設", st["current"]["messages"][-1]["error"])

    def test_bad_requests(self):
        base, _ = start_server({"claude": make_fake(), "codex": make_fake()})
        cid = api(base, "/api/new", {})["current"]["id"]
        cases = [
            ("/api/send", {"text": "", "backend": "claude"}, 400),
            ("/api/send", {"text": "x", "backend": "gpt"}, 400),
            ("/api/send", {"text": "x", "backend": "claude", "conv_id": "別的"}, 409),
            ("/api/select", {"id": "不存在"}, 404),
            ("/api/nope", {}, 404),
        ]
        for path, body, code in cases:
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                api(base, path, body)
            self.assertEqual(ctx.exception.code, code, path)

    def test_non_dict_json_body_no_crash(self):
        base, _ = start_server({"claude": make_fake(), "codex": make_fake()})
        # 合法 JSON 但非物件的 body → 應乾淨回應（400/409），不得斷線
        for raw in (b"[1,2,3]", b'"hi"', b"42", b"null"):
            req = urllib.request.Request(base + "/api/send", data=raw,
                                         headers={"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=5) as res:
                    res.read()
                    code = res.status
            except urllib.error.HTTPError as e:
                code = e.code
                e.close()
            self.assertIn(code, (400, 409), raw)
        # 伺服器仍活著
        self.assertIn("busy", api(base, "/api/state"))

    def test_bad_content_length_no_crash(self):
        base, _ = start_server({"claude": make_fake(), "codex": make_fake()})
        import http.client
        host = base.replace("http://", "")
        h, port = host.split(":")
        conn = http.client.HTTPConnection(h, int(port), timeout=5)
        conn.putrequest("POST", "/api/send")
        conn.putheader("Content-Type", "application/json")
        conn.putheader("Content-Length", "notanumber")
        conn.endheaders()
        try:
            resp = conn.getresponse()
            self.assertIn(resp.status, (400, 409))
        except Exception:
            pass   # 至少不得讓伺服器整個掛掉
        conn.close()
        self.assertIn("busy", api(base, "/api/state"))   # 伺服器仍活著

    def test_origin_check(self):
        base, _ = start_server({"claude": make_fake(), "codex": make_fake()})
        port = int(base.rsplit(":", 1)[1])
        other_port = port - 1 if port > 1 else port + 1

        # 正常 Host、無 Origin，以及三種明確的本機 authority。
        api(base, "/api/state")
        for host in (f"127.0.0.1:{port}", f"localhost:{port}",
                     f"[::1]:{port}"):
            with self.subTest(valid_host=host):
                api(base, "/api/state", headers={"Host": host})
        for origin in (f"http://127.0.0.1:{port}",
                       f"http://localhost:{port}",
                       f"http://[::1]:{port}"):
            with self.subTest(valid_origin=origin):
                api(base, "/api/state", headers={"Origin": origin})

        hostile_origins = (
            "http://evil.test",
            f"http://localhost.evil.example:{port}",
            f"http://127.0.0.1.evil.example:{port}",
            f"http://localhost:{other_port}",
            f"https://localhost:{port}",
            f"http://user@localhost:{port}",
            f"http://localhost:{port}/not-an-origin",
        )
        for origin in hostile_origins:
            with self.subTest(hostile_origin=origin):
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    api(base, "/api/state", headers={"Origin": origin})
                self.assertEqual(ctx.exception.code, 403)

        hostile_hosts = (
            "evil.test",
            f"localhost.evil.example:{port}",
            f"127.0.0.1.evil.example:{port}",
            f"localhost:{other_port}",
            f"user@localhost:{port}",
            f"localhost:{port}/path",
            "localhost",  # 動態非 80 埠不得省略。
        )
        for host in hostile_hosts:
            with self.subTest(hostile_host=host):
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    api(base, "/api/state", headers={"Host": host})
                self.assertEqual(ctx.exception.code, 403)

    def test_sse_event_order(self):
        base, hub = start_server({
            "claude": make_fake(deltas=["片段1", "片段2"], activities=["查資料"]),
            "codex": make_fake(),
        })
        cid = api(base, "/api/new", {})["current"]["id"]
        q = hub.subscribe()
        api(base, "/api/send", {"text": "問", "backend": "claude", "conv_id": cid})
        wait_idle(base)
        time.sleep(0.3)   # assistant_done 在 busy=False 之後才廣播
        types = []
        while not q.empty():
            types.append(json.loads(q.get())["type"])
        self.assertEqual(types, ["user_message", "assistant_start", "delta",
                                 "delta", "activity", "assistant_done"])


class ImageJobApiTest(unittest.TestCase):
    def setUp(self):
        imagejobs.reset_default_manager_for_tests(timeout=2)

    def tearDown(self):
        imagejobs.reset_default_manager_for_tests(timeout=2)

    def test_submit_list_sse_and_terminal_conversation(self):
        base, hub = start_server({"claude": make_fake(), "codex": make_fake()})
        hub.project.update_config({"image_unload_qwen": False})
        output = hub.project.root / "server-image.png"
        q = hub.subscribe()

        def fake_generate(cfg, prompt, **kwargs):
            kwargs["on_progress"](1, 2, 0.1)
            kwargs["on_progress"](2, 2, 0.2)
            output.write_bytes(b"png")
            return output, None

        with mock.patch.object(server_mod.imagegen, "generate",
                               side_effect=fake_generate):
            accepted = api(base, "/api/image/jobs", {"prompt": "Web 測試圖"})
            self.assertTrue(accepted["ok"])
            job_id = accepted["job"]["id"]
            state = wait_idle(base)

        jobs = api(base, "/api/image/jobs")["jobs"]
        job = next(item for item in jobs if item["id"] == job_id)
        self.assertEqual(job["state"], imagejobs.SUCCEEDED)
        self.assertEqual(job["step"], 2)
        self.assertEqual(state["current"]["messages"][-2]["text"],
                         "/image Web 測試圖")
        self.assertTrue(state["current"]["messages"][-1]["ok"])
        events = []
        while not q.empty():
            events.append(json.loads(q.get()))
        snapshots = [item["job"]["state"] for item in events
                     if item["type"] == "image_job"]
        self.assertEqual(snapshots[0], imagejobs.QUEUED)
        self.assertIn(imagejobs.RUNNING, snapshots)
        self.assertEqual(snapshots[-1], imagejobs.SUCCEEDED)

    def test_cancel_endpoint_targets_exact_running_job(self):
        base, hub = start_server({"claude": make_fake(), "codex": make_fake()})
        hub.project.update_config({"image_unload_qwen": False})
        started = threading.Event()

        def fake_generate(cfg, prompt, **kwargs):
            started.set()
            while not kwargs["should_stop"]():
                time.sleep(0.005)
            return None, imagejobs.USER_STOPPED_ERROR

        with mock.patch.object(server_mod.imagegen, "generate",
                               side_effect=fake_generate):
            job = api(base, "/api/image/jobs", {"prompt": "取消我"})["job"]
            self.assertTrue(started.wait(1))
            result = api(base, f"/api/image/jobs/{job['id']}/cancel", {})
            self.assertTrue(result["ok"])
            wait_idle(base)

        terminal = next(item for item in api(base, "/api/image/jobs")["jobs"]
                        if item["id"] == job["id"])
        self.assertEqual(terminal["state"], imagejobs.CANCELLED)
        self.assertIn("停止", terminal["error"])

    def test_terminal_persistence_failure_broadcasts_error_and_unblocks(self):
        base, hub = start_server({"claude": make_fake(), "codex": make_fake()})
        hub.project.update_config({"image_unload_qwen": False})
        output = hub.project.root / "unsaved-server-image.png"
        before = list(hub.conv.messages)
        q = hub.subscribe()

        def fake_generate(cfg, prompt, **kwargs):
            output.write_bytes(b"png")
            return output, None

        with mock.patch.object(server_mod.imagegen, "generate",
                               side_effect=fake_generate), \
                mock.patch.object(hub.conv, "save",
                                  side_effect=OSError("disk full")):
            accepted = api(base, "/api/image/jobs", {"prompt": "不能落盤"})
            self.assertTrue(accepted["ok"])
            wait_idle(base)

        self.assertFalse(hub.busy)
        self.assertFalse(hub._image_job_ids)
        self.assertEqual(hub.conv.messages, before)
        events = []
        while not q.empty():
            events.append(json.loads(q.get()))
        errors = [event for event in events
                  if event.get("type") == "image_job_error"]
        self.assertEqual(len(errors), 1)
        self.assertIn("終態無法保存", errors[0]["error"])

    def test_image_copy_failure_is_not_persisted_as_success(self):
        base, hub = start_server({"claude": make_fake(), "codex": make_fake()})
        hub.project.update_config({"image_unload_qwen": False})
        output = hub.project.root / "copy-failed-server-image.png"

        def fake_generate(cfg, prompt, **kwargs):
            output.write_bytes(b"png")
            return output, None

        with mock.patch.object(server_mod.imagegen, "generate",
                               side_effect=fake_generate), \
                mock.patch.object(server_mod, "store_image", return_value=None):
            accepted = api(base, "/api/image/jobs", {"prompt": "複製會失敗"})
            self.assertTrue(accepted["ok"])
            state = wait_idle(base)

        message = state["current"]["messages"][-1]
        self.assertFalse(message["ok"])
        self.assertFalse(message.get("images"))
        self.assertIn("無法複製", message["error"])
        self.assertFalse(hub.busy)

    def test_concurrent_terminal_callbacks_serialize_conversation_rollback(self):
        _base, hub = start_server({"claude": make_fake(), "codex": make_fake()})
        first_entered = threading.Event()
        release_first = threading.Event()
        save_count = 0
        save_lock = threading.Lock()

        def controlled_save():
            nonlocal save_count
            with save_lock:
                save_count += 1
                current = save_count
            if current == 1:
                first_entered.set()
                self.assertTrue(release_first.wait(1))
                raise OSError("first save failed")

        hub._image_job_ids.update({"img-a", "img-b"})
        hub.busy = True
        with mock.patch.object(hub.conv, "save", side_effect=controlled_save):
            first = threading.Thread(target=hub._finalize_image_job,
                                     args=(hub.conv, "A", [],
                                           terminal_snapshot("img-a")))
            second = threading.Thread(target=hub._finalize_image_job,
                                      args=(hub.conv, "B", [],
                                            terminal_snapshot("img-b")))
            first.start()
            self.assertTrue(first_entered.wait(1))
            second.start()
            time.sleep(0.05)
            self.assertEqual(save_count, 1, "second finalizer must wait for the first")
            release_first.set()
            first.join(timeout=2)
            second.join(timeout=2)

        self.assertFalse(first.is_alive())
        self.assertFalse(second.is_alive())
        self.assertEqual([m["text"] for m in hub.conv.messages
                          if m["role"] == "user"], ["/image B"])
        self.assertEqual(len(hub.conv.messages), 2)
        self.assertFalse(hub.busy)


class SettingsApiTest(unittest.TestCase):
    """網頁設定面板的 API。

    重點在**白名單**：這是唯一一條讓瀏覽器改 config.json 的路徑，
    放行任意 key 等於讓網頁能改 qwen_python 這種會被拿去執行的路徑。
    """

    def setUp(self):
        self.base, hub = start_server({
            "claude": make_fake(), "codex": make_fake(), "qwen": make_fake(),
        })
        self.root = hub.project.root

    def post(self, body):
        """送設定並回傳 JSON——**不因非 2xx 拋例外**，因為這裡要驗的正是錯誤回應。"""
        req = urllib.request.Request(
            self.base + "/api/settings", data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as res:
                return json.loads(res.read().decode())
        except urllib.error.HTTPError as exc:
            try:
                return json.loads(exc.read().decode())
            finally:
                exc.close()

    def test_get_returns_current_settings_and_profiles(self):
        data = api(self.base, "/api/settings")
        self.assertIn("prompt_profile", data)
        self.assertIn("route_bias", data)
        self.assertIn("routes", data)
        self.assertIn("qwen_web_access", data)
        self.assertFalse(data["qwen_web_access"])
        self.assertIn("qwen_writable_workers", data)
        self.assertTrue(data["qwen_writable_workers"])
        names = [p["name"] for p in data["profiles"]]
        self.assertIn("簡潔", names, "內建範例要出現在可選清單裡")
        self.assertTrue(all(p["builtin"] for p in data["profiles"]))

    def test_apply_valid_setting_persists(self):
        res = self.post({"route_bias": "local"})
        self.assertTrue(res.get("ok"), res)
        self.assertEqual(res["settings"]["route_bias"], "local")
        self.assertEqual(api(self.base, "/api/settings")["route_bias"], "local")

    def test_controlled_web_toggle_is_independent_from_shell_network(self):
        res = self.post({"qwen_web_access": True})
        self.assertTrue(res.get("ok"), res)
        settings = res["settings"]
        self.assertTrue(settings["qwen_web_access"])
        self.assertFalse(settings["qwen_allow_network"])

    def test_writable_worker_toggle_false_persists_and_wrong_type_is_rejected(self):
        res = self.post({"qwen_writable_workers": False})
        self.assertTrue(res.get("ok"), res)
        self.assertFalse(res["settings"]["qwen_writable_workers"])
        self.assertFalse(api(self.base, "/api/settings")["qwen_writable_workers"])

        rejected = self.post({"qwen_writable_workers": "false"})
        self.assertIn("JSON boolean", rejected.get("error", ""))
        self.assertFalse(api(self.base, "/api/settings")["qwen_writable_workers"])

    def test_prompt_profile_writes_memory_files(self):
        res = self.post({"prompt_profile": "嚴謹"})
        self.assertTrue(res.get("ok"), res)
        self.assertIn("新 session", res["message"], "時間差一定要講出來")
        self.assertIn("ccb:prompt", (self.root / "CLAUDE.md").read_text(encoding="utf-8"))

    def test_rejects_value_outside_enum(self):
        res = self.post({"route_bias": "亂寫"})
        self.assertIn("只能是", res.get("error", ""))
        self.assertEqual(api(self.base, "/api/settings")["route_bias"], "balanced")

    def test_rejects_keys_outside_whitelist(self):
        """qwen_python 會被拿去執行——絕不能讓網頁改。"""
        for key, value in (("qwen_python", "/tmp/evil"),
                           ("qwen_model_path", "/tmp/x"),
                           ("qwen_bash_denylist", [])):
            res = self.post({key: value})
            self.assertIn("不允許", res.get("error", ""), key)

    def test_rejects_unknown_prompt_profile(self):
        res = self.post({"prompt_profile": "沒有這個取向"})
        self.assertIn("找不到", res.get("error", ""))

    def test_iterations_are_clamped(self):
        self.assertEqual(
            self.post({"qwen_max_iterations": 999})["settings"]["qwen_max_iterations"],
            40)
        self.assertEqual(
            self.post({"qwen_max_iterations": 0})["settings"]["qwen_max_iterations"],
            1)
        self.assertIn("整數", self.post({"qwen_max_iterations": "abc"}).get("error", ""))

    def test_empty_patch_is_rejected(self):
        self.assertIn("沒有可套用", self.post({}).get("error", ""))


if __name__ == "__main__":
    unittest.main()
