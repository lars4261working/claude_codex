"""Qwen token accounting without adding a system-Python ML dependency.

The configured MLX virtual environment already contains ``transformers`` and the
configured model directory contains the authoritative tokenizer/chat template.
ccb keeps a tiny JSON-lines helper alive in that environment, so status refreshes
reuse one tokenizer load. Character estimation remains a labelled fallback only.
"""

from __future__ import annotations

import atexit
import hashlib
import json
import os
import selectors
import signal
import subprocess
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, replace
from pathlib import Path

DEFAULT_CHARS_PER_TOKEN = 1.6
_MIN_RATIO, _MAX_RATIO = 0.5, 8.0
_ALPHA = 0.3
_CACHE_MAX = 128
_ASYNC_RETRY_SECONDS = 30.0


@dataclass(frozen=True)
class TokenCount:
    """A count plus enough provenance for the UI not to overstate accuracy."""

    tokens: int
    exact: bool
    scope: str
    source: str
    error: str | None = None
    # True 只在這個數字**真的把圖片算進去**時成立（來自含圖請求的 preflight 或
    # 伺服器 usage）。純文字計數一律 False，並用 image_count 說明少算了幾張。
    includes_images: bool = False
    image_count: int = 0


def estimate_tokens(chars: int, ratio: float = DEFAULT_CHARS_PER_TOKEN) -> int:
    ratio = _sane(ratio)
    return int(chars / ratio) if chars > 0 else 0


def calibrate(previous: float, chars: int, tokens: int) -> float:
    """Use observed server usage to improve the explicitly approximate fallback."""
    if not chars or not tokens or tokens <= 0:
        return _sane(previous)
    observed = chars / tokens
    if not (_MIN_RATIO <= observed <= _MAX_RATIO):
        return _sane(previous)
    previous = _sane(previous)
    return round(previous * (1 - _ALPHA) + observed * _ALPHA, 3)


def _sane(ratio) -> float:
    try:
        value = float(ratio)
    except (TypeError, ValueError):
        return DEFAULT_CHARS_PER_TOKEN
    if not (_MIN_RATIO <= value <= _MAX_RATIO):
        return DEFAULT_CHARS_PER_TOKEN
    return value


def format_tokens(n: int) -> str:
    if n >= 1000:
        return f"{n / 1000:.1f}k"
    return str(n)


