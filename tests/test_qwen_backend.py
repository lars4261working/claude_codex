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


if __name__ == "__main__":
    unittest.main()
