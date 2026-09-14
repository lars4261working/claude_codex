"""後端 adapter：驅動 claude -p 與 codex exec，解析 JSONL 串流。

兩個 adapter 介面一致：

    run(prompt, model, session_id, cwd, options, on_event) -> dict
        回傳 {"text", "session_id", "ok", "error", "activities"}

    on_event(kind, payload)
        kind = "delta"（一段回覆文字）| "activity"（工具/指令活動，字串）

實測過的事件格式（2026-07，claude 2.1.x / codex 0.144.x）：

claude -p --output-format stream-json --verbose：
    {"type":"system","subtype":"init","session_id":"..."}
    {"type":"assistant","message":{"content":[{"type":"text","text":"..."} |
                                             {"type":"tool_use","name":"..."}]}}
    {"type":"result","subtype":"success","result":"...","is_error":false}

codex exec --json：
    {"type":"thread.started","thread_id":"..."}
    {"type":"item.completed","item":{"type":"agent_message","text":"..."}}
    {"type":"item.completed","item":{"type":"command_execution","command":"..."}}
    {"type":"turn.completed"} / {"type":"turn.failed",...} / {"type":"error",...}
"""

from __future__ import annotations

import atexit
import hashlib
import http.client
import json
import queue
import os
import re
import signal
import subprocess
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from ..agent import limits as agent_limits
from ..agent import checkpoint as checkpoint_mod
from ..agent import capability as capability_mod
from ..agent import mcp as mcp_mod
from ..agent import prompt as prompt_mod
from ..agent.client import ClientError, MlxClient, content_text
from ..agent.concurrency import (
    ClientRegistry,
    clamp_worker_concurrency,
    worker_request_gate,
)
from ..agent.loop import LoopConfig, run_agent_loop
from ..agent.ownership import PathOwnershipRegistry, TaskOwnership
from ..agent.read_versions import ReadVersionLedger
from ..agent.sandbox import NEED_EXEC, NEED_WRITE, Workspace
from ..agent.trajectory import (
    SafePointQueue,
    TraceStore,
    TrajectoryError,
    new_id as new_trajectory_id,
)
from ..agent.worker_runtime import QwenWorkerRuntime
from ..agent.workers import WorkerLimits
from ..agent.tools import (
    available_tools,
    openai_schema,
    select_tools_for_task,
    web_intents_for_task,
)
from .. import imagegen
from . import tokens as token_mod
from . import vision_digest
from ..config import (
    CODEX_GENERATED_IMAGES_DIR,
    control_plane_runtime_config,
    effort_value,
)
from ..launcher import find_claude, find_codex
from ..model_profiles import (ProfileError, bind_dispatch, observation,
                              validate_local_identity)

# stop() 送出 SIGTERM 後，等這麼久還沒結束就升級 SIGKILL
_KILL_GRACE_SEC = 3

_IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".gif")


def _effort(options: dict, backend: str) -> str:
    """這回合要用的思考強度；空字串代表不帶參數。

    白名單在 config.EFFORT_SETTINGS。這裡再過一次而不是信任呼叫端，是因為
    這個值最後會進 argv：無論它是從設定檔、網頁 body 還是舊版 options 來的，
    只有白名單內的值才會被送出去。
    """
    key = {"claude": "claude_effort", "codex": "codex_effort"}[backend]
    return effort_value({key: options.get(key)}, backend)


def _native_dispatch(options, backend, model, on_event):
    bound, profile = bind_dispatch(options, backend, model)
    if profile is None:
        return bound, model
    expected = {"model":profile.wire_model, "effort":profile.wire_effort}
    if profile.mode == "enforce":
        model = profile.wire_model
    actual = {"model":model, "effort":_effort(bound, backend) or None}
    on_event("model_profile", profile.reference())
    on_event("profile_observation", observation(profile, "native-argv", actual, expected))
    for reason in profile.reasons:
        on_event("activity", "模型能力：" + reason)
    return bound, model


def _scan_generated_images(since: float) -> list[str]:
    """回傳 codex 在 since（epoch 秒）之後生成的圖片絕對路徑（舊到新）。

    ccb chat 一次只跑一則訊息（busy 單工），所以「這段期間的新圖」就是這回合的。
    """
    root = CODEX_GENERATED_IMAGES_DIR
    if not root.is_dir():
        return []
    found = []
    for path in root.rglob("*"):
        if path.suffix.lower() in _IMAGE_EXTS and path.is_file():
            try:
                mtime = path.stat().st_mtime
            except OSError:
                continue
            if mtime >= since - 1:   # 減 1 秒緩衝，避免時鐘精度誤差漏抓
                found.append((mtime, str(path)))
    found.sort()
    return [p for _, p in found]


class BackendError(Exception):
    """CLI 無法啟動（執行檔或工作目錄不存在等）；run() 會轉成失敗 dict。"""


class _CLIBackend:
    """共通：子行程管理與 JSONL 逐行解析。"""

    def __init__(self):
        self.proc: subprocess.Popen | None = None
        self._stopped = False
        self._lock = threading.Lock()
        self._scopes = []

    def stop(self) -> None:
        with self._lock:
            self._stopped = True
            scopes = tuple(self._scopes)
        for scope in scopes:
            scope.cancel()

    @staticmethod
    def _signal_group(proc: subprocess.Popen, sig: int) -> None:
        """Compatibility hook for the separately owned MLX service manager.

        Both owners spawn a new session, so the acquired group is the root PID.
        Never look up a different group after the root has already exited.
        """
        if getattr(proc, "_ccb_group_gone", False) is True:
            return
        try:
            if os.name == "posix":
                os.killpg(proc.pid, sig)
            elif proc.poll() is None:
                proc.send_signal(sig)
        except ProcessLookupError:
            proc._ccb_group_gone = True
        except OSError:
            pass

    def cleanup_report(self):
        from ..jobs.records import CleanupReport
        with self._lock:
            reports = [scope.cleanup_report() for scope in self._scopes]
        return CleanupReport(
            "native-cli", scope="process-group",
            handles_released=all(r.handles_released for r in reports),
            pipes_drained=all(r.pipes_drained for r in reports),
            threads_quiescent=all(r.threads_quiescent for r in reports),
            acquired=any(r.acquired for r in reports),
            gaps=("native-harness-internal-resources-not-observable",
                  "setsid-or-daemon-escape-not-contained"))

    def _run_cli(self, cmd: list[str], cwd, parse_line, on_event) -> tuple[int, str]:
        """Preserve native JSONL semantics, with bounded buffers and owned cleanup."""
        from ..jobs.manager import child_job, ResourceLease
        from ..jobs.processes import ProcessRequest, ProcessScope
        scope = ProcessScope(ProcessRequest(tuple(cmd), Path(cwd), producer="native-cli",
                                            output_bytes=16384))
        incoming = queue.Queue(maxsize=256)
        overflow = threading.Event()
        pending = bytearray()

        def receive(label, chunk):
            if label == "stdout":
                try:
                    incoming.put_nowait(chunk)
                except queue.Full:
                    overflow.set()
                    scope.cancel()

        def parse_pending(*, final=False):
            while b"\n" in pending or (final and pending):
                line, separator, rest = pending.partition(b"\n")
                pending[:] = rest if separator else b""
                try:
                    record = json.loads(line.decode("utf-8", "replace"))
                    if isinstance(record, dict):
                        parse_line(record, on_event)
                except Exception:
                    pass  # An observer cannot bypass process cleanup.
            if len(pending) > 4 * 1024 * 1024:
                overflow.set()
                pending.clear()
                scope.cancel()

        with child_job("native-cli") as job:
            if job is not None:
                job.attach(ResourceLease("native-cli", scope.cleanup_report, scope.cancel))
            with self._lock:
                self._scopes.append(scope)
                if self._stopped:
                    scope.cancel()
            try:
                if scope.cancel_event.is_set() or (job and job.cancelled):
                    self._stopped = True
                    return -15, "已由使用者停止"
                proc = scope.start_interactive(on_chunk=receive)
                proc.stdin.close()  # Native CLIs receive the same immediate EOF.
                self.proc = proc
                while not scope.cancel_event.is_set():
                    try:
                        pending.extend(incoming.get(timeout=.02))
                        parse_pending()
                    except queue.Empty:
                        if proc.poll() is not None:
                            break
                if scope.cancel_event.is_set() and not overflow.is_set():
                    self._stopped = True
            except OSError as exc:
                raise BackendError(f"無法啟動：{exc}") from exc
            finally:
                scope.close_interactive()
            while not incoming.empty():
                pending.extend(incoming.get_nowait())
                parse_pending()
            parse_pending(final=True)
            if overflow.is_set():
                raise BackendError("CLI JSONL 輸出超過有界接收上限")
            if not scope.cleanup_report().released:
                raise BackendError("CLI 行程已返回，但資源清理尚未確認")
            tail = scope._captures["stderr"].snapshot()["text"].splitlines()[-8:]
            return proc.returncode, "\n".join(tail)