class _TokenizerWorker:
    def __init__(self, python: Path, model: Path):
        self.python = python
        self.model = model
        self.process: subprocess.Popen | None = None
        self.lock = threading.Lock()
        self.next_id = 1
        self.profile_identity = None

    def close(self) -> None:
        process = self.process
        self.process = None
        if process is None:
            return
        try:
            if process.stdin:
                process.stdin.close()
        except OSError:
            pass
        if process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGTERM)
                process.wait(timeout=0.5)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except OSError:
                    pass
        try:
            process.wait(timeout=0.2)
        except subprocess.TimeoutExpired:
            pass
        for stream in (process.stdout, process.stderr):
            try:
                if stream:
                    stream.close()
            except OSError:
                pass

    def _start(self) -> subprocess.Popen:
        process = self.process
        if process is not None and process.poll() is None:
            return process
        self.close()
        helper = Path(__file__).with_name("token_worker.py")
        process = subprocess.Popen(
            [str(self.python), str(helper), str(self.model)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            bufsize=1,
            start_new_session=True,
        )
        self.process = process
        return process

    def count(self, payload: dict, timeout: float, *, profile_identity=None) -> int:
        with self.lock:
            if profile_identity != self.profile_identity:
                self.close()
                self.profile_identity = profile_identity
            last_error: Exception | None = None
            for _attempt in range(2):
                process = self._start()
                request_id = self.next_id
                self.next_id += 1
                request = dict(payload, id=request_id)
                try:
                    assert process.stdin is not None and process.stdout is not None
                    process.stdin.write(json.dumps(request, ensure_ascii=False) + "\n")
                    process.stdin.flush()
                    selector = selectors.DefaultSelector()
                    try:
                        selector.register(process.stdout, selectors.EVENT_READ)
                        if not selector.select(max(0.1, timeout)):
                            raise TimeoutError("Qwen tokenizer 計數逾時")
                    finally:
                        selector.close()
                    raw = process.stdout.readline()
                    if not raw:
                        raise RuntimeError("Qwen tokenizer helper 提前結束")
                    response = json.loads(raw)
                    if response.get("id") != request_id:
                        raise RuntimeError("Qwen tokenizer helper 回覆序號不符")
                    if not response.get("ok"):
                        raise RuntimeError(str(response.get("error") or "tokenizer 失敗"))
                    value = int(response.get("tokens"))
                    if value < 0:
                        raise RuntimeError("tokenizer 回傳負數")
                    return value
                except (BrokenPipeError, OSError, ValueError, json.JSONDecodeError,
                        RuntimeError, TimeoutError) as exc:
                    last_error = exc
                    self.close()
            raise RuntimeError(str(last_error or "Qwen tokenizer helper 失敗"))


_WORKERS: dict[tuple[str, str], _TokenizerWorker] = {}
_WORKERS_LOCK = threading.Lock()
_CACHE: OrderedDict[str, int] = OrderedDict()
_CACHE_LOCK = threading.Lock()
_PENDING: set[str] = set()
_PENDING_LOCK = threading.Lock()
_ASYNC_FAILURES: OrderedDict[str, tuple[float, str]] = OrderedDict()


def _close_workers() -> None:
    with _WORKERS_LOCK:
        workers = list(_WORKERS.values())
        _WORKERS.clear()
    for worker in workers:
        worker.close()


atexit.register(_close_workers)


def _configured_paths(config: dict) -> tuple[Path, Path]:
    flavor = str(config.get("qwen_server") or "mlx_vlm")
    python_key = "qwen_vlm_python" if flavor == "mlx_vlm" else "qwen_python"
    # Do not resolve the venv's ``bin/python`` symlink: executing its resolved
    # base-interpreter path loses the virtual environment and ``transformers``.
    python = Path(str(config.get(python_key) or "")).expanduser().absolute()
    # tokenizer 必須來自實際會載入的那份權重：不同版本的 chat template 不一定
    # 相同，用原檔的 tokenizer 去數別的模型會讓 context 預算失準。
    # 延遲 import：backends 會 import 這個模組，頂層 import 會循環。
    from .backends import _qwen_model_path
    model = _qwen_model_path(config).resolve()
    profile = config.get("_model_profile")
    if profile is not None and profile.mode == "enforce" and profile.model.backend == "qwen":
        from ..model_profiles import validate_local_identity
        validate_local_identity(profile)
        python = Path(profile.runtime.executable)
        model = Path(profile.model.tokenizer)
    if not python.is_file():
        raise RuntimeError(f"找不到 tokenizer Python：{python}")
    if not model.is_dir():
        raise RuntimeError(f"找不到 Qwen 模型目錄：{model}")
    if not (model / "tokenizer_config.json").is_file():
        raise RuntimeError(f"模型目錄沒有 tokenizer_config.json：{model}")
    return python, model


def _payload_digest(python: Path, model: Path, payload: dict) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                     separators=(",", ":")).encode("utf-8")
    digest = hashlib.sha256()
    digest.update(str(python).encode())
    digest.update(b"\0")
    digest.update(str(model).encode())
    digest.update(b"\0")
    digest.update(raw)
    return digest.hexdigest()


