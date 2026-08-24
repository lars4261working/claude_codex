"""本機 Qwen/MLX 後端測試：使用假 SSE server，不載入真模型。"""

import json
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ccb.chat.backends import QwenBackend


class _FakeQwenHandler(BaseHTTPRequestHandler):
    requests = []
    delay = 0.0
    chunks = ("本機", "成功")

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/health":
            body = b'{"status":"ok"}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n).decode("utf-8"))
        type(self).requests.append(body)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        try:
            for i, chunk in enumerate(type(self).chunks):
                event = {"choices": [{
                    "delta": {"role": "assistant", "content": chunk},
                    "finish_reason": "stop" if i == len(type(self).chunks) - 1 else None,
                }]}
                self.wfile.write(("data: " + json.dumps(event) + "\n\n").encode())
                self.wfile.flush()
                if type(self).delay:
                    time.sleep(type(self).delay)
            usage = {"choices": [], "usage": {
                "prompt_tokens": 123, "completion_tokens": 7, "total_tokens": 130}}
            self.wfile.write(("data: " + json.dumps(usage) + "\n\n").encode())
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass


class QwenBackendTest(unittest.TestCase):
    def setUp(self):
        _FakeQwenHandler.requests = []
        _FakeQwenHandler.delay = 0.0
        _FakeQwenHandler.chunks = ("本機", "成功")
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeQwenHandler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def _options(self, **overrides):
        cfg = {
            "qwen_base_url": self.base,
            "qwen_auto_start": False,
            "qwen_max_tokens": 512,
            "qwen_temperature": 0.7,
            "qwen_top_p": 0.95,
            "qwen_top_k": 20,
            "qwen_enable_thinking": False,
            "qwen_system_prompt": "繁體中文簡短回答",
        }
        cfg.update(overrides)
        return {"qwen": cfg}

    def test_streaming_happy_path_and_safe_request(self):
        events = []
        result = QwenBackend().run(
            "測試問題", "Qwen3.8-27B", None, ".", self._options(),
            lambda kind, payload: events.append((kind, payload)))

        self.assertTrue(result["ok"], result.get("error"))
        self.assertEqual(result["text"], "本機成功")
        self.assertEqual(result["usage"]["input"], 123)
        self.assertEqual(result["usage"]["output"], 7)
        self.assertEqual([p for k, p in events if k == "delta"], ["本機", "成功"])

        request = _FakeQwenHandler.requests[-1]
        self.assertEqual(request["model"], "default_model")
        self.assertEqual(request["max_tokens"], 512)
        self.assertFalse(request["chat_template_kwargs"]["enable_thinking"])
        self.assertEqual(request["messages"][-1]["content"], "測試問題")

    def test_unavailable_external_server_is_clean_failure(self):
        # 先關閉假 server，再以 auto_start=False 驗證乾淨失敗、不嘗試啟動模型。
        self.server.shutdown()
        self.server.server_close()
        result = QwenBackend().run(
            "問", None, None, ".", self._options(), lambda *_: None)
        self.assertFalse(result["ok"])
        self.assertIn("連不上", result["error"])

    @staticmethod
    def _tool_names(request):
        return {item["function"]["name"] for item in request.get("tools") or []}

    def test_dynamic_coding_pack_is_sent_to_model(self):
        result = QwenBackend().run(
            "請修正 app.py 的 bug 並跑測試", None, None, ".",
            self._options(qwen_dynamic_tools=True), lambda *_: None)
        self.assertFalse(result["ok"], "假模型沒有動工具，完成契約必須拒絕成功")
        names = self._tool_names(_FakeQwenHandler.requests[-1])
        self.assertTrue({"apply_patch", "git_diff", "run_tests"} <= names)
        self.assertNotIn("generate_image", names)
        self.assertEqual(result["completion"]["tool_pack"], "coding")

    def test_dynamic_chat_pack_sends_no_tools(self):
        result = QwenBackend().run(
            "你好，今天心情如何？", None, None, ".",
            self._options(qwen_dynamic_tools=True), lambda *_: None)
        self.assertTrue(result["ok"], result.get("error"))
        self.assertFalse(_FakeQwenHandler.requests[-1].get("tools"))
        self.assertEqual(result["completion"]["tool_pack"], "chat")

    def test_explicit_allowlist_bypasses_dynamic_selection(self):
        result = QwenBackend().run(
            "你好", None, None, ".",
            self._options(qwen_dynamic_tools=True,
                          qwen_tool_names=["read_file", "run_bash"]),
            lambda *_: None)
        self.assertTrue(result["ok"], result.get("error"))
        self.assertEqual(self._tool_names(_FakeQwenHandler.requests[-1]),
                         {"read_file", "run_bash"})
        self.assertEqual(result["completion"]["tool_pack"], "manual")

    def test_disabling_dynamic_selection_restores_full_permitted_set(self):
        result = QwenBackend().run(
            "你好", None, None, ".",
            self._options(qwen_dynamic_tools=False), lambda *_: None)
        self.assertTrue(result["ok"], result.get("error"))
        names = self._tool_names(_FakeQwenHandler.requests[-1])
        self.assertIn("apply_patch", names)
        self.assertIn("run_tests", names)
        self.assertEqual(result["completion"]["tool_pack"], "full")

    def test_stop_interrupts_stream_without_unloading_service(self):
        _FakeQwenHandler.delay = 0.4
        _FakeQwenHandler.chunks = tuple("abcdefghij")
        backend = QwenBackend()
        box = {}
        thread = threading.Thread(target=lambda: box.update(result=backend.run(
            "問", None, None, ".", self._options(), lambda *_: None)))
        thread.start()
        time.sleep(0.25)
        backend.stop()
        thread.join(timeout=4)
        self.assertFalse(thread.is_alive(), "stop() 應中斷 Qwen SSE 串流")
        self.assertFalse(box["result"]["ok"])
        self.assertIn("停止", box["result"]["error"])