class ClaudeBackend(_CLIBackend):
    name = "claude"

    def run(self, prompt: str, model: str | None, session_id: str | None,
            cwd, options: dict, on_event) -> dict:
        try:
            options, model = _native_dispatch(options, self.name, model, on_event)
        except ProfileError as exc:
            return _fail(str(exc))
        binary = find_claude()
        if not binary:
            return _fail("找不到 claude 執行檔")

        cmd = [binary, "-p", "--output-format", "stream-json", "--verbose"]
        if model:
            cmd += ["--model", model]
        effort = _effort(options, "claude")
        if effort:
            cmd += ["--effort", effort]
        if session_id:
            cmd += ["--resume", session_id]
        permission = options.get("permission")
        if permission and permission != "default":
            cmd += ["--permission-mode", permission]
        cmd += ["--", prompt]   # "--" 讓開頭是 "-" 的訊息不被當成旗標

        state = {"sid": session_id, "chunks": [], "result": None,
                 "is_error": False, "activities": [], "started": False,
                 "usage": {}, "rate_limit": {}}

        def parse(record, emit):
            rtype = record.get("type")
            if rtype == "system" and record.get("subtype") == "init":
                state["sid"] = record.get("session_id") or state["sid"]
                state["started"] = True
            elif rtype == "rate_limit_event":
                # claude -p 會回報 5 小時窗的狀態與重置時間（無百分比）
                state["rate_limit"] = record.get("rate_limit_info") or {}
            elif rtype == "assistant":
                for block in (record.get("message") or {}).get("content") or []:
                    if block.get("type") == "text" and block.get("text"):
                        state["chunks"].append(block["text"])
                        emit("delta", block["text"])
                    elif block.get("type") == "tool_use":
                        note = f"使用工具：{block.get('name', '?')}"
                        state["activities"].append(note)
                        emit("activity", note)
            elif rtype == "result":
                state["result"] = record.get("result")
                state["is_error"] = bool(record.get("is_error"))
                u = record.get("usage") or {}
                state["usage"] = {
                    "input": (u.get("input_tokens", 0)
                              + u.get("cache_read_input_tokens", 0)
                              + u.get("cache_creation_input_tokens", 0)),
                    "output": u.get("output_tokens", 0),
                    "cost": record.get("total_cost_usd") or 0.0,
                }

        try:
            code, stderr_tail = self._run_cli(cmd, cwd, parse, on_event)
        except BackendError as exc:
            return _fail(f"claude {exc}", sid=state["sid"])

        text = "\n\n".join(state["chunks"]) or (state["result"] or "")
        resume_failed = bool(session_id) and not state["started"]
        if self._stopped:
            return _fail("已由使用者停止", text=text, sid=state["sid"],
                         activities=state["activities"])
        if code != 0 or state["is_error"]:
            detail = state["result"] or stderr_tail or f"claude 結束碼 {code}"
            return _fail(detail, text=text, sid=state["sid"],
                         activities=state["activities"], resume_failed=resume_failed)
        return {"text": text, "session_id": state["sid"], "ok": True,
                "error": None, "activities": state["activities"],
                "resume_failed": False, "images": [], "usage": state["usage"],
                "rate_limit": state["rate_limit"]}


class CodexBackend(_CLIBackend):
    name = "codex"

    def run(self, prompt: str, model: str | None, session_id: str | None,
            cwd, options: dict, on_event) -> dict:
        try:
            options, model = _native_dispatch(options, self.name, model, on_event)
        except ProfileError as exc:
            return _fail(str(exc))
        binary = find_codex()
        if not binary:
            return _fail("找不到 codex 執行檔")

        # codex 把單獨的 "-" 位置參數解讀為「從 stdin 讀」，而我們的 stdin 是
        # DEVNULL（等於空 prompt）；補一個空白讓它維持字面訊息。
        prompt = "- " if prompt == "-" else prompt

        # 全域選項要放在 resume 子指令之前（clap 的父層旗標規則）
        cmd = [binary, "exec", "--json", "--skip-git-repo-check",
               "-C", str(cwd), "-s", options.get("sandbox") or "read-only"]
        if model:
            cmd += ["-m", model]
        effort = _effort(options, "codex")
        if effort:
            # -c 的值先被當 TOML 解析，帶引號才會穩定落在字串型別（裸字會
            # 解析失敗後退回字面字串，能動但不該依賴那條路）。
            cmd += ["-c", f'model_reasoning_effort="{effort}"']
        if session_id:
            cmd += ["resume", session_id, "--", prompt]
        else:
            cmd += ["--", prompt]   # "--" 讓開頭是 "-" 的訊息不被當成旗標

        # completed / fatal 是「這回合成敗」的權威訊號（turn.completed / turn.failed）；
        # 裸 error 事件多半是可重試的暫時性連線錯誤（codex 會自動重連後成功），
        # 只在整回合沒完成時才拿它當失敗原因，避免把成功回合誤判成失敗。
        state = {"sid": session_id, "chunks": [], "fatal": None,
                 "transient": None, "activities": [], "started": False,
                 "completed": False, "usage": {}}

        def parse(record, emit):
            rtype = record.get("type", "")
            if rtype == "thread.started":
                state["sid"] = record.get("thread_id") or state["sid"]
                state["started"] = True
            elif rtype == "turn.completed":
                state["completed"] = True
                u = record.get("usage") or {}
                state["usage"] = {
                    "input": u.get("input_tokens", 0) + u.get("cached_input_tokens", 0),
                    "output": u.get("output_tokens", 0),
                    "cost": 0.0,   # Codex Max plan 不提供費用
                }
            elif rtype == "item.completed":
                item = record.get("item") or {}
                itype = item.get("type")
                if itype == "agent_message" and item.get("text"):
                    state["chunks"].append(item["text"])
                    emit("delta", item["text"])
                elif itype == "command_execution":
                    note = f"執行指令：{item.get('command', '?')}"
                    state["activities"].append(note)
                    emit("activity", note)
                elif itype in ("file_change", "patch_apply"):
                    note = "修改檔案"
                    state["activities"].append(note)
                    emit("activity", note)
            elif rtype in ("turn.failed", "thread.error"):
                err_obj = record.get("error") or {}
                state["fatal"] = (err_obj.get("message") if isinstance(err_obj, dict)
                                  else None) or record.get("message") or "codex 回合失敗"
            elif rtype == "error":
                # 暫時性錯誤：先記著，只有整回合沒完成才會浮上來當失敗原因
                err_obj = record.get("error") or {}
                msg = (err_obj.get("message") if isinstance(err_obj, dict) else None)
                state["transient"] = msg or record.get("message") or "codex 連線錯誤（已重試）"

        started_at = time.time()
        try:
            code, stderr_tail = self._run_cli(cmd, cwd, parse, on_event)
        except BackendError as exc:
            return _fail(f"codex {exc}", sid=state["sid"])

        text = "\n\n".join(state["chunks"])
        resume_failed = bool(session_id) and not state["started"]
        if self._stopped:
            return _fail("已由使用者停止", text=text, sid=state["sid"],
                         activities=state["activities"])
        # 失敗判定：明確的 turn.failed、或非零退出、或「回合沒完成且有暫時性錯誤」
        failed = state["fatal"] or code != 0 or (
            not state["completed"] and state["transient"])
        if failed:
            detail = (state["fatal"] or state["transient"] or stderr_tail
                      or f"codex 結束碼 {code}")
            return _fail(detail, text=text, sid=state["sid"],
                         activities=state["activities"], resume_failed=resume_failed)

        # 抓 codex 這回合用 imagegen 技能生成的圖，讓 UI 能顯示
        images = _scan_generated_images(started_at)
        for img in images:
            on_event("image", img)
        return {"text": text, "session_id": state["sid"], "ok": True,
                "error": None, "activities": state["activities"],
                "resume_failed": False, "images": images, "usage": state["usage"]}


# ---------------------------------------------------------------- 本機 Qwen / MLX

# 訊息裡的圖片路徑。
#
# **不能用「切詞再看每個 token」**：中文句子沒有空白，`看看'/a/cat.png'，還有…`
# 會整段黏成一個 token，末尾修掉標點也修不乾淨。所以直接掃「以圖片副檔名結尾的
# 路徑」，遇到空白、引號或中文標點就停。
#
# 要求至少有一個 `/`：把檔案拖進終端機貼出來的一定是絕對路徑，而句子裡出現的
# 「logo.png」這種字樣多半只是在講事情，不是要你去看那個檔。
_IMAGE_PATH = re.compile(
    r"(?:~|\.{1,2})?/(?:\\ |[^\s'\"`<>|「」『』（）()，,。；;：:])+"
    r"\.(?:png|jpe?g|webp|gif|bmp)", re.IGNORECASE)


# ccb 自己印出來的圖片行長這樣：`🖼 圖片：<對話 id>/<檔名>.png`。使用者會直接把
# 那一段複製進下一則訊息（實際發生過），所以要認得這種**對話相對**路徑。
# 樣式刻意收緊到「一段十六進位 id ／ 一個檔名」，不放寬一般的相對路徑——
# 那會讓句子裡任何帶斜線的字串都變成候選。
_CONV_IMAGE = re.compile(
    r"\b[0-9a-f]{6,}/(?:\\ |[^\s'\"`<>|「」『』（）()，,。；;：:])+"
    r"\.(?:png|jpe?g|webp|gif|bmp)", re.IGNORECASE)


def find_message_images(text: str, limit: int = 4,
                        images_dir=None) -> list[Path]:
    """從訊息裡撈出**真的存在**的圖片路徑。

    使用者要 Qwen 看圖的方式就是把圖拖進終端機——貼進來的是一個路徑
    （R-U19 已經確保這種訊息送得到後端，這裡才輪得到把它變成圖）。

    只收存在的檔案：不存在就不是要看的圖，硬送過去只會讓推論層拋例外。
    """
    found: list[Path] = []
    seen: set[str] = set()

    def take(raw: str, base=None) -> bool:
        token = raw.replace("\\ ", " ")
        if token in seen:
            return False
        seen.add(token)
        try:
            path = Path(token).expanduser()
            if base is not None:
                path = Path(base) / token
        except (OSError, ValueError, RuntimeError):
            return False
        if path.is_file() and path not in found:
            found.append(path)
        return len(found) >= limit

    for match in _IMAGE_PATH.finditer(text or ""):
        if take(match.group(0)):
            return found
    if images_dir:
        # `<對話 id>/<檔名>` 只有相對於對話的圖片目錄才有意義
        for match in _CONV_IMAGE.finditer(text or ""):
            if take(match.group(0), base=images_dir):
                return found
    return found



def _bound_images(cfg, paths, *, activity, force_original: bool = False):
    """送圖之前把長邊壓到上限，並在活動列講出**實際送出去的是什麼**。

    每一條失敗路徑都退回原檔——縮不動不該讓回合失敗，但也不能不講：使用者只會
    看到「很慢」，不會知道送出去的是一張 4032×3024。
    """
    from .. import image_bounds

    paths = list(paths or [])
    if not paths:
        return paths
    edge = image_bounds.clamp_edge(cfg.get("qwen_image_max_edge"))
    images_dir = cfg.get("images_dir")
    cache_dir = Path(images_dir) / ".bounded" if images_dir else None
    image_root = cfg.get("image_root")
    pillow = (Path(image_root).expanduser() / ".venv" / "bin" / "python"
              if image_root else None)

    sent = []
    for path in paths:
        bounded = image_bounds.bound_image(
            path, max_edge=edge, cache_dir=cache_dir,
            pillow_python=pillow, force_original=force_original)
        activity("圖片 " + bounded.describe)
        sent.append(bounded.send)
    return sent