def count_chat_tokens(config: dict, messages: list[dict], *,
                      tools: list[dict] | None = None,
                      add_generation_prompt: bool = False,
                      chat_template_kwargs: dict | None = None,
                      blocking: bool = True) -> TokenCount:
    """Count a Qwen chat-template payload; images are placeholders, not vision tokens."""
    try:
        if not bool(config.get("qwen_exact_tokens", True)):
            raise RuntimeError("qwen_exact_tokens 已關閉")
        python, model = _configured_paths(config)
        payload = {
            "messages": messages,
            "tools": tools or [],
            "add_generation_prompt": bool(add_generation_prompt),
            "chat_template_kwargs": dict(chat_template_kwargs or {}),
        }
        profile = config.get("_model_profile")
        profile_identity = None
        if profile is not None and profile.model.backend == "qwen":
            from ..model_profiles import expected_sampling, observation, digest
            expected = expected_sampling(profile, {"chat_template_kwargs":payload["chat_template_kwargs"]})
            if profile.mode == "enforce":
                payload["chat_template_kwargs"] = expected["chat_template_kwargs"]
                profile_identity = digest([profile.runtime.fingerprint,
                    profile.model.tokenizer_fingerprint, profile.model.template_fingerprint])
            observer = config.get("_profile_observer")
            if callable(observer):
                observer(observation(profile, "tokenizer",
                    {"tokenizer":str(model), "runtime":str(python),
                     "template":payload["chat_template_kwargs"]},
                    {"tokenizer":profile.model.tokenizer, "runtime":profile.runtime.executable,
                     "template":expected["chat_template_kwargs"]}))
        cache_key = _payload_digest(python, model, payload)
        if profile_identity:
            cache_key += ":" + profile_identity
        with _CACHE_LOCK:
            cached = _CACHE.get(cache_key)
            if cached is not None:
                _CACHE.move_to_end(cache_key)
                return TokenCount(cached, True, "chat-template", "qwen-tokenizer")
        with _WORKERS_LOCK:
            identity = (str(python), str(model))
            worker = _WORKERS.get(identity)
            if worker is None:
                worker = _TokenizerWorker(python, model)
                _WORKERS[identity] = worker
        def count_once(timeout):
            if profile_identity is not None:
                return worker.count(payload, timeout, profile_identity=profile_identity)
            return worker.count(payload, timeout)
        try:
            timeout = max(0.5, min(30.0, float(
                config.get("qwen_tokenizer_timeout") or 5.0)))
        except (TypeError, ValueError):
            timeout = 5.0
        if not blocking:
            # TUI snapshot() runs on every repaint/keystroke.  The first tokenizer
            # load can take seconds, so doing it inline freezes input and even
            # makes /quit appear broken.  Warm the exact cache once in a daemon;
            # later repaints pick up the exact value.  Request preflight and
            # auto-compact keep using the blocking path.
            retry_error: str | None = None
            with _PENDING_LOCK:
                now = time.monotonic()
                expired = [key for key, (failed_at, _error)
                           in _ASYNC_FAILURES.items()
                           if now - failed_at >= _ASYNC_RETRY_SECONDS]
                for key in expired:
                    _ASYNC_FAILURES.pop(key, None)
                previous_failure = _ASYNC_FAILURES.get(cache_key)
                if previous_failure is not None:
                    failed_at, failed_error = previous_failure
                    if now - failed_at < _ASYNC_RETRY_SECONDS:
                        retry_error = failed_error
                    else:
                        _ASYNC_FAILURES.pop(cache_key, None)
                # One global warm-up is enough: tokenizer workers serialize their
                # requests anyway.  Limiting this to one daemon prevents rapid
                # conversation switching from building an unbounded thread queue.
                launch = not _PENDING and retry_error is None
                if launch:
                    _PENDING.add(cache_key)
            if launch:
                def warm() -> None:
                    try:
                        value = count_once(timeout)
                        with _CACHE_LOCK:
                            _CACHE[cache_key] = value
                            _CACHE.move_to_end(cache_key)
                            while len(_CACHE) > _CACHE_MAX:
                                _CACHE.popitem(last=False)
                        with _PENDING_LOCK:
                            _ASYNC_FAILURES.pop(cache_key, None)
                    except (OSError, RuntimeError, ValueError) as exc:
                        with _PENDING_LOCK:
                            _ASYNC_FAILURES[cache_key] = (
                                time.monotonic(), str(exc))
                            _ASYNC_FAILURES.move_to_end(cache_key)
                            while len(_ASYNC_FAILURES) > _CACHE_MAX:
                                _ASYNC_FAILURES.popitem(last=False)
                    finally:
                        with _PENDING_LOCK:
                            _PENDING.discard(cache_key)

                threading.Thread(target=warm, daemon=True,
                                 name="ccb-token-warm").start()
            chars = sum(_content_chars(message.get("content")) for message in messages)
            ratio = config.get("chars_per_token", DEFAULT_CHARS_PER_TOKEN)
            return TokenCount(estimate_tokens(chars, ratio), False,
                              "conversation-text", "character-estimate",
                              (f"精確 token 背景計數失敗，稍後重試：{retry_error}"
                               if retry_error else "精確 token 計數正在背景準備"))
        value = count_once(timeout)
        with _CACHE_LOCK:
            _CACHE[cache_key] = value
            _CACHE.move_to_end(cache_key)
            while len(_CACHE) > _CACHE_MAX:
                _CACHE.popitem(last=False)
        return TokenCount(value, True, "chat-template", "qwen-tokenizer")
    except (OSError, RuntimeError, ValueError) as exc:
        chars = sum(_content_chars(message.get("content")) for message in messages)
        ratio = config.get("chars_per_token", DEFAULT_CHARS_PER_TOKEN)
        return TokenCount(estimate_tokens(chars, ratio), False,
                          "conversation-text", "character-estimate", str(exc))


