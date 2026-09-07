"""與本機 mlx_lm server 對話的串流客戶端（含 tool_call 解析與保底解析）。

從 backends.py 抽出來獨立成一層的原因：agentic 迴圈一個回合要呼叫模型
**很多次**（模型→工具→模型→…），原本那段「一次性 POST 然後讀 SSE」的程式碼
沒辦法重複使用，也沒有地方接 tool_calls。

關於 tool_call 的兩條路徑（實測 mlx_lm 0.31.3 + Qwen3.8）：

1. **原生路徑（正常情況）**：我們在請求裡帶 `tools`，mlx_lm 的產生器有一個
   狀態機會盯住 `<tool_call>` / `</tool_call>` token，把中間的文字切出來交給
   `mlx_lm/tool_parsers/qwen3_coder.py` 解析（Qwen3.8 的模板用的是
   `<function=名稱><parameter=名稱>值</parameter></function>` 這種 XML 格式，
   不是 JSON），最後以 OpenAI 格式放進 `choices[0].delta.tool_calls`。
   好處是這些文字不會混進 `content`，UI 不會看到一堆 XML。

2. **保底路徑**：mlx_lm 解析失敗時**會靜默丟掉整個 tool call**（只在它自己的
   log 印 warning），我們這邊會看到「finish_reason=tool_calls 但一個 tool_call
   都沒有」。所以這裡自己再實作一份文字解析：既處理 XML 格式，也處理
   `<tool_call>{"name":…,"arguments":{…}}</tool_call>` 的 JSON 格式，
   讓換模型或換推論後端時不會整組壞掉。
"""

from __future__ import annotations

import http.client
import functools
import json
import re
import threading
import uuid
from dataclasses import dataclass, field
from urllib.parse import urlsplit


class ClientError(Exception):
    """連線層級的錯誤（連不上、HTTP 非 200、串流中斷）。"""


def content_text(content) -> str:
    """訊息內容轉成純文字。

    看圖的訊息 `content` 是 parts 陣列不是字串，凡是「拿內容當字串用」的地方
    （估算長度、抓這回合的問題）都要走這裡，否則 `len(list)` 會回元素個數。
    """
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            part.get("text") or ""
            for part in content
            if isinstance(part, dict) and part.get("type") in ("text", "input_text"))
    return ""


def to_vlm_sampling(sampling: dict) -> dict:
    """把 ccb 內部的取樣參數翻成 mlx_vlm 的寫法。

    **思考開關的位置不一樣**：mlx_lm 吃 `chat_template_kwargs`，
    mlx_vlm 吃頂層的 `enable_thinking` / `reasoning_effort`。

    而 mlx_vlm 的請求模型是 `extra="allow"`（`server/schemas.py`）——送
    `chat_template_kwargs` **不會報錯，只會被安靜忽略**。於是「關閉思考」失效、
    每一次呼叫都在想事情，而且沒有任何錯誤訊息。這正是這個專案踩過的坑型
    （見 openspec/project.md 實測 5：驗協定要驗進入點）。
    """
    out = dict(sampling)
    kwargs = out.pop("chat_template_kwargs", None) or {}
    if "enable_thinking" in kwargs:
        out["enable_thinking"] = bool(kwargs["enable_thinking"])
    if kwargs.get("reasoning_effort"):
        out["reasoning_effort"] = str(kwargs["reasoning_effort"])
    return out


def chat_to_responses_input(messages: list[dict]) -> list[dict]:
    """Convert Chat Completions history to equivalent Responses input items.

    The MLX-VLM input-token endpoint accepts Responses input, while the agent
    loop uses Chat Completions messages. Tool calls/results must be expanded to
    their Responses item forms or a multi-step request would be under-counted.
    """
    items: list[dict] = []
    for raw in messages or []:
        if not isinstance(raw, dict):
            continue
        role = str(raw.get("role") or "user")
        content = raw.get("content")
        if role == "tool":
            items.append({
                "type": "function_call_output",
                "call_id": str(raw.get("tool_call_id") or ""),
                "output": content_text(content),
            })
            continue

        if content_text(content) or isinstance(content, list):
            converted = content
            if isinstance(content, list):
                converted = []
                for part in content:
                    if not isinstance(part, dict):
                        continue
                    kind = part.get("type")
                    if kind in ("text", "input_text", "output_text"):
                        converted.append({
                            "type": "output_text" if role == "assistant"
                            else "input_text",
                            "text": str(part.get("text") or ""),
                        })
                    elif kind in ("image_url", "input_image"):
                        value = part.get("image_url")
                        if isinstance(value, dict):
                            value = value.get("url")
                        converted.append({"type": "input_image",
                                          "image_url": value})
            items.append({"type": "message", "role": role,
                          "content": converted})

        for call in raw.get("tool_calls") or []:
            if not isinstance(call, dict):
                continue
            function = call.get("function") or {}
            if not isinstance(function, dict) or not function.get("name"):
                continue
            arguments = function.get("arguments") or "{}"
            if not isinstance(arguments, str):
                arguments = json.dumps(arguments, ensure_ascii=False)
            items.append({
                "type": "function_call",
                "call_id": str(call.get("id") or uuid.uuid4().hex[:12]),
                "name": str(function["name"]),
                "arguments": arguments,
            })
    return items


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict


@dataclass
class StreamResult:
    text: str = ""
    reasoning: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    finish_reason: str | None = None
    usage: dict = field(default_factory=dict)
    saw_done: bool = False
    # mlx 判定有 tool call 但一個都沒解析出來 → 模型格式寫壞了，要回饋給它
    dropped_tool_calls: bool = False


def parse_endpoint(base_url: str) -> tuple[str, int, str]:
    """解析且限制為本機 HTTP endpoint，避免把對話意外送往外部主機。"""
    parsed = urlsplit(base_url)
    host = parsed.hostname or ""
    if parsed.scheme != "http" or host not in ("127.0.0.1", "localhost", "::1"):
        raise ClientError("qwen_base_url 必須是本機 http://127.0.0.1 位址")
    try:
        port = parsed.port or 80
    except ValueError as exc:
        raise ClientError(f"URL 埠號錯誤：{exc}") from exc
    return host, port, parsed.path.rstrip("/")


# ------------------------------------------------------------ 保底文字解析

_XML_CALL_RE = re.compile(r"<tool_call>\s*(.*?)\s*</tool_call>", re.DOTALL)
_XML_FUNC_RE = re.compile(r"<function=([^>]*)>(.*)", re.DOTALL)
_XML_PARAM_RE = re.compile(r"<parameter=([^>]*)>(.*?)</parameter>", re.DOTALL)


# 沒有結尾的工具語法：`<tool_call>` / `<function=…>` 開了頭卻沒收尾。
# 生成被 max_tokens 砍在半路時就長這樣。
_TOOL_START = re.compile(r"<tool_call>|<function=")


def strip_unfinished_tool_syntax(text: str) -> str:
    """把「開了頭卻沒收尾」的工具語法從**要給人看的文字**裡切掉。

    `parse_tool_calls_from_text()` 只認完整的 `<tool_call>…</tool_call>`。
    生成被長度上限砍在半路時結尾標記不會出現，於是那段 XML 既沒被解析成工具
    呼叫、也沒被清掉，**原封不動變成畫面上的「回答」**——使用者看到的是
    半段 `<parameter=command>` 加一截 Python 程式碼（實際回報：「又壞掉了」）。

    那是機器語法不是答案，一律從第一個開頭標記切掉。
    """
    match = _TOOL_START.search(text or "")
    return (text[:match.start()] if match else text).rstrip()


def parse_tool_calls_from_text(text: str) -> tuple[str, list[ToolCall]]:
    """從純文字裡撈出 tool call；回傳 (清掉標記後的文字, 呼叫清單)。"""
    calls: list[ToolCall] = []
    for block in _XML_CALL_RE.findall(text or ""):
        parsed = _parse_one_block(block)
        if parsed:
            calls.append(parsed)
    cleaned = _XML_CALL_RE.sub("", text or "").strip()
    # 完整的都拆掉之後，再把殘留的半截標記也切乾淨
    return strip_unfinished_tool_syntax(cleaned), calls


def _parse_one_block(block: str) -> ToolCall | None:
    block = block.strip()
    # JSON 格式：{"name": "...", "arguments": {...}}
    if block.startswith("{"):
        try:
            data = json.loads(block)
        except json.JSONDecodeError:
            return None
        name = data.get("name") or (data.get("function") or {}).get("name")
        args = data.get("arguments")
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except json.JSONDecodeError:
                args = {"_raw": args}
        if not name:
            return None
        return ToolCall(id=uuid.uuid4().hex[:12], name=str(name),
                        arguments=args if isinstance(args, dict) else {})
    # XML 格式：<function=名稱><parameter=名稱>值</parameter></function>
    match = _XML_FUNC_RE.search(block)
    if not match:
        return None
    name = match.group(1).strip()
    if not name:
        return None
    args = {}
    for key, value in _XML_PARAM_RE.findall(match.group(2)):
        args[key.strip()] = value.strip("\n")
    return ToolCall(id=uuid.uuid4().hex[:12], name=name, arguments=args)