def _record_vision_digest(client, images, question: str, *, activity,
                          key_source=None):
    """回合結束後，把這一輪看過的圖記成一段有界描述。

    `images` 是**實際送給模型看的**那份（可能是縮過的副本）；`key_source` 是
    使用者訊息裡的**原始**路徑。兩者一定要分開：追問時 `find_message_images`
    從歷史文字撈出來的是原始路徑，拿副本去算鍵就永遠對不起來——大圖的描述會
    記了卻查不到，白付一次模型呼叫。

    失敗完全靜默降級：digest 只是省下之後的重複 prefill，拿不到就是下次照舊
    重附原圖。**絕不能讓它影響已經完成的回答**——使用者要的是那個答案，
    不是這個最佳化。
    """
    from ..agent.client import ClientError

    keys = list(key_source) if key_source else list(images)
    # 只在**單張圖**時記。lookup 要求每一張都有描述才肯用（半套投影比沒有更
    # 危險），所以多圖時記第一張等於永遠命中不了，白付一次模型呼叫。一段文字
    # 要同時代替好幾張圖，本來也不可靠。
    if len(images) != 1 or len(keys) != 1:
        return {}
    try:
        out = client.stream(
            [build_user_message(vision_digest.instruction(question), images)],
            sampling={"max_tokens": 640, "temperature": 0.3,
                      "chat_template_kwargs": {"enable_thinking": False}})
    except (ClientError, OSError, ValueError):
        return {}
    entry = vision_digest.record(getattr(out, "text", ""), question=question,
                                 name=Path(keys[0]).name)
    if not entry:
        return {}
    activity(f"已記下這張圖的描述（{len(entry['text'])} 字），"
             "之後的追問可以不必重送原圖")
    return {vision_digest.image_key(keys[0]): entry}


def build_user_message(prompt: str, images: list[Path]) -> dict:
    """有圖就組成 parts 陣列；沒有就維持單純的字串。

    路徑直接送——mlx_vlm 的 `load_image()` 收得下本機路徑、data URI 與 http(s)。
    server 跟 ccb 在同一台機器上，沒有必要把幾 MB 的 base64 塞進每一次請求。
    """
    if not images:
        return {"role": "user", "content": prompt}
    content: list[dict] = [{"type": "text", "text": prompt}]
    content += [{"type": "image_url", "image_url": {"url": str(path)}}
                for path in images]
    return {"role": "user", "content": content}


def release_qwen_weights(cfg: dict) -> bool:
    """請 MLX server 放掉權重，但**不關掉 server**。放掉了回 True。

    這是「回合中途也能做」的騰記憶體方式：mlx_vlm 有 `/unload` 端點，權重放掉
    之後 server 還活著，下一次對話請求會自己重新載入。跟 `/unload` 指令那條路
    （直接殺掉行程）不同，這個是可逆的，所以工具跑到一半也能用。

    mlx_lm 沒有這個端點，回 False 讓呼叫端知道沒騰到。
    """
    if _server_flavor(cfg) != "mlx_vlm":
        return False
    from ..jobs.services import idle_service
    try:
        host, port, prefix = _qwen_endpoint(str(cfg.get("qwen_base_url") or ""))
        with idle_service((host, port, prefix)) as allowed:
            if not allowed:
                return False
            conn = http.client.HTTPConnection(host, port, timeout=30)
            try:
                conn.request("POST", f"{prefix}/unload", body=b"",
                             headers={"Content-Length": "0"})
                response = conn.getresponse()
                body = response.read(512)
                return response.status == 200 and b'"success"' in body
            finally:
                conn.close()
    except (BackendError, OSError, http.client.HTTPException, TimeoutError):
        return False


# 由 qwen_vlm_python（mlx-vlm 的 venv）執行的 server 啟動器，見 vlm_launcher.py。
_VLM_LAUNCHER = Path(__file__).with_name("vlm_launcher.py")

# 權重版本 → 存放路徑的設定 key。前三個是 Qwen3.8-27B 的量化，flash_next 是
# 另一顆模型（Qwen3.8-Flash-Next MoE）；順序就是設定面板的顯示順序。
from ..config import MODEL_VARIANTS, VARIANT_DISPLAY


def _model_variant(cfg: dict) -> str:
    """正規化設定面板的權重選項；舊設定與拼錯都安全退回原檔。"""
    value = str(cfg.get("qwen_model_variant") or "original").strip().lower()
    return value if value in MODEL_VARIANTS else "original"


def variant_display(cfg: dict) -> tuple[str, str]:
    """目前權重版本的 (顯示名稱, 磁碟量)。"""
    return VARIANT_DISPLAY[_model_variant(cfg)]


def variant_model_name(cfg: dict) -> str:
    """目前權重版本的顯示名稱，給狀態列與模型選單用。"""
    return variant_display(cfg)[0]


def _qwen_model_path(cfg: dict) -> Path:
    key = MODEL_VARIANTS[_model_variant(cfg)]
    return Path(str(cfg.get(key) or "")).expanduser()


def _server_flavor(cfg: dict) -> str:
    """Qwen 用哪個推論後端跑。

    權重版本只改變 MLX 模型目錄，不改推論後端。`mlx_lm` 只載語言部分，
    `mlx_vlm` 載完整權重並保留看圖能力。
    """
    value = str(cfg.get("qwen_server") or "mlx_lm").strip().lower()
    return "mlx_vlm" if value == "mlx_vlm" else "mlx_lm"


def _cfg_int(value, default: int, minimum: int = 1, maximum: int | None = None) -> int:
    try:
        out = int(value)
    except (TypeError, ValueError):
        out = default
    out = max(minimum, out)
    return min(out, maximum) if maximum is not None else out


def _cfg_float(value, default: float, minimum: float = 0.0,
               maximum: float | None = None) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        out = default
    out = max(minimum, out)
    return min(out, maximum) if maximum is not None else out