def _content_chars(content) -> int:
    if isinstance(content, str):
        return len(content)
    if isinstance(content, list):
        return sum(len(str(part.get("text") or "")) for part in content
                   if isinstance(part, dict))
    return 0


def conversation_messages(messages: list[dict]) -> list[dict]:
    """Convert persisted ccb messages to the roles used by Qwen history."""
    converted: list[dict] = []
    for item in messages:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "")
        if not text:
            continue
        role = "user" if item.get("role") in ("user", "summary") else "assistant"
        if item.get("role") == "summary":
            text = f"（先前 {item.get('covers', '?')} 則對話的摘要）\n{text}"
        converted.append({"role": role, "content": text})
    return converted


def message_counter(config: dict, *, blocking: bool = False):
    """Return ``counter(messages) -> TokenCount`` for the shared budget entry point.

    Non-blocking by default: a budget decision must never stall a turn waiting for
    the tokenizer helper. An unfinished count comes back labelled inexact, which is
    exactly what ``agent.budget.measure`` needs in order to say so.
    """
    local = dict(config)

    def _count(messages):
        return count_chat_tokens(local, list(messages or ()),
                                 add_generation_prompt=False,
                                 chat_template_kwargs={"enable_thinking": False},
                                 blocking=blocking)
    return _count


def conversation_images(messages, images_dir=None) -> int:
    """這段對話裡有幾張圖會進到請求。

    兩種來源：assistant 產生的圖（``images`` 欄位），以及使用者訊息文字裡指到的
    本機圖片路徑。後者要 lazy import ``backends``——那邊會 import 這個模組，
    模組層 import 會繞成一圈。
    """
    try:
        from .backends import find_message_images
    except ImportError:
        return 0
    total = 0
    for item in messages or ():
        if not isinstance(item, dict):
            continue
        if item.get("role") == "assistant":
            total += len(item.get("images") or [])
            continue
        try:
            total += len(find_message_images(str(item.get("text") or ""),
                                             images_dir=images_dir))
        except (OSError, ValueError):
            continue
    return total


def count_conversation(config: dict, messages: list[dict], *,
                       ratio: float = DEFAULT_CHARS_PER_TOKEN,
                       blocking: bool = True) -> TokenCount:
    local = dict(config)
    local["chars_per_token"] = ratio
    converted = conversation_messages(messages)
    images = conversation_images(messages, config.get("images_dir"))
    if not converted:
        return TokenCount(0, True, "chat-template", "empty-conversation",
                          image_count=images)
    count = count_chat_tokens(local, converted,
                              add_generation_prompt=False,
                              chat_template_kwargs={"enable_thinking": False},
                              blocking=blocking)
    # 這是**純文字**計數：chat template 看不到圖片前處理。把張數帶出去，
    # 讓介面說得出「另外還有 N 張圖沒算進這個數字」，而不是默默少算。
    return replace(count, image_count=images) if images else count