class UnloadTest(unittest.TestCase):
    """卸載本機模型釋放記憶體。

    Qwen3.8-27B 一旦載入就常駐 50 GB，閒著也佔。要跑別的 MLX 工作
    （例如 Qwen-Image 生圖要 39 GB，兩個加起來會貼著 128 GB 上限）時，
    以前只能整個關掉 ccb——現在可以只卸模型、保留對話。
    """

    def test_status_reports_not_running_when_nothing_started(self):
        from ccb.chat.backends import _QwenServerManager
        state = _QwenServerManager().status()
        self.assertFalse(state["running"])
        self.assertIsNone(state["pid"])
        self.assertEqual(state["rss"], 0)

    def test_status_reports_rss_when_running(self):
        import os
        from unittest import mock
        from ccb.chat.backends import _QwenServerManager
        manager = _QwenServerManager()
        proc = mock.MagicMock()
        proc.poll.return_value = None
        proc.pid = os.getpid()          # 用自己當替身，ps 一定查得到
        manager.proc, manager._owned = proc, True
        state = manager.status()
        self.assertTrue(state["running"])
        self.assertEqual(state["pid"], os.getpid())
        self.assertGreater(state["rss"], 0, "應該回報實際的 RSS")

    def test_unload_returns_previous_state_and_shuts_down(self):
        from unittest import mock
        import ccb.chat.backends as backends_mod
        manager = backends_mod._QWEN_MANAGER
        proc = mock.MagicMock()
        proc.poll.return_value = None
        proc.pid = 999999
        saved = (manager.proc, manager._owned)
        manager.proc, manager._owned = proc, True
        try:
            with mock.patch.object(manager, "_shutdown_locked") as stop:
                before = backends_mod.unload_qwen()
            self.assertTrue(before["running"])
            stop.assert_called_once()
        finally:
            manager.proc, manager._owned = saved

    def test_controller_reports_when_nothing_to_unload(self):
        import tempfile
        from pathlib import Path as _P
        from ccb.chat.controller import TuiController
        from ccb.config import Project
        root = _P(tempfile.mkdtemp(prefix="ccb-unload-"))
        (root / ".ai-shared").mkdir()
        ctl = TuiController(Project(root))
        ctl.handle_input("/unload")
        self.assertIn("沒有載入", " ".join(ctl.take_notices()))


if __name__ == "__main__":
    unittest.main()