def _normalise_native_call(raw: dict) -> ToolCall | None:
    """把 OpenAI 格式的 tool_call 物件轉成內部型別。"""
    if not isinstance(raw, dict):
        return None
    function = raw.get("function") or {}
    name = function.get("name") or raw.get("name")
    if not name:
        return None
    arguments = function.get("arguments", raw.get("arguments", {}))
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments) if arguments.strip() else {}
        except json.JSONDecodeError:
            arguments = {"_raw": arguments}
    if not isinstance(arguments, dict):
        arguments = {"_raw": arguments}
    return ToolCall(id=str(raw.get("id") or uuid.uuid4().hex[:12]),
                    name=str(name), arguments=arguments)


# ------------------------------------------------------------ 客戶端

def _tracked_request(method):
    @functools.wraps(method)
    def wrapped(self, *args, **kwargs):
        from ..jobs.adapters.requests import RequestScope
        from ..jobs.manager import ResourceLease, child_job
        with child_job("qwen-request") as job:
            scope = RequestScope()
            with self._lock:
                if self._closed:
                    raise ClientError("已由使用者停止")
                if self._scope is not None and not self._scope.cleanup_report().released:
                    raise ClientError("上一個模型請求仍在執行或清理中")
                self._scope = scope
            try:
                if job is not None:
                    job.attach(ResourceLease("qwen-request", scope.cleanup_report, scope.cancel))
                scope.acquire((self.host, self.port, self.prefix),
                              lambda: self.closed or bool(job and job.cancelled))
                return method(self, *args, **kwargs)
            finally:
                scope.finish()
                with self._lock:
                    self._response = self._connection = None
    return wrapped


