"""Exact Qwen token accounting: helper caching, fallback, and MLX parity adapter."""

from __future__ import annotations

import json
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ccb.agent.client import MlxClient, chat_to_responses_input
from ccb.chat import tokens
from ccb.config import DEFAULTS


class _FakeWorker:
    instances = []

    def __init__(self, python, model):
        self.python = python
        self.model = model
        self.calls = 0
        type(self).instances.append(self)

    def count(self, payload, timeout):
        self.calls += 1
        return 100 + len(payload.get("tools") or [])

    def close(self):
        pass


class TokenHelperTest(unittest.TestCase):
    def setUp(self):
        tokens._close_workers()
        tokens._CACHE.clear()
        with tokens._PENDING_LOCK:
            tokens._PENDING.clear()
            tokens._ASYNC_FAILURES.clear()
        _FakeWorker.instances.clear()

    def tearDown(self):
        tokens._close_workers()
        tokens._CACHE.clear()
        with tokens._PENDING_LOCK:
            tokens._PENDING.clear()
            tokens._ASYNC_FAILURES.clear()

    def test_identical_payload_reuses_cached_worker_count(self):
        cfg = {"qwen_exact_tokens": True}
        paths = (Path("/fake/python"), Path("/fake/model"))
        with mock.patch.object(tokens, "_configured_paths", return_value=paths), \
                mock.patch.object(tokens, "_TokenizerWorker", _FakeWorker):
            first = tokens.count_chat_tokens(
                cfg, [{"role": "user", "content": "hello"}],
                tools=[{"type": "function", "function": {"name": "x"}}])
            second = tokens.count_chat_tokens(
                cfg, [{"role": "user", "content": "hello"}],
                tools=[{"type": "function", "function": {"name": "x"}}])
        self.assertTrue(first.exact)
        self.assertEqual(first.tokens, 101)
        self.assertEqual(second.tokens, first.tokens)
        self.assertEqual(_FakeWorker.instances[0].calls, 1)

    def test_payload_or_tokenizer_identity_invalidates_cache(self):
        cfg = {"qwen_exact_tokens": True}
        identities = iter([
            (Path("/fake/python"), Path("/fake/model-a")),
            (Path("/fake/python"), Path("/fake/model-b")),
        ])
        with mock.patch.object(tokens, "_configured_paths",
                               side_effect=lambda _cfg: next(identities)), \
                mock.patch.object(tokens, "_TokenizerWorker", _FakeWorker):
            tokens.count_chat_tokens(cfg, [{"role": "user", "content": "one"}])
            tokens.count_chat_tokens(cfg, [{"role": "user", "content": "two"}])
        self.assertEqual(len(_FakeWorker.instances), 2)

    def test_failure_is_labelled_character_estimate(self):
        cfg = {"qwen_exact_tokens": True, "chars_per_token": 2}
        with mock.patch.object(tokens, "_configured_paths",
                               side_effect=RuntimeError("missing tokenizer")):
            count = tokens.count_chat_tokens(
                cfg, [{"role": "user", "content": "abcdefghij"}])
        self.assertFalse(count.exact)
        self.assertEqual(count.tokens, 5)
        self.assertEqual(count.source, "character-estimate")
        self.assertIn("missing tokenizer", count.error)

    def test_empty_conversation_is_exact_without_loading_tokenizer(self):
        with mock.patch.object(
                tokens, "_configured_paths",
                side_effect=AssertionError("tokenizer must not be loaded")):
            count = tokens.count_conversation({"qwen_exact_tokens": True}, [])
        self.assertTrue(count.exact)
        self.assertEqual(count.tokens, 0)
        self.assertEqual(count.source, "empty-conversation")

    def test_nonblocking_count_warms_exact_cache_without_freezing_caller(self):
        started = threading.Event()
        release = threading.Event()

        class SlowWorker(_FakeWorker):
            def count(self, payload, timeout):
                self.calls += 1
                started.set()
                release.wait(1)
                return 77

        paths = (Path("/fake/python"), Path("/fake/model"))
        with mock.patch.object(tokens, "_configured_paths", return_value=paths), \
                mock.patch.object(tokens, "_TokenizerWorker", SlowWorker):
            began = time.monotonic()
            first = tokens.count_chat_tokens(
                {"qwen_exact_tokens": True},
                [{"role": "user", "content": "hello"}], blocking=False)
            self.assertLess(time.monotonic() - began, 0.2)
            self.assertFalse(first.exact)
            self.assertEqual(first.source, "character-estimate")
            self.assertTrue(started.wait(0.5))
            release.set()
            deadline = time.monotonic() + 1
            while time.monotonic() < deadline:
                exact = tokens.count_chat_tokens(
                    {"qwen_exact_tokens": True},
                    [{"role": "user", "content": "hello"}], blocking=False)
                if exact.exact:
                    break
                time.sleep(0.01)
            self.assertTrue(exact.exact, exact.error)
            self.assertEqual(exact.tokens, 77)
            self.assertEqual(_FakeWorker.instances[0].calls, 1)

    def test_nonblocking_failure_has_retry_backoff(self):
        class FailingWorker(_FakeWorker):
            def count(self, payload, timeout):
                self.calls += 1
                raise RuntimeError("boom")

        paths = (Path("/fake/python"), Path("/fake/model"))
        with mock.patch.object(tokens, "_configured_paths", return_value=paths), \
                mock.patch.object(tokens, "_TokenizerWorker", FailingWorker):
            tokens.count_chat_tokens(
                {"qwen_exact_tokens": True},
                [{"role": "user", "content": "hello"}], blocking=False)
            deadline = time.monotonic() + 1
            while time.monotonic() < deadline:
                with tokens._PENDING_LOCK:
                    if tokens._ASYNC_FAILURES:
                        break
                time.sleep(0.01)
            second = tokens.count_chat_tokens(
                {"qwen_exact_tokens": True},
                [{"role": "user", "content": "hello"}], blocking=False)
            self.assertFalse(second.exact)
            self.assertIn("boom", second.error)
            self.assertEqual(_FakeWorker.instances[0].calls, 1)

    def test_summary_is_counted_as_user_context(self):
        converted = tokens.conversation_messages([
            {"role": "summary", "text": "重點", "covers": 4},
            {"role": "assistant", "text": "答案"},
        ])
        self.assertEqual(converted[0]["role"], "user")
        self.assertIn("先前 4 則", converted[0]["content"])
        self.assertEqual(converted[1]["role"], "assistant")

    def test_local_configured_tokenizer_smoke(self):
        python = Path(DEFAULTS["qwen_vlm_python"])
        model = Path(DEFAULTS["qwen_model_path"])
        if not python.is_file() or not (model / "tokenizer_config.json").is_file():
            self.skipTest("configured local Qwen tokenizer is unavailable")
        count = tokens.count_chat_tokens(
            DEFAULTS, [{"role": "user", "content": "你好 world"}],
            add_generation_prompt=True,
            chat_template_kwargs={"enable_thinking": False})
        self.assertTrue(count.exact, count.error)
        self.assertGreater(count.tokens, 5)


