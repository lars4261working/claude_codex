"""本機 Qwen/MLX 後端測試：使用假 SSE server，不載入真模型。"""

import json
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ccb.chat.backends import QwenBackend
from ccb.agent import mcp as mcp_mod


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
        self.assertTrue(request["messages"][-1]["content"].startswith("測試問題"))
        self.assertIn("<agent_status", request["messages"][-1]["content"])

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
        self.assertTrue({"run_writable_workers", "merge_worker_patches"} <= names)
        self.assertNotIn("generate_image", names)
        self.assertEqual(result["completion"]["tool_pack"], "coding")

    def test_writable_worker_tools_are_feature_gated(self):
        result = QwenBackend().run(
            "請修正 app.py 的 bug 並跑測試", None, None, ".",
            self._options(qwen_dynamic_tools=True,
                          qwen_writable_workers=False), lambda *_: None)
        self.assertFalse(result["ok"], "假模型未修改，完成契約應拒絕成功")
        names = self._tool_names(_FakeQwenHandler.requests[-1])
        self.assertFalse({"run_writable_workers", "merge_worker_patches"} & names)

    def test_backend_injects_turn_local_worker_runtime_hooks(self):
        from ccb.agent.loop import LoopResult

        captured = {}

        def fake_loop(client, workspace, messages, specs, config, emit, stopped):
            captured["config"] = config
            captured["tools"] = {spec.name for spec in specs}
            return LoopResult(text="runtime ready", completion={
                "task_completed": True, "tool_pack": "coding",
            })

        with mock.patch("ccb.chat.backends.run_agent_loop", side_effect=fake_loop):
            result = QwenBackend().run(
                "請修正 app.py", None, None, ".",
                self._options(qwen_dynamic_tools=True,
                              qwen_writable_workers=True), lambda *_: None)
        self.assertTrue(result["ok"], result.get("error"))
        self.assertTrue(callable(captured["config"].worker_launcher))
        self.assertTrue(callable(captured["config"].worker_merger))
        self.assertTrue({"run_writable_workers", "merge_worker_patches"}
                        <= captured["tools"])

    def test_dynamic_chat_pack_sends_no_tools(self):
        result = QwenBackend().run(
            "你好，今天心情如何？", None, None, ".",
            self._options(qwen_dynamic_tools=True), lambda *_: None)
        self.assertTrue(result["ok"], result.get("error"))
        self.assertFalse(_FakeQwenHandler.requests[-1].get("tools"))
        self.assertEqual(result["completion"]["tool_pack"], "chat")

    def test_existing_explicit_directory_overrides_generic_chat_pack(self):
        with tempfile.TemporaryDirectory(prefix="ccb-explicit-path-") as tmp:
            target = Path(tmp) / "kernel-tree"
            target.mkdir()
            (target / "Makefile").write_text("VERSION = 4\n")
            result = QwenBackend().run(
                f"{target} 這是什麼", None, None, tmp,
                self._options(qwen_dynamic_tools=True), lambda *_: None)
        self.assertTrue(result["ok"], result.get("error"))
        names = self._tool_names(_FakeQwenHandler.requests[-1])
        self.assertTrue({"list_dir", "read_file"} <= names)
        self.assertEqual(result["completion"]["tool_pack"], "path-read")

    def test_missing_explicit_path_fails_before_model_load(self):
        before = len(_FakeQwenHandler.requests)
        with tempfile.TemporaryDirectory(prefix="ccb-missing-path-") as tmp:
            missing = Path(tmp) / "does-not-exist" / "main.c"
            result = QwenBackend().run(
                f"請讀取 {missing}", None, None, tmp,
                self._options(qwen_dynamic_tools=True), lambda *_: None)
        self.assertFalse(result["ok"])
        self.assertIn("not-found", result["error"])
        self.assertEqual(len(_FakeQwenHandler.requests), before)
        self.assertEqual(result["completion"]["outcome"], "blocked")

    def test_scope_candidate_is_routed_to_read_pack(self):
        with tempfile.TemporaryDirectory(prefix="ccb-scope-root-") as root_tmp, \
                tempfile.TemporaryDirectory(prefix="ccb-scope-extra-") as extra_tmp:
            target = Path(extra_tmp) / "notes.md"
            target.write_text("notes")
            result = QwenBackend().run(
                f"讀取 {target}", None, None, root_tmp,
                self._options(qwen_dynamic_tools=True,
                              qwen_extra_roots=[extra_tmp]), lambda *_: None)
        self.assertTrue(result["ok"], result.get("error"))
        self.assertIn("read_file", self._tool_names(_FakeQwenHandler.requests[-1]))
        self.assertEqual(result["completion"]["tool_pack"], "path-read")

    def test_namespaced_mcp_tool_is_added_only_when_relevant(self):
        server = mcp_mod.MCPServerConfig(
            server_id="demo", command=("/usr/bin/false",), cwd=Path("."),
            env={}, allowed_tools=frozenset({"echo"}), approval="first-use",
            timeout=3, result_chars=2000)
        tool = mcp_mod.MCPTool(
            server_id="demo", remote_name="echo",
            exposed_name="mcp__demo__echo",
            description="Echo text through demo connector",
            input_schema={"type": "object", "properties": {
                "text": {"type": "string"}}, "required": ["text"]},
            model_schema={"type": "object", "properties": {
                "text": {"type": "string"}}, "required": ["text"],
                "additionalProperties": False})
        discovery = mcp_mod.MCPDiscovery(
            servers={"demo": server}, tools=[tool])

        with mock.patch("ccb.chat.backends.mcp_mod.discover",
                        return_value=discovery):
            result = QwenBackend().run(
                "Please use the demo echo connector", None, None, ".",
                self._options(qwen_dynamic_tools=True,
                              qwen_mcp_enabled=True,
                              qwen_mcp_servers={}), lambda *_: None)
        self.assertTrue(result["ok"], result.get("error"))
        names = self._tool_names(_FakeQwenHandler.requests[-1])
        self.assertEqual(names, {"mcp__demo__echo"})
        self.assertEqual(result["completion"]["tool_pack"], "chat+mcp")

        with mock.patch("ccb.chat.backends.mcp_mod.discover",
                        return_value=discovery):
            result = QwenBackend().run(
                "Hello, how are you?", None, None, ".",
                self._options(qwen_dynamic_tools=True,
                              qwen_mcp_enabled=True,
                              qwen_mcp_servers={}), lambda *_: None)
        self.assertTrue(result["ok"], result.get("error"))
        self.assertFalse(_FakeQwenHandler.requests[-1].get("tools"))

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

    def test_web_intent_is_honest_when_capability_is_disabled(self):
        request_count = len(_FakeQwenHandler.requests)
        with mock.patch("ccb.chat.backends._QWEN_MANAGER.ensure",
                        side_effect=AssertionError("must not load MLX")):
            result = QwenBackend().run(
                "請搜尋網路最新 Python 版本並附來源", None, None, ".",
                self._options(qwen_dynamic_tools=True, qwen_web_access=False),
                lambda *_: None)
        self.assertFalse(result["ok"])
        self.assertEqual(len(_FakeQwenHandler.requests), request_count,
                         "Web 不可用時不應讓模型用記憶假裝查過")
        self.assertEqual(result["completion"]["tool_pack"], "web-disabled")
        self.assertIn("沒有呼叫模型", result["error"])
        self.assertTrue(any("qwen_web_access" in item
                            for item in result.get("activities", [])))

    def test_english_web_intents_fail_before_model_when_disabled(self):
        requests = (
            "Search Python packaging documentation",
            "Please browse MDN for fetch examples",
            "Could you look up Qwen benchmarks?",
            "Provide links for this recommendation",
            "Show sources for this answer",
            "Give me links for this claim",
            "I need references for this answer",
            "What sources support this?",
            "Where are the sources?",
            "Where can I find sources?",
            "Sources for this claim",
            "Sources: please list them",
            "Search app.py and provide a source link for this API",
            "Download https://example.com/page.html and summarize it.",
        )
        request_count = len(_FakeQwenHandler.requests)
        with mock.patch("ccb.chat.backends._QWEN_MANAGER.ensure",
                        side_effect=AssertionError("must not load MLX")):
            for text in requests:
                with self.subTest(text=text):
                    result = QwenBackend().run(
                        text, None, None, ".",
                        self._options(qwen_dynamic_tools=True,
                                      qwen_web_access=False),
                        lambda *_: None)
                    self.assertFalse(result["ok"])
                    self.assertEqual(result["completion"]["tool_pack"],
                                     "web-disabled")
                    self.assertIn("qwen_web_access", result["error"])
        self.assertEqual(len(_FakeQwenHandler.requests), request_count,
                         "disabled English Web requests must not invoke Qwen")

    def test_chinese_web_intents_fail_before_model_when_disabled(self):
        requests = (
            "幫我搜尋 Qwen Image Edit LoRA",
            "請查一下 PEP 8",
            "找一下 Qwen benchmark",
            "請給我這個說法的來源",
            "請附來源",
            "PEP 8 有哪些參考連結？",
            "給我參考資料",
            "列出參考資料",
            "提供參考資料",
            "資料來源？",
            "這個說法的來源？",
            "來源在哪裡？",
        )
        request_count = len(_FakeQwenHandler.requests)
        with mock.patch("ccb.chat.backends._QWEN_MANAGER.ensure",
                        side_effect=AssertionError("must not load MLX")):
            for text in requests:
                with self.subTest(text=text):
                    result = QwenBackend().run(
                        text, None, None, ".",
                        self._options(qwen_dynamic_tools=True,
                                      qwen_web_access=False),
                        lambda *_: None)
                    self.assertFalse(result["ok"])
                    self.assertEqual(result["completion"]["tool_pack"],
                                     "web-disabled")
                    self.assertIn("qwen_web_access", result["error"])
        self.assertEqual(len(_FakeQwenHandler.requests), request_count,
                         "disabled Chinese Web requests must not invoke Qwen")

    def test_local_english_search_uses_read_pack_with_web_disabled(self):
        requests = (
            "Search app.py for TODO",
            "List references in README.md",
            "Find links in app.py",
            "List source files in the project",
            "Show source files in app.py",
            "Sources for README.md",
            "搜尋目前 config 設定",
            "查詢目前 app.py 內容",
            "搜尋檔案中的來源",
            "搜尋 app.py 的 TODO",
            "查一下工作區 config",
            "搜尋功能",
            "列出專案來源檔案",
            "列出工作區的 source files",
        )
        for text in requests:
            with self.subTest(text=text):
                result = QwenBackend().run(
                    text, None, None, ".",
                    self._options(qwen_dynamic_tools=True,
                                  qwen_web_access=False),
                    lambda *_: None)
                self.assertTrue(result["ok"], result.get("error"))
                self.assertEqual(result["completion"]["tool_pack"], "read")
                names = self._tool_names(_FakeQwenHandler.requests[-1])
                self.assertIn("search_text", names)
                self.assertNotIn("web_search", names)
                self.assertNotIn("read_webpage", names)

    def test_web_opt_in_sends_minimal_pack_and_injection_rules(self):
        result = QwenBackend().run(
            "請搜尋網路最新 Python 版本並附來源", None, None, ".",
            self._options(qwen_dynamic_tools=True, qwen_web_access=True),
            lambda *_: None)
        self.assertFalse(result["ok"], "假模型沒讀來源，完成契約應拒絕成功")
        request = _FakeQwenHandler.requests[-1]
        self.assertTrue({"web_search", "read_webpage"} <= self._tool_names(request))
        self.assertNotIn("run_bash", self._tool_names(request))
        self.assertIn("不受信任", request["messages"][0]["content"])
        self.assertEqual(result["completion"]["tool_pack"], "web")

    def test_explicit_download_pack_does_not_add_research_tools(self):
        result = QwenBackend().run(
            "請下載 https://example.com/data.bin 到 artifacts/data.bin",
            None, None, ".",
            self._options(qwen_dynamic_tools=True, qwen_web_access=True),
            lambda *_: None)
        self.assertFalse(result["ok"], "假模型沒有下載，完成契約必須拒絕成功")
        names = self._tool_names(_FakeQwenHandler.requests[-1])
        self.assertIn("download_file", names)
        self.assertNotIn("read_webpage", names)
        self.assertNotIn("web_search", names)
        self.assertEqual(result["completion"]["tool_pack"], "web")

    def test_manual_allowlist_cannot_fake_an_unavailable_web_task(self):
        request_count = len(_FakeQwenHandler.requests)
        result = QwenBackend().run(
            "請搜尋最新 Python 版本並附來源", None, None, ".",
            self._options(qwen_dynamic_tools=True, qwen_web_access=True,
                          qwen_tool_names=["read_file"]),
            lambda *_: None)
        self.assertFalse(result["ok"])
        self.assertEqual(len(_FakeQwenHandler.requests), request_count)
        self.assertEqual(result["completion"]["tool_pack"], "web-disabled")
        self.assertIn("allowlist", result["error"])

    def test_image_edit_is_not_offered_when_only_generate_runner_exists(self):
        with tempfile.TemporaryDirectory(prefix="ccb-edit-cap-") as raw:
            source = Path(raw) / "source.png"
            source.write_bytes(b"png")
            options = self._options(qwen_dynamic_tools=True)
            options["image"] = {"image_root": raw}
            request_count = len(_FakeQwenHandler.requests)
            with mock.patch("ccb.chat.backends.imagegen.find_runner",
                            return_value=Path(raw) / "mflux-generate-qwen"), \
                    mock.patch("ccb.chat.backends.imagegen.find_edit_runner",
                               return_value=None):
                result = QwenBackend().run(
                    f"請把 {source} 裡的裙子改成褲子",
                    None, None, ".", options, lambda *_: None)

        self.assertFalse(result["ok"], "附圖改圖做不到時不得假裝成功")
        self.assertEqual(len(_FakeQwenHandler.requests), request_count,
                         "明知 edit runner 不存在時連模型都不應先跑")
        self.assertIn("mflux-generate-qwen-edit", result["error"])
        self.assertTrue(any("Qwen-Image-Edit runner" in item
                            for item in result.get("activities", [])))

    def test_masked_edit_fails_preflight_without_qwen_latent_mask_bridge(self):
        with tempfile.TemporaryDirectory(prefix="ccb-masked-edit-cap-") as raw:
            source = Path(raw) / "source.png"
            mask = Path(raw) / "mask.png"
            source.write_bytes(b"png")
            mask.write_bytes(b"png")
            options = self._options(qwen_dynamic_tools=True)
            options["image"] = {"image_root": raw}
            request_count = len(_FakeQwenHandler.requests)
            with mock.patch("ccb.chat.backends.imagegen.find_runner",
                            return_value=Path(raw) / "mflux-generate-qwen"), \
                    mock.patch("ccb.chat.backends.imagegen.find_edit_runner",
                               return_value=Path(raw) / "mflux-generate-qwen-edit"), \
                    mock.patch("ccb.chat.backends.imagegen.find_masked_edit_runner",
                               return_value=None):
                result = QwenBackend().run(
                    f"請用第二張遮罩做局部重繪：原圖 {source} 遮罩 {mask}",
                    None, None, ".", options, lambda *_: None)

        self.assertFalse(result["ok"])
        self.assertEqual(len(_FakeQwenHandler.requests), request_count)
        self.assertIn("Qwen 遮罩改圖 bridge", result["error"])
        self.assertIn("qwen_masked_edit_runner.py", result["error"])
        self.assertNotIn("mflux-generate-fill", result["error"])
        self.assertNotIn("FLUX.1-Fill", result["error"])
        self.assertTrue(any("latent-mask bridge" in item
                            for item in result.get("activities", [])))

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