class MlxClient:
    """對 MLX 的 OpenAI 相容 server 做串流呼叫。執行緒安全的 close()。"""

    def __init__(self, base_url: str, timeout: float = 600.0,
                 flavor: str = "mlx_lm", model: str = "default_model",
                 idle_timeout: float | None = None):
        self.host, self.port, self.prefix = parse_endpoint(base_url)
        self.timeout = timeout
        self.idle_timeout = (max(1.0, float(idle_timeout))
                             if idle_timeout is not None else float(timeout))
        # 兩個推論後端的 OpenAI 端點幾乎一樣，差在思考開關放哪裡
        # （見 to_vlm_sampling）。
        self.flavor = flavor if flavor in ("mlx_lm", "mlx_vlm") else "mlx_lm"
        # 請求裡的 model 欄位兩邊意思不同，見 stream() 的說明
        self.model = model or "default_model"
        self._lock = threading.Lock()
        self._connection = None
        self._response = None
        self._closed = False
        self._scope = None
        self.model_profile = None
        self.profile_observer = None
        self.profile_token_counter = None

    def _profile_payload(self, payload, sampling, *, counting=False):
        profile = self.model_profile
        if profile is None or profile.mode == "legacy":
            return payload
        from ..model_profiles import expected_sampling, observation, validate_local_identity, ProfileError
        try:
            validate_local_identity(profile)
        except ProfileError as exc:
            raise ClientError(str(exc)) from exc
        expected = expected_sampling(profile, sampling)
        translated = to_vlm_sampling(expected) if self.flavor == "mlx_vlm" else expected
        chosen = dict(payload)
        if profile.mode == "enforce":
            if self.flavor != profile.runtime.flavor:
                raise ClientError("模型 profile 與實際 runtime 不一致")
            chosen["model"] = profile.wire_model
            if self.flavor == "mlx_vlm":
                chosen.pop("reasoning_effort", None)
                for key in ("enable_thinking", "reasoning_effort"):
                    if key in translated:
                        chosen[key] = translated[key]
            else:
                chosen["chat_template_kwargs"] = translated["chat_template_kwargs"]
            if not counting and "max_tokens" in translated:
                chosen["max_tokens"] = translated["max_tokens"]
            if chosen.get("tools") and profile.tools is False:
                raise ClientError("所選模型能力或本機資源策略不支援工具")
        def fields(data):
            kwargs = data if self.flavor == "mlx_vlm" else data.get("chat_template_kwargs", {})
            out = {"model":data.get("model"), "thinking":kwargs.get("enable_thinking"),
                   "effort":kwargs.get("reasoning_effort"), "runtime":self.flavor}
            if not counting:
                out["max_tokens"] = data.get("max_tokens")
            return out
        expected_fields = fields({"model":profile.wire_model, **translated})
        expected_fields["runtime"] = profile.runtime.flavor
        if callable(self.profile_observer):
            self.profile_observer(observation(profile, "input-tokens" if counting else "chat-http",
                                               fields(chosen), expected_fields))
        return chosen

    def close(self) -> None:
        """Cancel this client's request without unloading the shared service."""
        with self._lock:
            self._closed = True
            scope = self._scope
        if scope is not None:
            scope.cancel()

    def cleanup_report(self):
        from ..jobs.records import CleanupReport
        with self._lock:
            scope = self._scope
        return scope.cleanup_report() if scope else CleanupReport("qwen-request")

    @property
    def closed(self) -> bool:
        with self._lock:
            return self._closed or bool(self._scope and self._scope.active
                                        and self._scope.cancelled.is_set())

    @_tracked_request
    def stream(self, messages: list[dict], *, tools: list[dict] | None = None,
               sampling: dict | None = None, on_delta=None,
               on_reasoning=None) -> StreamResult:
        """跑一次模型呼叫。on_delta(text) 會即時收到回覆文字片段。"""
        result = StreamResult()
        if self.closed:
            raise ClientError("已由使用者停止")

        payload = {
            # `model` 欄位在兩個後端的意思不一樣：
            #   mlx_lm  ——「default_model」對應它啟動時載入的本機權重；傳別的
            #              名字會被誤當成另一個 Hugging Face repo。
            #   mlx_vlm ——**它就是拿這個欄位去載模型**，所以要送真正的本機路徑。
            #              送「default_model」會得到 HTTP 400 加一句
            #              「Repository Not Found for url: …/models/default_model」。
            "model": self.model,
            "messages": messages,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        payload.update(to_vlm_sampling(sampling or {})
                       if self.flavor == "mlx_vlm" else (sampling or {}))
        if tools:
            payload["tools"] = tools
        payload = self._profile_payload(payload, sampling)
        if callable(self.profile_token_counter):
            count = self.profile_token_counter(messages, tools, sampling)
            cap = self.model_profile.context_tokens
            if count.exact and cap and count.tokens > cap:
                raise ClientError(f"請求模板 {count.tokens:,} tokens 超過有效輸入上限 {cap:,}")
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")

        connection = http.client.HTTPConnection(
            self.host, self.port, timeout=min(self.timeout, self.idle_timeout))
        with self._lock:
            if self._closed:
                raise ClientError("已由使用者停止")
            self._connection = connection
            self._scope.add(connection)

        chunks: list[str] = []
        reasoning: list[str] = []
        native_calls: list[ToolCall] = []
        # 串流時就要擋住工具語法：清乾淨最終文字是不夠的，畫面早就一個字一個字
        # 把 `<parameter=command>` 印出去了。看到開頭標記就不再往前端送。
        seen = ""          # 目前為止的文字
        emitted = 0        # 已經送給前端到哪裡
        suppressed = False

        def push_text(piece: str) -> None:
            nonlocal seen, emitted, suppressed
            seen += piece
            chunks.append(piece)
            if on_delta is None or suppressed:
                return
            match = _TOOL_START.search(seen, max(0, emitted - 12))
            if match:
                if match.start() > emitted:
                    on_delta(seen[emitted:match.start()])
                emitted, suppressed = match.start(), True
                return
            # 尾巴那個還沒長全的 `<` 可能正是標記的開頭，先扣住不送
            angle = seen.rfind("<", max(emitted, len(seen) - 12))
            end = angle if angle != -1 else len(seen)
            if end > emitted:
                on_delta(seen[emitted:end])
                emitted = end
        try:
            connection.request(
                "POST", f"{self.prefix}/v1/chat/completions", body=body,
                headers={"Content-Type": "application/json",
                         "Content-Length": str(len(body))})
            response = connection.getresponse()
            with self._lock:
                self._response = response
                self._scope.add(response)
            if response.status != 200:
                detail = response.read(8192).decode("utf-8", errors="replace")
                raise ClientError(f"HTTP {response.status}：{detail[:500]}")

            for raw in response:
                if self.closed:
                    break
                line = raw.decode("utf-8", errors="replace").strip()
                if not line or line.startswith(":") or not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    result.saw_done = True
                    break
                try:
                    record = json.loads(data)
                except json.JSONDecodeError:
                    continue
                if not isinstance(record, dict):
                    continue
                if record.get("usage"):
                    u = record["usage"]
                    result.usage = {"input": u.get("prompt_tokens", 0),
                                    "output": u.get("completion_tokens", 0),
                                    "cost": 0.0}
                choices = record.get("choices") or []
                if not choices or not isinstance(choices[0], dict):
                    continue
                choice = choices[0]
                result.finish_reason = choice.get("finish_reason") or result.finish_reason
                delta = choice.get("delta") or choice.get("message") or {}
                if not isinstance(delta, dict):
                    continue
                content = delta.get("content")
                if content:
                    push_text(content)
                think = delta.get("reasoning") or delta.get("reasoning_content")
                if think:
                    reasoning.append(think)
                    if on_reasoning:
                        on_reasoning(think)
                for raw_call in (delta.get("tool_calls") or []):
                    call = _normalise_native_call(raw_call)
                    if call:
                        native_calls.append(call)
        except (OSError, http.client.HTTPException, TimeoutError) as exc:
            if self.closed:
                raise ClientError("已由使用者停止") from exc
            raise ClientError(f"串流中斷：{exc}") from exc

        if self.closed:
            raise ClientError("已由使用者停止")
        if not result.saw_done and result.finish_reason not in {
                "stop", "length", "tool_calls", "function_call", "content_filter"}:
            # EOF after HTTP 200 can be a disconnected proxy/server, including
            # a stream that never produced a single token. Do not dispatch
            # buffered calls or treat an earlier planning message as completion.
            raise ClientError("串流中斷：尚未收到完成標記（finish_reason 或 [DONE]）")
        text = "".join(chunks)
        result.reasoning = "".join(reasoning)
        if native_calls:
            result.text = text
            result.tool_calls = native_calls
            return result

        # 沒有原生 tool_calls：試著自己從文字裡撈（保底路徑）
        cleaned, parsed = parse_tool_calls_from_text(text)
        if parsed:
            result.text = cleaned
            result.tool_calls = parsed
            return result

        result.text = strip_unfinished_tool_syntax(text)
        # mlx 說有 tool call、卻一個都沒送出來 → 是它解析失敗丟掉了
        result.dropped_tool_calls = (result.finish_reason == "tool_calls")
        return result

    @_tracked_request
    def count_input_tokens(self, messages: list[dict], *,
                           tools: list[dict] | None = None,
                           sampling: dict | None = None) -> int:
        """Ask MLX-VLM to count the fully preprocessed request, including images."""
        if self.flavor != "mlx_vlm":
            raise ClientError("目前只有 mlx_vlm 支援完整 input token 預檢")
        if self.closed:
            raise ClientError("已由使用者停止")
        translated = to_vlm_sampling(sampling or {})
        payload = {
            "model": self.model,
            "input": chat_to_responses_input(messages),
        }
        for key in ("enable_thinking", "reasoning_effort", "thinking_budget",
                    "thinking_start_token", "thinking_end_token", "tool_choice"):
            if key in translated:
                payload[key] = translated[key]
        if tools:
            payload["tools"] = tools
        payload = self._profile_payload(payload, sampling, counting=True)
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        connection = http.client.HTTPConnection(
            self.host, self.port, timeout=min(self.timeout, self.idle_timeout))
        with self._lock:
            if self._closed:
                raise ClientError("已由使用者停止")
            self._connection = connection
            self._scope.add(connection)
        try:
            connection.request(
                "POST", f"{self.prefix}/v1/responses/input_tokens", body=body,
                headers={"Content-Type": "application/json",
                         "Content-Length": str(len(body))})
            response = connection.getresponse()
            with self._lock:
                self._response = response
                self._scope.add(response)
            raw = response.read(1_048_577)
            if response.status != 200:
                detail = raw.decode("utf-8", errors="replace")
                raise ClientError(f"input token 預檢 HTTP {response.status}：{detail[:500]}")
            if len(raw) > 1_048_576:
                raise ClientError("input token 預檢回覆超過 1MB")
            try:
                parsed = json.loads(raw.decode("utf-8"))
                count = int(parsed.get("input_tokens"))
            except (AttributeError, TypeError, ValueError, json.JSONDecodeError) as exc:
                raise ClientError("input token 預檢回覆格式錯誤") from exc
            if count < 0:
                raise ClientError("input token 預檢回傳負數")
            return count
        except (OSError, http.client.HTTPException, TimeoutError) as exc:
            if self.closed:
                raise ClientError("已由使用者停止") from exc
            raise ClientError(f"input token 預檢失敗：{exc}") from exc