class ResponsesAdapterTest(unittest.TestCase):
    def test_tool_calls_results_and_images_are_preserved(self):
        converted = chat_to_responses_input([
            {"role": "system", "content": "rules"},
            {"role": "user", "content": [
                {"type": "text", "text": "look"},
                {"type": "image_url", "image_url": {"url": "/tmp/a.png"}},
            ]},
            {"role": "assistant", "content": "", "tool_calls": [{
                "id": "c1", "type": "function",
                "function": {"name": "read_file", "arguments": "{\"path\":\"a\"}"},
            }]},
            {"role": "tool", "tool_call_id": "c1", "content": "done"},
        ])
        self.assertEqual(converted[0]["role"], "system")
        self.assertEqual(converted[1]["content"][1]["type"], "input_image")
        self.assertEqual(converted[2]["type"], "function_call")
        self.assertEqual(converted[3]["type"], "function_call_output")
        self.assertEqual(converted[3]["call_id"], "c1")

    def test_mlx_client_posts_responses_count_payload(self):
        class Response:
            status = 200

            def read(self, _limit):
                return b'{"input_tokens":4321}'

            def close(self):
                pass

        class Connection:
            def __init__(self, *args, **kwargs):
                self.request_args = None

            def request(self, method, path, body=None, headers=None):
                self.request_args = (method, path, body, headers)

            def getresponse(self):
                return Response()

            def close(self):
                pass

        connection = Connection()
        with mock.patch("ccb.agent.client.http.client.HTTPConnection",
                        return_value=connection):
            client = MlxClient("http://127.0.0.1:8766", flavor="mlx_vlm",
                               model="/models/qwen")
            count = client.count_input_tokens(
                [{"role": "user", "content": "hello"}],
                sampling={"chat_template_kwargs": {"enable_thinking": False}})
        self.assertEqual(count, 4321)
        method, path, body, _headers = connection.request_args
        self.assertEqual((method, path), ("POST", "/v1/responses/input_tokens"))
        payload = json.loads(body)
        self.assertEqual(payload["model"], "/models/qwen")
        self.assertFalse(payload["enable_thinking"])
        self.assertEqual(payload["input"][0]["content"], "hello")


if __name__ == "__main__":
    unittest.main()