def _cfg_bool(value, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() not in ("0", "false", "no", "off", "")
    return default if value is None else bool(value)


def _qwen_endpoint(base_url: str) -> tuple[str, int, str]:
    """解析且限制為本機 HTTP endpoint，避免把對話意外送往外部主機。"""
    parsed = urlsplit(base_url)
    host = parsed.hostname or ""
    if parsed.scheme != "http" or host not in ("127.0.0.1", "localhost", "::1"):
        raise BackendError("Qwen qwen_base_url 必須是本機 http://127.0.0.1 位址")
    try:
        port = parsed.port or 80
    except ValueError as exc:
        raise BackendError(f"Qwen URL 埠號錯誤：{exc}") from exc
    return host, port, parsed.path.rstrip("/")


# 兩個推論後端的健康回應不一樣：
#   mlx_lm   {"status":"ok"}
#   mlx_vlm  {"status":"healthy","loaded_model":…,"loaded_tool_parser":…}
_HEALTHY = ("ok", "healthy")


def _qwen_health(base_url: str, timeout: float = 1.0) -> bool:
    """服務起來了沒。

    **不能只看 HTTP 200**：那個埠上可能是別的東西在回話。但也不能寫死某一家的
    字串——原本判斷 `b'"ok"' in body`，換成 mlx_vlm（回 `"healthy"`）之後這個
    檢查就永遠不會通過：畫面停在「回覆中…」，server log 全是 /health 沒有一次
    對話請求，看起來像模型卡死，其實請求根本沒送出去。
    """
    try:
        host, port, prefix = _qwen_endpoint(base_url)
        conn = http.client.HTTPConnection(host, port, timeout=timeout)
        conn.request("GET", f"{prefix}/health")
        response = conn.getresponse()
        body = response.read(1024)
        conn.close()
        if response.status != 200:
            return False
        try:
            status = str(json.loads(body.decode("utf-8", "replace")).get("status"))
        except (ValueError, AttributeError):
            status = ""
        return status.lower() in _HEALTHY
    except (BackendError, OSError, http.client.HTTPException, TimeoutError):
        return False


class _QwenServerManager:
    """整個 ccb 行程共用一個本機 Qwen server；模型只載入一次。"""

    def __init__(self):
        self.proc: subprocess.Popen | None = None
        self._key = None
        self._owned = False
        self._log_file = None
        self._log_path: Path | None = None
        self._lock = threading.Lock()
        # Fail closed until ensure() has either started a capped server or
        # identified an external server (whose native cap cannot be proven).
        self._effective_request_concurrency = 1
        self._native_request_concurrency = 1
        self._native_concurrency_verified = False
        self._concurrency_source = "unavailable"
        self._flavor: str | None = None

    def _set_concurrency_locked(self, cap: int, *, verified: bool,
                                source: str, flavor: str | None,
                                native_cap: int | None = None) -> int:
        effective = clamp_worker_concurrency(cap)
        if native_cap is not None:
            self._native_request_concurrency = clamp_worker_concurrency(native_cap)
        self._effective_request_concurrency = effective
        self._native_concurrency_verified = bool(verified)
        self._concurrency_source = str(source)
        self._flavor = flavor
        worker_request_gate().configure(effective)
        return effective

    def _record_external_locked(self, flavor: str) -> None:
        # /health for both installed flavors omits their startup concurrency
        # arguments.  An already-running service is therefore never advertised
        # as two-request-safe merely because the installed package supports it.
        self._set_concurrency_locked(
            1, verified=False, source="external-unverified", flavor=flavor,
            native_cap=1)

    def concurrency_status(self) -> dict:
        with self._lock:
            return {
                "effective_request_concurrency": self._effective_request_concurrency,
                "native_request_concurrency": self._native_request_concurrency,
                "native_concurrency_verified": self._native_concurrency_verified,
                "concurrency_source": self._concurrency_source,
                "server_flavor": self._flavor,
                "worker_gate": worker_request_gate().snapshot(),
            }

    @staticmethod
    def _raise_if_stopped(stop_event: threading.Event | None) -> None:
        if stop_event is not None and stop_event.is_set():
            raise BackendError("Qwen 服務啟動已由使用者停止")

    @contextmanager
    def _ensure_lock(self, stop_event: threading.Event | None):
        """Acquire the startup lock without hiding a turn cancellation."""
        while not self._lock.acquire(timeout=0.1):
            self._raise_if_stopped(stop_event)
        try:
            self._raise_if_stopped(stop_event)
            yield
        finally:
            self._lock.release()

    def ensure(self, cfg: dict, *,
               stop_event: threading.Event | None = None) -> tuple[str, bool]:
        """確保服務可用，回傳 (base_url, 是否由本次呼叫新啟動)。"""
        self._raise_if_stopped(stop_event)
        base_url = str(cfg.get("qwen_base_url") or "http://127.0.0.1:8766").rstrip("/")
        host, port, _ = _qwen_endpoint(base_url)
        flavor = _server_flavor(cfg)
        variant = _model_variant(cfg)
        request_concurrency = clamp_worker_concurrency(
            cfg.get("qwen_worker_request_concurrency"), 2)
        auto_start = _cfg_bool(cfg.get("qwen_auto_start"), True)
        model_path = _qwen_model_path(cfg)
        key_name = "qwen_vlm_python" if flavor == "mlx_vlm" else "qwen_python"
        runtime_path = Path(str(cfg.get(key_name) or "")).expanduser()
        key = (base_url, str(model_path.resolve()), str(runtime_path.resolve()),
               flavor, request_concurrency)
        if _qwen_health(base_url):
            with self._ensure_lock(stop_event):
                owned = bool(self.proc and self._owned and self.proc.poll() is None)
                if not owned:
                    self._record_external_locked(flavor)
                    return base_url, False
                if self._key == key:
                    self._set_concurrency_locked(
                        min(request_concurrency, self._native_request_concurrency),
                        verified=True, source="ccb-owned-live", flavor=flavor)
                    return base_url, False
                # A healthy process owned by ccb is authoritative only for the
                # exact startup tuple which created it.  Never relabel model,
                # flavor, interpreter, or native cap after config drift.
                if not auto_start:
                    raise BackendError(
                        "現有 ccb-owned Qwen 服務與要求的啟動設定不一致；"
                        "qwen_auto_start=false，因此保留現有服務且拒絕切換。")
                self._raise_if_stopped(stop_event)
                self._shutdown_locked()
        if not auto_start:
            raise BackendError(f"連不上 Qwen 本機模型服務：{base_url}")

        if not model_path.is_dir():
            label = {"original": "原始", "mlx_8bit": "MLX 8-bit",
                     "mlx_6bit": "MLX 6-bit"}[variant]
            raise BackendError(
                f"找不到 Qwen {label} 模型目錄：{model_path}；"
                "請先轉換模型，或在 .ai-shared/config.json 修正對應路徑")
        if not runtime_path.is_file():
            raise BackendError(
                f"找不到 {flavor} 的 Python：{runtime_path}"
                + ("（設定 qwen_vlm_python，或把 qwen_server 改回 mlx_lm）"
                   if flavor == "mlx_vlm" else ""))

        with self._ensure_lock(stop_event):
            if _qwen_health(base_url):
                owned = bool(self.proc and self._owned and self.proc.poll() is None)
                if not owned:
                    self._record_external_locked(flavor)
                    return base_url, False
                if self._key == key:
                    self._set_concurrency_locked(
                        min(request_concurrency, self._native_request_concurrency),
                        verified=True, source="ccb-owned-live", flavor=flavor)
                    return base_url, False
                if not auto_start:
                    raise BackendError(
                        "現有 ccb-owned Qwen 服務與要求的啟動設定不一致；"
                        "qwen_auto_start=false，因此保留現有服務且拒絕切換。")
                self._raise_if_stopped(stop_event)
                self._shutdown_locked()
            # 有行程卻沒有健康回應：不論設定是否相同都先乾淨重啟，避免
            # 同一個 port 上留下半啟動／卡死的 mlx_lm server。
            if self.proc and self.proc.poll() is None:
                self._raise_if_stopped(stop_event)
                self._shutdown_locked()

            # 這個 --max-tokens 只是「請求沒帶 max_tokens 時的預設值」
            # （mlx_lm server.py:1169-1172 每次請求都會覆寫它），但上下限要跟
            # QwenBackend.run() 送出的那組一致，免得使用者把 qwen_max_tokens
            # 調到 4096 以上時，服務端與請求端顯示的數字對不起來。
            max_tokens = _cfg_int(cfg.get("qwen_max_tokens"), 2048, 1, 32768)
            temperature = _cfg_float(cfg.get("qwen_temperature"), 0.7, 0.0, 5.0)
            top_p = _cfg_float(cfg.get("qwen_top_p"), 0.95, 0.0, 1.0)
            top_k = _cfg_int(cfg.get("qwen_top_k"), 20, 0, 1000)
            thinking = _cfg_bool(cfg.get("qwen_enable_thinking"), False)
            bind = "127.0.0.1" if host == "localhost" else host
            if flavor == "mlx_vlm":
                # mlx_vlm 載完整權重（含視覺塔），所以看得了圖。它沒有
                # --temp/--top-p/--top-k/--chat-template-args——取樣一律逐次請求帶，
                # 思考開關也是頂層欄位（見 client.to_vlm_sampling）。
                #
                # 不直接跑 `-m mlx_vlm.server`，而是經過 vlm_launcher：有些
                # checkpoint 的 RMSNorm weight 未 zero-center，直接用上游實作會
                # 靜默輸出亂碼。launcher 讀 checkpoint 自己判斷，其餘參數原樣轉發。
                cmd = [
                    str(runtime_path), str(_VLM_LAUNCHER),
                    "--model", str(model_path),
                    "--host", bind,
                    "--port", str(port),
                    "--max-tokens", str(max_tokens),
                    "--max-num-seqs", str(request_concurrency),
                    "--log-level", "WARNING",
                ]
                if thinking:
                    cmd.append("--enable-thinking")
            else:
                chat_args = json.dumps({"enable_thinking": thinking})
                cmd = [
                    str(runtime_path), "-m", "mlx_lm", "server",
                    "--model", str(model_path),
                    "--host", bind,
                    "--port", str(port),
                    "--max-tokens", str(max_tokens),
                    "--temp", str(temperature),
                    "--top-p", str(top_p),
                    "--top-k", str(top_k),
                    "--chat-template-args", chat_args,
                    "--decode-concurrency", str(request_concurrency),
                    "--prompt-concurrency", str(request_concurrency),
                    "--log-level", "WARNING",
                ]
            self._raise_if_stopped(stop_event)
            self._log_path = Path(tempfile.gettempdir()) / f"ccb-qwen-{port}.log"
            try:
                self._log_file = self._log_path.open("a", encoding="utf-8")
                self.proc = subprocess.Popen(
                    cmd, cwd=str(model_path.parent), stdin=subprocess.DEVNULL,
                    stdout=self._log_file, stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
            except (OSError, PermissionError) as exc:
                # `Popen` evaluates before assigning to `self.proc`.  If a
                # previously healthy owned server exited on its own, a spawn
                # failure here would otherwise retain that dead process plus
                # its stale verified concurrency cap.  Reset every ownership
                # and concurrency field just like the early-exit/timeout paths.
                self._shutdown_locked()
                raise BackendError(f"無法啟動 {flavor} server：{exc}") from exc
            self._key = key
            self._owned = True

            if stop_event is not None and stop_event.is_set():
                self._shutdown_locked()
                raise BackendError("Qwen 服務啟動已由使用者停止")

            timeout = _cfg_int(cfg.get("qwen_start_timeout"), 180, 5, 900)
            deadline = time.time() + timeout
            while time.time() < deadline:
                if stop_event is not None and stop_event.is_set():
                    self._shutdown_locked()
                    raise BackendError("Qwen 服務啟動已由使用者停止")
                if _qwen_health(base_url):
                    self._set_concurrency_locked(
                        request_concurrency, verified=True,
                        source="ccb-owned", flavor=flavor,
                        native_cap=request_concurrency)
                    return base_url, True
                if self.proc.poll() is not None:
                    detail = self._log_tail()
                    self._shutdown_locked()
                    raise BackendError(f"{flavor} server 啟動失敗" +
                                       (f"：{detail}" if detail else ""))
                if stop_event is None:
                    time.sleep(0.25)
                else:
                    stop_event.wait(0.25)

            detail = self._log_tail()
            self._shutdown_locked()
            raise BackendError(f"{flavor} server 在 {timeout} 秒內未就緒" +
                               (f"：{detail}" if detail else ""))

    def _log_tail(self) -> str:
        try:
            if self._log_file:
                self._log_file.flush()
            if self._log_path and self._log_path.is_file():
                lines = self._log_path.read_text(
                    encoding="utf-8", errors="replace").splitlines()
                return " | ".join(lines[-4:])
        except OSError:
            pass
        return ""

    def _close_log(self) -> None:
        if self._log_file:
            try:
                self._log_file.close()
            except OSError:
                pass
        self._log_file = None

    def _shutdown_locked(self) -> None:
        from ..jobs.services import idle_service
        with idle_service() as allowed:
            if not allowed:
                raise BackendError("模型仍有執行中的請求，不能關閉或切換服務")
            self._shutdown_owned_locked()

    def _shutdown_owned_locked(self) -> None:
        proc = self.proc
        if proc and self._owned and proc.poll() is None:
            _CLIBackend._signal_group(proc, signal.SIGTERM)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                _CLIBackend._signal_group(proc, signal.SIGKILL)
                try:
                    proc.wait(timeout=3)
                except (subprocess.TimeoutExpired, KeyboardInterrupt):
                    pass
            except KeyboardInterrupt:
                # 使用者在關閉過程中又按了 Ctrl+C。這裡不能就這樣放手——
                # 那會留下一個吃著 52 GB 的孤兒行程。直接 SIGKILL 收尾。
                _CLIBackend._signal_group(proc, signal.SIGKILL)
        self.proc = None
        self._key = None
        self._owned = False
        self._close_log()
        self._set_concurrency_locked(
            1, verified=False, source="unavailable", flavor=None,
            native_cap=1)

    def shutdown(self) -> None:
        """關閉服務。這支會被 atexit 呼叫，所以必須擋下所有例外——
        在 atexit 裡拋例外只會印一堆 traceback，而模型行程照樣活著。"""
        # 清理期間直接把 SIGINT 關掉。只靠 try/except 擋不住連按——
        # 例外處理器本身跑到一半也會再被打斷，結果就是留下一個吃 52 GB 的
        # 孤兒行程，外加一大坨沒人看得懂的 traceback。
        previous = None
        try:
            previous = signal.signal(signal.SIGINT, signal.SIG_IGN)
        except (ValueError, OSError):            # 非主執行緒時不能設 handler
            previous = None
        try:
            with self._lock:
                self._shutdown_locked()
        except BackendError:
            return False
        except Exception:                        # noqa: BLE001
            proc = self.proc
            if proc and self._owned and proc.poll() is None:
                _CLIBackend._signal_group(proc, signal.SIGKILL)
        finally:
            if previous is not None:
                try:
                    signal.signal(signal.SIGINT, previous)
                except (ValueError, OSError):
                    pass


    def status(self) -> dict:
        """目前這個行程有沒有自己啟動 mlx 服務、它吃多少記憶體。"""
        proc = self.proc
        alive = bool(proc and self._owned and proc.poll() is None)
        rss = 0
        if alive:
            try:
                out = subprocess.run(["ps", "-o", "rss=", "-p", str(proc.pid)],
                                     capture_output=True, text=True, timeout=3)
                rss = int((out.stdout or "0").strip() or 0) * 1024
            except (OSError, ValueError, subprocess.SubprocessError):
                rss = 0
        with self._lock:
            concurrency = {
                "effective_request_concurrency": self._effective_request_concurrency,
                "native_request_concurrency": self._native_request_concurrency,
                "native_concurrency_verified": self._native_concurrency_verified,
                "concurrency_source": self._concurrency_source,
                "server_flavor": self._flavor,
            }
        return {"running": alive, "pid": proc.pid if alive else None, "rss": rss,
                **concurrency, "worker_gate": worker_request_gate().snapshot()}


_QWEN_MANAGER = _QwenServerManager()


def qwen_status() -> dict:
    return _QWEN_MANAGER.status()


def unload_qwen() -> dict:
    """關掉本機模型服務，釋放記憶體。下次用到 Qwen 會自動重新載入。

    存在的理由：Qwen3.8-27B 一旦載入就常駐 50 GB，就算閒著也佔著。
    要跑別的 MLX 工作（例如 Qwen-Image 生圖要 39 GB）時，
    以前只能整個關掉 ccb——現在可以只卸模型、保留對話。
    """
    from ..jobs.services import idle_service
    with idle_service() as allowed:
        before = _QWEN_MANAGER.status()
        if not allowed:
            return {**before, "unload_blocked": True}
        _QWEN_MANAGER.shutdown()
        return before
atexit.register(_QWEN_MANAGER.shutdown)



def _tool_output_dir(cfg, workspace):
    """這個對話專屬的完整工具輸出目錄；對話被刪除時一併清掉。

    對話 id 會變成磁碟上的目錄名，所以走跟 trajectory 一樣的那條驗證：沒通過
    就回 None，改用工作區層級的預設位置。那裡同樣有界，只是不跟著單一對話走。
    """
    cid = str(cfg.get("conversation_id") or "")
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", cid) is None:
        return None
    return Path(workspace.root) / ".ai-shared" / "chat" / "tool-output" / cid


class QwenBackend:
    """本機 Qwen3.8 後端：MLX 串流 + 工具層 + agentic 迴圈。

    跟 Claude / Codex 後端的根本差別：那兩個是「把 prompt 丟給一個本身就有
    完整 harness 的 CLI」，ccb 只負責交接上下文；Qwen 這邊 **harness 就是
    我們自己**——工具、權限、截斷、收斂全都在 ccb/agent/ 裡。

    一個回合的流程：
        確保 mlx 服務在 → 組系統提示詞（含專案記憶）→ 把歷史轉成 role 訊息
        → run_agent_loop（模型↔工具來回，直到它給出最終回答）

    工具層可用 config 的 qwen_tools=false 關掉，關掉後行為等同舊版純對話。
    """

    name = "qwen"

    def __init__(self):
        self._clients = ClientRegistry()

    @property
    def client_registry(self) -> ClientRegistry:
        """Registry shared by the parent request and future writable workers."""
        return self._clients

    def stop(self) -> None:
        """中斷 parent/worker 串流並清理 worker；保留已載入模型服務。"""
        self._clients.stop()

    def cleanup_report(self):
        return self._clients.cleanup_report()

    def run(self, prompt: str, model: str | None, session_id: str | None,
            cwd, options: dict, on_event) -> dict:
        cfg = dict(options.get("qwen") or {})
        for key in ("model_capabilities_mode", "model_capability_metadata", "_model_profile"):
            if key in options:
                cfg[key] = options[key]
        try:
            cfg, profile = bind_dispatch(cfg, "qwen", purpose=options.get("_model_purpose", "turn"))
        except ProfileError as exc:
            return _fail(str(exc))
        options = {**options, "qwen": cfg}
        for key in ("qwen_tool_registry_mode", "qwen_process_sandbox"):
            if cfg.get(key) is None:
                cfg[key] = "legacy"
        self._clients.set_join_timeout(cfg.get("qwen_worker_stop_join_timeout", 5))
        from ..agent.tool_runtime import validate_mode
        from ..agent.tool_registry import RegistryError
        from ..agent.process_sandbox import validate_mode as validate_sandbox_mode, SandboxError
        try:
            validate_mode(cfg["qwen_tool_registry_mode"])
            validate_sandbox_mode(cfg["qwen_process_sandbox"], cfg["qwen_tool_registry_mode"])
        except (RegistryError, SandboxError) as exc:
            return _fail(str(exc))
        if not self._clients.begin_turn():
            if self._clients.stopped:
                return _fail("已由使用者停止")
            return _fail("上一個 Qwen 回合仍在執行或清理中，請稍後再試")
        try:
            return self._run_started_turn(
                prompt, model, session_id, cwd, options, on_event)
        finally:
            self._clients.end_turn()

    def _run_started_turn(self, prompt: str, model: str | None,
                          session_id: str | None, cwd, options: dict,
                          on_event) -> dict:
        cfg = options.get("qwen") or {}
        control_plane = control_plane_runtime_config(
            cfg, cohort_key=(str(cfg.get("conversation_id") or "")
                             + "\0" + str(prompt)))
        image_cfg = options.get("image") or {}
        resume_requested = bool(cfg.get("resume_requested"))
        resume_raw = cfg.get("resume_checkpoint")
        resume_state = checkpoint_mod.restore_checkpoint(resume_raw)
        if resume_requested and resume_state is None:
            return _fail("目前沒有有效的未完成 Qwen 任務可續跑；請直接描述新任務")
        # 一開頭就決定用哪個推論後端：底下組訊息、挑 model 欄位都要看它
        flavor = _server_flavor(cfg)
        activities: list[str] = []

        def emit(kind: str, payload: str) -> None:
            try:
                on_event(kind, payload)
            except Exception:                    # noqa: BLE001
                pass

        def activity(note: str) -> None:
            activities.append(note)
            emit("activity", note)

        profile = cfg.get("_model_profile")
        if profile is not None:
            cfg["_profile_observer"] = lambda row: emit("profile_observation", row)
            emit("model_profile", profile.reference())
            for reason in profile.reasons:
                activity("模型能力：" + reason)

        rollout = control_plane["rollout"]
        if rollout["rollback"]:
            activity("Qwen control plane 已切到 rollback；保留本機軌跡 sidecar，"
                     "停用主動 enforcement/status/escalation/conflict 控制")
        elif rollout["enforcement_requested"]:
            state = "納入" if rollout["effective_enforcement"] else "未納入"
            activity(
                f"Qwen trajectory enforcement canary：{state}"
                f"（bucket={rollout['cohort_bucket']}，"
                f"門檻={rollout['canary_percent']}%）")

        if self._clients.stopped:
            return _fail("已由使用者停止")

        # ---------------------------------------------------- 工作區與工具
        root = Path(cwd) if cwd else Path.cwd()
        try:
            workspace = Workspace(
                root,
                permission=str(cfg.get("qwen_permission") or "workspace-write"),
                allow_network=_cfg_bool(cfg.get("qwen_allow_network"), False),
                allow_web=_cfg_bool(cfg.get("qwen_web_access"), False),
                extra_denylist=[str(x) for x in (cfg.get("qwen_bash_denylist") or [])
                                if isinstance(x, str)],
                extra_roots=[str(x) for x in (cfg.get("qwen_extra_roots") or [])
                             if isinstance(x, str)])
        except (OSError, ValueError) as exc:
            return _fail(f"Qwen 無法建立工作區 {root}：{exc}", activities=activities)

        images_dir = cfg.get("images_dir")
        images = find_message_images(prompt, images_dir=images_dir)
        if images and profile is not None and profile.mode == "enforce" and profile.image_input is False:
            return _fail("所選模型／推論後端明確不支援圖片輸入；請切換支援看圖的版本與 mlx_vlm",
                         activities=activities)
        has_image_context = bool(images)
        if resume_state and not has_image_context:
            for item in reversed(cfg.get("history") or []):
                if isinstance(item, dict) and item.get("role") == "user" \
                        and find_message_images(str(item.get("content") or ""),
                                                images_dir=images_dir):
                    has_image_context = True
                    break
        tools_on = _cfg_bool(cfg.get("qwen_tools"), True)
        names = cfg.get("qwen_tool_names")
        explicit_tools = isinstance(names, list) and bool(names)
        requested_web_tools = bool(explicit_tools and
                                   {"web_search", "read_webpage", "download_file"}
                                   & {str(name) for name in names})
        writable_workers_on = bool(
            tools_on
            and _cfg_bool(cfg.get("qwen_writable_workers"), True)
            and workspace.allows(NEED_WRITE)
        )
        specs = (available_tools(workspace,
                                 [str(n) for n in names] if explicit_tools
                                 else None,
                                 include_writable_workers=writable_workers_on)
                 if tools_on else [])
        if not _cfg_bool(cfg.get("qwen_explore"), True):
            specs = [spec for spec in specs if spec.name != "explore"]
        # 沒設定、或環境根本不在了，就不要把工具端出去——端一個一定失敗的工具
        # 給模型，它會花好幾輪去試，然後才發現做不到。
        if cfg.get("ask") is None:
            # 問不了就不要把工具端出去，不然它會問了以後拿到一句錯誤
            specs = [spec for spec in specs if spec.name != "ask_user"]
        selection_text = resume_state.question if resume_state else prompt
        path_preflights = capability_mod.preflight_explicit_paths(
            workspace, selection_text)
        image_paths = set()
        for image_path in images:
            try:
                image_paths.add(str(image_path.resolve()))
            except (OSError, RuntimeError, ValueError):
                pass
        # Explicitly attached image paths are authorized through the image
        # ingestion boundary and are not workspace mutation targets.
        path_preflights = tuple(
            item for item in path_preflights if item.path not in image_paths)
        for item in path_preflights:
            activity("路徑預檢：" + item.message)
        blocking_paths = [
            item for item in path_preflights
            if item.status in {"out-of-scope", "permission-denied", "invalid"}
            or (item.status == "not-found" and not item.writable)
        ]
        if blocking_paths:
            first = blocking_paths[0]
            action = (
                f"請先用 /scope {Path(first.path).parent} 加入唯讀範圍"
                if first.status == "out-of-scope" and first.path else
                "請修正路徑或檔案權限後重試")
            return _fail(
                f"Qwen 路徑預檢未通過（{first.status}）：{first.message}。{action}。"
                "我沒有載入模型，也沒有把未讀取的路徑當成已分析。",
                activities=activities,
                completion={
                    "tool_pack": "path-preflight-denied",
                    "task_completed": False,
                    "outcome": "blocked",
                    "missing_effects": ["path_access"],
                    "path_preflight": [item.to_dict()
                                       for item in path_preflights],
                })
        mask_requested = bool(has_image_context and re.search(
            r"(?:遮罩|蒙版|mask(?:ed)?|inpaint|局部重繪|局部重画)",
            selection_text, re.IGNORECASE))
        edit_requested = bool(has_image_context and re.search(
            r"(?:改成|換成|修改|編輯|重繪|移除|加上|保留|edit|retouch|replace|remove)",
            selection_text, re.IGNORECASE))
        generate_ready = bool(imagegen.find_runner(image_cfg.get("image_root") or ""))
        edit_ready = bool(imagegen.find_edit_runner(image_cfg.get("image_root") or ""))
        masked_edit_ready = bool(imagegen.find_masked_edit_runner(
            image_cfg.get("image_root") or ""))
        if mask_requested and not masked_edit_ready:
            activity("這則訊息要求 Qwen 遮罩局部改圖，但圖片環境或 latent-mask bridge 不完整；"
                     "不會退回文生圖、只做輸出合成或 FLUX")
            return _fail(
                "這個專案找不到可用的 Qwen 遮罩改圖 bridge。請確認 image_root 內"
                "已安裝 mflux 0.19.x 與 mflux-generate-qwen-edit，並保留 repo 內的 "
                "qwen_masked_edit_runner.py；不會改用 FLUX。",
                activities=activities,
            )
        if edit_requested and not mask_requested and not edit_ready:
            activity("這則訊息要求編輯附圖，但找不到 Qwen-Image-Edit runner；"
                     "不會把重畫一張說成已在原圖上修改")
            return _fail(
                "這個專案找不到 Qwen-Image-Edit runner，無法執行原圖編輯。"
                "請確認 image_root 內已安裝 mflux-generate-qwen-edit；"
                "純文字重畫不會被當成已改圖。",
                activities=activities,
            )
        elif not generate_ready and not (
                has_image_context and (edit_ready or masked_edit_ready)):
            specs = [spec for spec in specs if spec.name != "generate_image"]
            image_cfg = {}
        catalog_specs = list(specs)
        if not tools_on:
            tool_pack = "off"
        elif explicit_tools:
            tool_pack = "manual"
        elif _cfg_bool(cfg.get("qwen_dynamic_tools"), True):
            tool_pack, specs = select_tools_for_task(
                specs, selection_text,
                has_images=has_image_context)
        else:
            tool_pack = "full"

        accessible_paths = [item for item in path_preflights if item.accessible]
        audit_contract = None
        if accessible_paths and not tools_on:
            return _fail(
                "這則訊息指定了可讀取的本機路徑，但 qwen_tools 目前關閉。"
                "請開啟工具層後重試；我沒有載入模型或假裝讀過該路徑。",
                activities=activities,
                completion={
                    "tool_pack": "path-tools-disabled",
                    "task_completed": False,
                    "outcome": "blocked",
                    "missing_effects": ["local_read_capability"],
                    "path_preflight": [item.to_dict()
                                       for item in path_preflights],
                })
        if accessible_paths and not explicit_tools:
            path_write = bool(re.search(
                r"(?:修改|修復|改寫|寫入|新增|刪除|edit|modify|fix|write|create|delete)",
                selection_text, re.IGNORECASE))
            wanted = {
                "read_file", "read_document", "list_dir", "glob_files",
                "search_text", "git_status", "git_diff", "explore",
            }
            if path_write:
                wanted |= {"write_file", "edit_file", "edit_document",
                           "apply_patch", "run_tests"}
            routed = [spec for spec in catalog_specs if spec.name in wanted]
            if routed:
                specs = routed
                tool_pack = "path-write" if path_write else "path-read"
            if not path_write and re.search(
                    r"(?:分析|研究|稽核|審查|找.*bug|audit|review|investigate)",
                    selection_text, re.IGNORECASE):
                declared = [str(item.path) for item in accessible_paths
                            if item.path]
                identity = hashlib.sha256(
                    "\n".join(sorted(declared)).encode("utf-8")).hexdigest()[:20]
                audit_contract = {
                    "target_id": f"path-{identity}",
                    "target_kind": "filesystem-scope",
                    "declared_scope": declared,
                    "exclusions": [],
                    "budgets": {
                        "max_files": 100, "max_seconds": _cfg_int(
                            cfg.get("qwen_turn_timeout"),
                            agent_limits.DEFAULT_TURN_TIMEOUT, 10, 7200),
                        "max_findings": 50,
                    },
                }

        capability_broker = None
        if tools_on and control_plane["qwen_capability_escalation"]:
            capability_broker = capability_mod.CapabilityBroker(
                workspace, catalog_specs, initial=specs,
                explicit_allowlist=([str(name) for name in names]
                                    if explicit_tools else None))
            specs = list(specs) + [capability_broker.tool_spec()]
            tool_pack += "+escalation"

        # MCP is an explicit, disabled-by-default connector boundary.  Discovery
        # starts only configured argv (never model-supplied shell), closes those
        # short-lived sessions immediately, and exposes namespaced allowlisted
        # tools.  Actual execution gets a separate lazy per-turn session.
        mcp_runtime = None
        if tools_on and _cfg_bool(cfg.get("qwen_mcp_enabled"), False):
            if not workspace.allows(NEED_EXEC):
                activity("MCP connector 需要啟動外部行程；read-only 模式不會探索或暴露 MCP 工具")
            else:
                discovery = mcp_mod.discover(
                    cfg, workspace.root,
                    should_stop=lambda: self._clients.stopped)
                for diagnostic in discovery.diagnostics:
                    activity(diagnostic)
                explicit_names = ({str(name) for name in names}
                                  if explicit_tools else None)
                include_all_mcp = bool(
                    not _cfg_bool(cfg.get("qwen_dynamic_tools"), True)
                    or tool_pack == "full")
                selected_mcp = mcp_mod.select_relevant(
                    discovery.tools, selection_text,
                    include_all=include_all_mcp,
                    explicit_names=explicit_names)
                if selected_mcp:
                    mcp_runtime = mcp_mod.MCPRuntime(
                        discovery,
                        should_stop=lambda: self._clients.stopped,
                        emit_activity=activity)
                    specs.extend(mcp_mod.build_tool_specs(mcp_runtime, selected_mcp))
                    if tool_pack not in ("manual", "full"):
                        tool_pack += "+mcp"
                    activity("MCP 動態工具：" +
                             "、".join(tool.exposed_name for tool in selected_mcp))
                elif discovery.tools:
                    activity("MCP 已探索，但本回合意圖未命中 connector 工具；不注入 schema")
        web_research_needed, web_download_needed = web_intents_for_task(
            selection_text)
        available_names = {spec.name for spec in specs}
        web_unavailable = bool(
            (web_research_needed
             and not {"web_search", "read_webpage"} <= available_names)
            or (web_download_needed and "download_file" not in available_names)
        )
        if web_unavailable:
            if not workspace.allow_web:
                reason = ("qwen_web_access 目前關閉；請在設定面板開啟受控 Web")
            elif not tools_on:
                reason = ("qwen_tools 目前關閉；請開啟 Qwen 工具層")
            elif web_download_needed and not workspace.allows(NEED_WRITE):
                reason = ("下載需要 workspace-write 權限；請調整 Qwen 工具權限")
            else:
                reason = ("所需工具未包含在 qwen_tool_names allowlist；請調整工具清單")
            activity(f"這個要求需要尚未開放的 Web 工具（{reason}）；"
                     "我不會用模型記憶冒充已查過最新來源或已下載")
            if tools_on:
                activity(f"工具層啟用（{workspace.permission}；pack=web-disabled）："
                         "（這回合不注入工具）")
            return _fail(
                f"這個要求需要尚未開放的 Web 工具，無法驗證或下載。{reason}。"
                "我沒有呼叫模型，因此不會用既有記憶冒充最新資料或已查來源。",
                activities=activities,
                completion={"tool_pack": "web-disabled",
                            "task_completed": False,
                            "missing_effects": ["web_access"]},
            )
        if requested_web_tools and not workspace.allow_web:
            # A manual allowlist may name disabled tools even for a non-Web
            # conversation.  Report the mismatch without blocking ordinary chat.
            activity("qwen_tool_names 包含 Web 工具，但 qwen_web_access 目前關閉；"
                     "這回合不會暴露那些工具")
        if tools_on:
            activity(f"工具層啟用（{workspace.permission}；pack={tool_pack}）："
                     + ("、".join(spec.name for spec in specs)
                        if specs else "（這回合不注入工具）"))

        # ---------------------------------------------------- 系統提示詞
        extra = str(cfg.get("qwen_system_prompt") or "").strip()
        if cfg.get("history_has_other_ai"):
            extra = ("歷史訊息中以【】開頭的 assistant 內容是**其他 AI**"
                     "（Claude / Codex）的回覆，不是你說過的話；"
                     "你自己回答時不要加這種標記。\n" + extra).strip()
        try:
            system = prompt_mod.build_system_prompt(
                workspace.root,
                permission=workspace.permission,
                allow_network=workspace.allow_network,
                allow_web=workspace.allow_web,
                tool_names=[spec.name for spec in specs],
                extra=extra,
                include_memory=_cfg_bool(cfg.get("qwen_project_memory"), True),
                extra_roots=workspace.extra_roots)
        except OSError as exc:
            return _fail(f"Qwen 無法組系統提示詞：{exc}", activities=activities)

        if images and flavor == "mlx_vlm":
            activity("附上圖片給模型看：" + "、".join(p.name for p in images))
        elif images:
            # 有圖卻看不了，要講清楚為什麼，不然使用者只會覺得它在瞎掰
            activity(f"訊息裡有 {len(images)} 張圖，但目前的推論後端（mlx_lm）"
                     "不載視覺塔、看不了圖——把 qwen_server 設成 mlx_vlm 才行")
            images = []

        history = [item for item in (cfg.get("history") or [])
                   if isinstance(item, dict)
                   and item.get("role") in ("user", "assistant")
                   and item.get("content")]
        # 這一則沒帶圖時，把「最近一則帶圖的歷史訊息」的圖重新附上。
        #
        # 不這樣做的話，追問（「繼續」「再改一下」）等於把圖收走了：模型手上只剩
        # 一個檔案路徑，只好用 run_bash 去 file / ls / 讀像素——實際發生過，
        # 12 輪全花在這上面。
        #
        # **只補最近一則、而且只在這一則沒帶圖時補**：每則都補會讓同一張圖被重送
        # 很多次（prefill 很貴）；這一則自己帶了圖，就是使用者換了要談的東西。
        carry = -1
        digest_records: list[dict] = []
        if flavor == "mlx_vlm" and not images:
            for index in range(len(history) - 1, -1, -1):
                if history[index]["role"] != "user":
                    continue
                older_paths = find_message_images(
                    str(history[index]["content"]), images_dir=images_dir)
                if not older_paths:
                    continue
                carry = index
                # 記過描述、而且這一則問的不是需要真圖的細節時，改用描述。
                # 判斷刻意保守：重看一次只是慢，看著不完整的描述回答是錯的。
                if _cfg_bool(cfg.get("qwen_vision_digest"), True) \
                        and not vision_digest.needs_real_image(prompt):
                    digest_records = vision_digest.lookup(
                        cfg.get("vision_digests"), older_paths)
                break

        # 使用者這一則明講要原圖時，這一則就不套上限——猜錯的代價不對稱：
        # 誤判成要原圖只是慢一點，誤判成不要則是把他要看的細節縮掉了。
        from .. import image_bounds as _image_bounds
        keep_original = _image_bounds.wants_original(prompt)

        messages: list[dict] = [{"role": "system", "content": system}]
        for index, item in enumerate(history):
            text = str(item["content"])
            if index == carry and digest_records:
                # 有損投影，所以一定要講出來——答案變模糊時使用者才知道為什麼。
                activity(vision_digest.activity_line(digest_records))
                messages.append({
                    "role": "user",
                    "content": text + "\n\n"
                    + vision_digest.as_message_text(digest_records)})
            elif index == carry:
                older = find_message_images(text, images_dir=images_dir)
                activity("沿用先前訊息裡的圖片："
                         + "、".join(path.name for path in older))
                older = _bound_images(cfg, older, activity=activity,
                                      force_original=keep_original)
                messages.append(build_user_message(text, older))
            else:
                messages.append({"role": item["role"], "content": text})
        sent_images = _bound_images(cfg, images, activity=activity,
                                    force_original=keep_original)
        messages.append(build_user_message(prompt, sent_images))
        # 保留送出的文字字元數，用真實 prompt usage 校準 tokenizer/helper
        # 暫時不可用時的「明示估算」；正常狀況改由 Qwen tokenizer 精確計數。
        sent_chars = sum(len(content_text(m.get("content"))) for m in messages)

        # ---------------------------------------------------- 取樣與迴圈設定
        max_tokens = _cfg_int(cfg.get("qwen_max_tokens"), 2048, 1, 32768)
        final_max_tokens = _cfg_int(cfg.get("qwen_final_max_tokens"),
                                    agent_limits.FINAL_MAX_TOKENS, 1, 32768)
        sampling = {
            "max_tokens": max_tokens,
            "temperature": _cfg_float(cfg.get("qwen_temperature"), 0.7, 0.0, 5.0),
            "top_p": _cfg_float(cfg.get("qwen_top_p"), 0.95, 0.0, 1.0),
            "top_k": _cfg_int(cfg.get("qwen_top_k"), 20, 0, 1000),
            "chat_template_kwargs": _chat_template_kwargs(cfg),
        }
        request_schema = openai_schema(specs) if specs else None
        if profile is not None:
            try:
                validate_local_identity(profile)
            except ProfileError as exc:
                return _fail(str(exc), activities=activities)
        token_preflight = token_mod.count_chat_tokens(
            cfg, messages, tools=request_schema, add_generation_prompt=True,
            chat_template_kwargs=sampling["chat_template_kwargs"])
        preflight_tokens = token_preflight.tokens
        preflight_scope = token_preflight.scope
        if (profile is not None and profile.mode == "enforce" and token_preflight.exact
                and profile.context_tokens and preflight_tokens > profile.context_tokens):
            return _fail(f"請求文字／工具模板 {preflight_tokens:,} tokens 超過有效輸入上限 "
                         f"{profile.context_tokens:,}；請先壓縮對話或縮小輸入", activities=activities)
        request_has_images = any(
            isinstance(message.get("content"), list)
            and any(isinstance(part, dict)
                    and part.get("type") in ("image_url", "input_image")
                    for part in message["content"])
            for message in messages)
        if token_preflight.exact and not request_has_images:
            activity(f"Qwen 完整請求 token 預檢：{preflight_tokens:,}（精確；"
                     "含系統提示、歷史與工具 schema）")
        elif token_preflight.exact:
            activity(f"Qwen 文字／工具模板：{preflight_tokens:,} tokens（精確；"
                     "尚不含圖片展開）")
        else:
            activity("Qwen tokenizer 預檢不可用；本回合先用明確標示的估算，"
                     f"模型完成後仍以伺服器 usage 為準（{token_preflight.error}）")
        trajectory_journal = None
        trajectory_blobs = None
        if control_plane["qwen_trajectory_journal"]:
            conversation_id = str(cfg.get("conversation_id") or "")
            if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}",
                            conversation_id) is None:
                conversation_id = new_trajectory_id("conversation")
            trace_root = Path(str(cfg.get("trace_root") or
                                  (workspace.root / ".ai-shared" / "chat" /
                                   "traces")))
            try:
                trace_store = TraceStore(trace_root)
                trajectory_journal = trace_store.journal(conversation_id)
                trajectory_blobs = trace_store.blobs(
                    conversation_id,
                    max_bytes=control_plane["qwen_trace_max_mb"] * 1024 * 1024)
            except (OSError, TrajectoryError) as exc:
                if control_plane["qwen_trajectory_enforce"]:
                    return _fail(
                        f"Qwen 軌跡日誌初始化失敗：{type(exc).__name__}：{exc}",
                        activities=activities)
                activity("Qwen 軌跡日誌暫時不可用；本回合以 shadow fallback "
                         f"繼續（{type(exc).__name__}：{exc}）")

        control_events = cfg.get("control_events")
        if not isinstance(control_events, SafePointQueue):
            control_events = SafePointQueue()


        turn_context_tokens = _cfg_int(cfg.get('qwen_context_tokens'), 0, 0)
        loop_config = LoopConfig(
            tool_registry_mode=cfg.get("qwen_tool_registry_mode") or "legacy",
            process_sandbox_mode=cfg.get("qwen_process_sandbox") or "legacy",
            process_sandbox_provider=cfg.get("qwen_sandbox_provider") or "native",
            process_sandbox_image=cfg.get("qwen_sandbox_image") or "localhost/ccb-shell:1",
            process_sandbox_connection=cfg.get("qwen_sandbox_connection") or "",
            # 下限是 0（不限輪數），不是 1——寫 1 的話 0 會被夾成 1，
            # 「不限」變成「只跑一輪」
            max_iterations=_cfg_int(cfg.get("qwen_max_iterations"),
                                    agent_limits.DEFAULT_MAX_ITERATIONS, 0,
                                    agent_limits.MAX_ITERATIONS_CEILING),
            turn_timeout=_cfg_int(cfg.get("qwen_turn_timeout"),
                                  agent_limits.DEFAULT_TURN_TIMEOUT, 10, 7200),
            tool_budget_chars=_cfg_int(cfg.get("qwen_tool_budget_chars"),
                                       agent_limits.TURN_TOOL_BUDGET_CHARS, 1000),
            result_max_chars=_cfg_int(cfg.get("qwen_tool_output_chars"),
                                      agent_limits.TOOL_RESULT_MAX_CHARS, 500),
            bash_timeout=_cfg_int(cfg.get("qwen_bash_timeout"),
                                  agent_limits.BASH_DEFAULT_TIMEOUT, 1,
                                  agent_limits.BASH_MAX_TIMEOUT),
            sampling=sampling,
            show_thinking=_cfg_bool(cfg.get("qwen_show_thinking"), True),
            context_budget_chars=_cfg_int(cfg.get("qwen_context_chars"),
                                          agent_limits.CONTEXT_BUDGET_CHARS, 8000),
            final_max_tokens=final_max_tokens,
            compact_notes=_cfg_bool(cfg.get("qwen_compact_notes"), True),
            full_access_confirm=_cfg_bool(
                cfg.get("qwen_full_access_confirm"), True),
            explore_iterations=_cfg_int(cfg.get("qwen_explore_iterations"),
                                        agent_limits.EXPLORE_MAX_ITERATIONS, 1, 20),
            image_config=dict(image_cfg),
            ask=cfg.get("ask"),
            # 算圖前把 LLM 權重放掉；mlx_vlm 的 /unload 是可逆的，所以回合中途
            # 也能用（mlx_lm 沒有這個端點，release_qwen_weights 會回 False）
            free_memory=(lambda: release_qwen_weights(cfg)),
            ask_timeout=_cfg_int(cfg.get("qwen_ask_timeout"),
                                 agent_limits.DEFAULT_ASK_TIMEOUT, 10, 3600),
            tool_pack=tool_pack,
            checkpoint=cfg.get("checkpoint"),
            resume_checkpoint=resume_raw if resume_state else None,
            trajectory_journal=trajectory_journal,
            trajectory_blobs=trajectory_blobs,
            trajectory_enforce=control_plane["qwen_trajectory_enforce"],
            trace_capture_raw=control_plane["qwen_trace_capture_raw"],
            trace_inline_chars=control_plane["qwen_trace_inline_chars"],
            trace_retention_days=control_plane["qwen_trace_retention_days"],
            trace_max_bytes=control_plane["qwen_trace_max_mb"] * 1024 * 1024,
            control_events=control_events,
            status_v2=control_plane["qwen_status_v2"],
            original_goal=prompt,
            capability_broker=capability_broker,
            audit_contract=audit_contract,
            tool_output_dir=_tool_output_dir(cfg, workspace),
            # 回合上下文預算：qwen_context_tokens 有設才以 token 計價，
            # 並把計數器注入 agent 層（分層是單向的，迴圈不 import chat）。
            context_budget_tokens=turn_context_tokens,
            token_counter=(token_mod.message_counter(cfg)
                           if turn_context_tokens else None),
        )

        # ---------------------------------------------------- 跑迴圈
        # 所有 capability/runner/path preflight 都通過後才啟動 54 GB 服務；
        # 明知做不到的 Web/edit 任務不該先讓使用者等模型載入。
        if self._clients.stopped:
            return _fail("已由使用者停止", activities=activities)
        try:
            if profile is not None:
                validate_local_identity(profile)
            base_url, started = _QWEN_MANAGER.ensure(
                cfg, stop_event=self._clients.stop_event)
        except (BackendError, ProfileError) as exc:
            if self._clients.stopped:
                return _fail("已由使用者停止", activities=activities)
            return _fail(f"Qwen {exc}", activities=activities)
        if started:
            name, size = variant_display(cfg)
            activity(f"MLX 服務已啟動；首次回覆正在載入 {name}（{size}）")
        concurrency = _QWEN_MANAGER.concurrency_status()
        if writable_workers_on:
            cap = concurrency["effective_request_concurrency"]
            native = "已驗證原生上限" if concurrency["native_concurrency_verified"] \
                else "外部服務上限未驗證，保守降為 1"
            activity(f"可寫入 worker request concurrency：effective={cap}（{native}）")
        if self._clients.stopped:
            return _fail("已由使用者停止", activities=activities)
        # mlx_vlm 是拿 model 欄位去認模型的，要送**目前版本**的權重路徑；
        # 送死的 qwen_model_path 等於不管選了什麼都指回原檔。
        model_field = (str(_qwen_model_path(cfg)) if flavor == "mlx_vlm"
                       else "default_model")

        def make_client() -> MlxClient:
            client = MlxClient(
                base_url, flavor=flavor,
                # mlx_vlm 是拿 model 欄位去載模型的，要送真正的權重路徑
                model=model_field,
                idle_timeout=control_plane["qwen_stream_idle_timeout"])
            client.model_profile = profile
            client.profile_observer = lambda row: emit("profile_observation", row)
            if profile is not None and profile.mode == "enforce":
                client.profile_token_counter = lambda messages, tools, sampling: token_mod.count_chat_tokens(
                    cfg, messages, tools=tools, add_generation_prompt=True,
                    chat_template_kwargs=(sampling or {}).get("chat_template_kwargs"))
            return client

        worker_runtime = None
        if writable_workers_on:
            worker_limits = WorkerLimits(
                max_workers=_cfg_int(
                    cfg.get("qwen_worker_max_workers"), 2, 1, 2),
                patch_max_bytes=_cfg_int(
                    cfg.get("qwen_worker_patch_chars"), 200_000,
                    1_024, 1_048_576),
                result_max_bytes=_cfg_int(
                    cfg.get("qwen_worker_result_chars"), 300_000,
                    1_024, 1_048_576),
            )
            worker_timeout = _cfg_int(
                cfg.get("qwen_worker_timeout"), 900, 10, 3600)
            worker_runtime = QwenWorkerRuntime(
                workspace.root, client_factory=make_client,
                client_registry=self._clients, parent_config=loop_config,
                emit=emit, worker_limits=worker_limits,
                worker_timeout=worker_timeout)
            loop_config.worker_launcher = worker_runtime.launch
            loop_config.worker_merger = worker_runtime.merge

        try:
            client = make_client()
        except ClientError as exc:
            return _fail(f"Qwen {exc}", activities=activities)
        if request_has_images and flavor == "mlx_vlm" \
                and _cfg_bool(cfg.get("qwen_exact_tokens"), True):
            try:
                preflight_tokens = client.count_input_tokens(
                    messages, tools=request_schema, sampling=sampling)
                preflight_scope = "complete-request-with-images"
                if (profile is not None and profile.mode == "enforce" and profile.context_tokens
                        and preflight_tokens > profile.context_tokens):
                    return _fail(f"含圖片的請求 {preflight_tokens:,} tokens 超過有效輸入上限 "
                                 f"{profile.context_tokens:,}", activities=activities)
                activity(f"Qwen 完整請求 token 預檢：{preflight_tokens:,}（精確；"
                         "包含圖片前處理）")
            except ClientError as exc:
                preflight_scope = "chat-template-without-image-expansion"
                activity(f"圖片 token 預檢不可用（{exc}）；不把文字模板數冒充完整數")
        client_token = self._clients.register_client(client, role="parent")
        if client_token is None:
            return _fail("已由使用者停止", activities=activities)

        task_ownership = None
        if control_plane["qwen_conflict_protection"]:
            ownership_root = (workspace.root / ".ai-shared" / "chat" /
                              "path-ownership")
            task_id = (trajectory_journal.turn_id if trajectory_journal is not None
                       else new_trajectory_id("turn"))
            task_ownership = TaskOwnership(
                PathOwnershipRegistry(ownership_root), task_id=task_id)
            loop_config.conflict_protection = True
            loop_config.read_version_ledger = ReadVersionLedger()
            loop_config.task_ownership = task_ownership

        try:
            outcome = run_agent_loop(client, workspace, messages, specs,
                                     loop_config, emit,
                                     lambda: self._clients.stopped)
        except ClientError as exc:
            return _fail(f"Qwen {exc}", activities=activities)
        finally:
            self._clients.unregister_client(client_token)
            if task_ownership is not None:
                task_ownership.release_all()
            if worker_runtime is not None:
                worker_runtime.invalidate()
            if mcp_runtime is not None:
                mcp_runtime.close()

        merged = activities + outcome.activities
        outcome_metadata = {
            "trace_id": outcome.trace_id,
            "turn_id": outcome.turn_id,
            "outcome": outcome.outcome,
            "evidence": list(outcome.evidence),
            "pending_work": list(outcome.pending_work),
            "durable_progress": outcome.durable_progress,
            "prompt_reference": dict(outcome.prompt_reference),
            "enforcement_reports": list(outcome.enforcement_reports),
            "hook_diagnostics": list(outcome.hook_diagnostics),
        }
        if outcome.finish_reason == "length":
            # 走到這裡代表連續寫都沒把話講完——續寫次數是有限的（R-H19），
            # 所以要照實說，並告訴使用者哪一顆旋鈕才是對的那一顆。
            note = (f"接續 {outcome.continuations} 次後仍未寫完（收尾上限 "
                    f"{final_max_tokens} tokens），回答可能不完整；"
                    f"可用 /settings 調高 qwen_final_max_tokens"
                    if outcome.continuations else
                    f"單次回覆已達安全上限 {max_tokens} tokens，自動停止")
            merged.append(note)
            emit("activity", note)

        if self._clients.stopped:
            return _fail("已由使用者停止", text=outcome.text, activities=merged,
                         completion=outcome.completion, **outcome_metadata)
        if not outcome.ok:
            return _fail(f"Qwen {outcome.error}", text=outcome.text,
                         activities=merged, completion=outcome.completion,
                         **outcome_metadata)
        if not outcome.text.strip():
            if outcome.tool_calls:
                # 用了工具卻沒有回答，等於使用者白等。要講清楚發生什麼事、
                # 以及可以怎麼辦，不能回一個空白訊息還標成成功。
                return _fail(
                    f"Qwen 跑了 {outcome.iterations} 輪、呼叫工具 "
                    f"{outcome.tool_calls} 次，但始終沒有給出文字回答"
                    f"（它一直在輸出工具呼叫）。建議：把問題問得更具體、"
                    f"或用 /settings 把「每回合上限」調低讓它早點收斂。",
                    activities=merged, completion=outcome.completion,
                    **outcome_metadata)
            return _fail("Qwen 串流未正常完成", activities=merged,
                         completion=outcome.completion, **outcome_metadata)
        usage = dict(outcome.usage)
        if usage.get("input"):
            usage["input_chars"] = sent_chars
        if preflight_tokens is not None:
            usage["preflight_input"] = preflight_tokens
            usage["preflight_scope"] = preflight_scope
        # 觀測值含不含圖片成本，只有組請求的這一層知道。帶出去，讓對話層的
        # 預算不必再猜——猜錯的話 /context 顯示的數字會系統性偏低。
        usage["request_images"] = int(bool(request_has_images))
        # 產生 digest 的這一回合**自己不用它**：手上有真圖，用投影回答等於
        # 平白把品質換掉。記下來是給之後的追問用的。
        new_digests = {}
        if (sent_images and images and flavor == "mlx_vlm"
                and _cfg_bool(cfg.get("qwen_vision_digest"), True)
                and not vision_digest.lookup(cfg.get("vision_digests"),
                                             images)):
            # 鍵用原始路徑（追問時查得到的那個），圖用縮過的那份（模型看的）。
            new_digests = _record_vision_digest(
                client, sent_images, prompt, activity=activity,
                key_source=images)
        return {"text": outcome.text, "session_id": None, "ok": True,
                "error": None, "activities": merged,
                "resume_failed": False, "images": [], "usage": usage,
                "rate_limit": {}, "completion": outcome.completion,
                "vision_digests": new_digests,
                **outcome_metadata}


