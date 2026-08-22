"""server.py API 測試：用假後端跑真 HTTP 伺服器（不呼叫任何真實模型）。"""

import json
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import ccb.chat.engine as engine_mod
import ccb.chat.server as server_mod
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
                urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state", timeout=1)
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
    with urllib.request.urlopen(req, timeout=10) as res:
        return json.loads(res.read().decode())


def wait_idle(base: str, timeout=10):
    deadline = time.time() + timeout
    while time.time() < deadline:
        st = api(base, "/api/state")
        if not st["busy"]:
            return st
        time.sleep(0.05)
    raise TimeoutError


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
                urllib.request.urlopen(req, timeout=5)
                code = 200
            except urllib.error.HTTPError as e:
                code = e.code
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
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            api(base, "/api/state", headers={"Origin": "http://evil.test"})
        self.assertEqual(ctx.exception.code, 403)
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            api(base, "/api/state", headers={"Host": "evil.test"})
        self.assertEqual(ctx.exception.code, 403)
        api(base, "/api/state")   # 正常 Host、無 Origin → 通過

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
            return json.loads(exc.read().decode())

    def test_get_returns_current_settings_and_profiles(self):
        data = api(self.base, "/api/settings")
        self.assertIn("prompt_profile", data)
        self.assertIn("route_bias", data)
        self.assertIn("routes", data)
        names = [p["name"] for p in data["profiles"]]
        self.assertIn("簡潔", names, "內建範例要出現在可選清單裡")
        self.assertTrue(all(p["builtin"] for p in data["profiles"]))

    def test_apply_valid_setting_persists(self):
        res = self.post({"route_bias": "local"})
        self.assertTrue(res.get("ok"), res)
        self.assertEqual(res["settings"]["route_bias"], "local")
        self.assertEqual(api(self.base, "/api/settings")["route_bias"], "local")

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