def _chat_template_kwargs(cfg: dict) -> dict:
    """組 Qwen3 chat template 的參數。

    reasoning_effort 只在思考開啟時才送——模板對不認得的值會 raise_exception，
    而且關閉思考時送它沒有意義。
    """
    thinking = _cfg_bool(cfg.get("qwen_enable_thinking"), False)
    kwargs: dict = {"enable_thinking": thinking}
    if thinking:
        effort = str(cfg.get("qwen_reasoning_effort") or "low").strip().lower()
        if effort not in ("low", "medium", "xhigh"):
            effort = "low"
        kwargs["reasoning_effort"] = effort
    return kwargs


def _fail(error: str, text: str = "", sid: str | None = None,
          activities: list[str] | None = None,
          resume_failed: bool = False, completion: dict | None = None,
          trace_id: str | None = None, turn_id: str | None = None,
          outcome: str | None = None, evidence: list[dict] | None = None,
          pending_work: list[str] | None = None,
          durable_progress: str = "",
          prompt_reference: dict | None = None,
          enforcement_reports: list[dict] | None = None,
          hook_diagnostics: list[dict] | None = None) -> dict:
    return {"text": text, "session_id": sid, "ok": False,
            "error": error, "activities": activities or [],
            "resume_failed": resume_failed, "images": [], "usage": {},
            "rate_limit": {}, "completion": completion or {},
            "trace_id": trace_id, "turn_id": turn_id,
            "outcome": outcome or "failed", "evidence": evidence or [],
            "pending_work": pending_work or [],
            "durable_progress": str(durable_progress or ""),
            "prompt_reference": dict(prompt_reference or {}),
            "enforcement_reports": list(enforcement_reports or []),
            "hook_diagnostics": list(hook_diagnostics or [])}


BACKEND_CLASSES = {
    "claude": ClaudeBackend,
    "codex": CodexBackend,
    "qwen": QwenBackend,
}
