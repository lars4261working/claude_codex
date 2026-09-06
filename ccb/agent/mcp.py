"""Bounded local MCP stdio discovery and per-turn execution.

The MCP configuration is a user-owned trust boundary.  Models can choose only
from namespaced tools that were discovered *and* explicitly allowlisted; they
can never choose the server command, cwd, environment, or transport.

This first implementation intentionally supports local stdio servers only.  It
does not implement remote HTTP/SSE transports, OAuth, sampling, elicitation,
resources, prompts, or experimental MCP tasks.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import queue
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import limits
from .sandbox import NEED_EXEC, ToolError


PROTOCOL_VERSION = "2025-11-25"
SUPPORTED_PROTOCOL_VERSIONS = frozenset({
    "2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05",
})

MAX_SERVERS = 16
MAX_COMMAND_ARGS = 32
MAX_ENV_VARS = 64
MAX_TOOLS_PER_SERVER = 128
MAX_DISCOVERY_PAGES = 8
MAX_SCHEMA_BYTES = 32 * 1024
MAX_ARGUMENT_BYTES = 64 * 1024
MAX_MESSAGE_BYTES = 1024 * 1024
MAX_RESULT_CHARS = 100_000
MAX_TOOL_NAME = 64

_SERVER_ID = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_REMOTE_TOOL_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
_ENV_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
_ENV_REFERENCE = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]*)\}$")
_SAFE_FUNCTION_CHARS = re.compile(r"[^A-Za-z0-9_-]+")
_ASCII_WORD = re.compile(r"[a-z0-9_]{3,}")
_CJK_RUN = re.compile(r"[\u3400-\u9fff]{2,}")


class MCPError(Exception):
    """A bounded, user-safe MCP transport/configuration failure."""


@dataclass(frozen=True)
class MCPServerConfig:
    server_id: str
    command: tuple[str, ...] = field(repr=False)
    cwd: Path
    env: dict[str, str] = field(repr=False)
    allowed_tools: frozenset[str]
    approval: str
    timeout: float
    result_chars: int


@dataclass(frozen=True)
class MCPTool:
    server_id: str
    remote_name: str
    exposed_name: str
    description: str
    input_schema: dict
    model_schema: dict


@dataclass
class MCPDiscovery:
    servers: dict[str, MCPServerConfig] = field(default_factory=dict)
    tools: list[MCPTool] = field(default_factory=list)
    diagnostics: list[str] = field(default_factory=list)


def _bounded_text(value, limit: int) -> str:
    text = str(value or "").replace("\x00", "")
    return text if len(text) <= limit else text[:limit] + "…"


def _minimal_environment(extra: dict[str, str]) -> dict[str, str]:
    """Do not leak the entire parent environment into connector processes."""
    inherited = {}
    for name in ("PATH", "HOME", "USER", "TMPDIR", "LANG", "LC_ALL",
                 "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS"):
        value = os.environ.get(name)
        if value:
            inherited[name] = value
    inherited.update(extra)
    return inherited


def _resolve_env(raw: object) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, dict) or len(raw) > MAX_ENV_VARS:
        raise MCPError(f"env 必須是至多 {MAX_ENV_VARS} 項的 JSON object")
    result: dict[str, str] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not _ENV_KEY.fullmatch(key):
            raise MCPError(f"env 名稱不合法：{_bounded_text(key, 80)}")
        if not isinstance(value, str) or len(value) > 16_384 or "\x00" in value:
            raise MCPError(f"env.{key} 必須是不含 NUL 的字串")
        match = _ENV_REFERENCE.fullmatch(value)
        if match:
            source = match.group(1)
            if source not in os.environ:
                raise MCPError(f"env.{key} 指向尚未設定的環境變數 {source}")
            value = os.environ[source]
        result[key] = value
    return result


def _resolve_command(raw: object, root: Path) -> tuple[str, ...]:
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_COMMAND_ARGS:
        raise MCPError(f"command 必須是 1–{MAX_COMMAND_ARGS} 個字串的 argv 陣列")
    argv = []
    for item in raw:
        if not isinstance(item, str) or not item or "\x00" in item \
                or len(item) > 16_384:
            raise MCPError("command 每一項都必須是不含 NUL 的非空字串")
        argv.append(item)
    executable = argv[0]
    if "/" in executable:
        path = Path(executable).expanduser()
        if not path.is_absolute():
            path = root / path
        path = path.resolve()
        if not path.is_file() or not os.access(path, os.X_OK):
            raise MCPError(f"找不到可執行檔：{path}")
        argv[0] = str(path)
    else:
        found = shutil.which(executable)
        if not found:
            raise MCPError(f"PATH 裡找不到可執行檔：{executable}")
        argv[0] = found
    return tuple(argv)


def _server_config(server_id: str, raw: object, root: Path) -> MCPServerConfig | None:
    if not _SERVER_ID.fullmatch(server_id):
        raise MCPError("server id 只能含英數、底線、連字號，長度 1–32")
    if not isinstance(raw, dict):
        raise MCPError("server 設定必須是 JSON object")
    known = {"enabled", "command", "cwd", "env", "tools", "approval",
             "timeout", "result_chars"}
    unknown = sorted(str(key) for key in raw if key not in known)
    if unknown:
        raise MCPError("不認得的設定鍵：" + "、".join(unknown))
    if raw.get("enabled", True) is False:
        return None
    if raw.get("enabled", True) is not True:
        raise MCPError("enabled 必須是 JSON boolean")
    command = _resolve_command(raw.get("command"), root)
    cwd_raw = raw.get("cwd")
    if cwd_raw is not None and (not isinstance(cwd_raw, str)
                                or not cwd_raw or "\x00" in cwd_raw
                                or len(cwd_raw) > 16_384):
        raise MCPError("cwd 必須是不含 NUL 的非空路徑字串")
    cwd = Path(str(cwd_raw)).expanduser() if cwd_raw else root
    if not cwd.is_absolute():
        cwd = root / cwd
    try:
        cwd = cwd.resolve()
    except (OSError, RuntimeError) as exc:
        raise MCPError(f"無法解析 cwd：{exc}") from exc
    if not cwd.is_dir():
        raise MCPError(f"cwd 不是資料夾：{cwd}")
    env = _resolve_env(raw.get("env"))
    tools = raw.get("tools")
    if not isinstance(tools, list) or not tools or len(tools) > MAX_TOOLS_PER_SERVER:
        raise MCPError(f"tools 必須明確列出 1–{MAX_TOOLS_PER_SERVER} 個工具名稱")
    allowed: set[str] = set()
    for item in tools:
        if item == "*":
            allowed.add("*")
        elif isinstance(item, str) and _REMOTE_TOOL_NAME.fullmatch(item):
            allowed.add(item)
        else:
            raise MCPError(f"tools 內有不合法名稱：{_bounded_text(item, 100)}")
    approval = raw.get("approval", "first-use")
    if approval not in ("first-use", "never"):
        raise MCPError("approval 只能是 first-use 或 never")
    try:
        timeout = float(raw.get("timeout", 30))
    except (TypeError, ValueError) as exc:
        raise MCPError("timeout 必須是秒數") from exc
    if not 1 <= timeout <= 600:
        raise MCPError("timeout 必須介於 1–600 秒")
    try:
        result_chars = int(raw.get("result_chars", 20_000))
    except (TypeError, ValueError) as exc:
        raise MCPError("result_chars 必須是整數") from exc
    if not 500 <= result_chars <= MAX_RESULT_CHARS:
        raise MCPError(f"result_chars 必須介於 500–{MAX_RESULT_CHARS}")
    return MCPServerConfig(
        server_id=server_id, command=command, cwd=cwd, env=env,
        allowed_tools=frozenset(allowed), approval=approval,
        timeout=timeout, result_chars=result_chars)


def load_server_configs(config: dict, root: Path) -> tuple[list[MCPServerConfig], list[str]]:
    """Validate enabled local stdio server configurations without starting them."""
    raw_servers = config.get("qwen_mcp_servers") or {}
    if not isinstance(raw_servers, dict):
        return [], ["MCP 設定錯誤：qwen_mcp_servers 必須是 JSON object"]
    diagnostics: list[str] = []
    parsed: list[MCPServerConfig] = []
    if len(raw_servers) > MAX_SERVERS:
        diagnostics.append(f"MCP 最多接受 {MAX_SERVERS} 個 server；其餘已忽略")
    for server_id, raw in list(raw_servers.items())[:MAX_SERVERS]:
        if not isinstance(server_id, str):
            diagnostics.append("MCP server id 必須是字串；已略過一項")
            continue
        try:
            item = _server_config(server_id, raw, root)
        except MCPError as exc:
            diagnostics.append(f"MCP {server_id} 設定無效：{exc}")
            continue
        if item is not None:
            parsed.append(item)
    return parsed, diagnostics


class MCPSession:
    """One strict JSON-lines stdio connection to a configured MCP server."""

    def __init__(self, config: MCPServerConfig, *,
                 should_stop: Callable[[], bool] | None = None, parent_job=None):
        from ..jobs.manager import current_job
        from ..jobs.processes import ProcessRequest, ProcessScope
        self.config = config
        self.should_stop = should_stop or (lambda: False)
        self.proc: subprocess.Popen | None = None
        self._parent = parent_job or current_job()
        self._job = None
        self._scope = ProcessScope(ProcessRequest(
            tuple(config.command), config.cwd, env=_minimal_environment(config.env),
            producer="mcp-session", timeout=config.timeout, output_bytes=4096))
        self._incoming = queue.Queue(maxsize=128)
        self._overflow = threading.Event()
        self._closed = threading.Event()
        self._request_lock = threading.Lock()
        self._call = None
        self.buffer = bytearray()
        self.next_id = 1
        self.protocol_version = ""

    def start(self, timeout: float) -> None:
        from ..jobs.manager import ResourceLease
        if self.should_stop() or self._closed.is_set():
            raise MCPError("已由使用者停止")
        if self.proc is not None:
            return
        if self._parent is not None and self._parent.manager.mode != "legacy":
            self._job = self._parent.manager.begin(
                self._parent.owner, "mcp-session", parent_id=self._parent.id)
            self._job.attach(ResourceLease(
                "mcp-session", self._scope.cleanup_report, self.close))
        try:
            if self.should_stop() or (self._job and self._job.cancelled):
                raise MCPError("已由使用者停止")
            self.proc = self._scope.start_interactive(on_chunk=self._receive)
            os.set_blocking(self.proc.stdin.fileno(), False)
            result = self.request("initialize", {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "ccb", "version": "0.1"},
            }, timeout)
            version = result.get("protocolVersion") if isinstance(result, dict) else None
            if version not in SUPPORTED_PROTOCOL_VERSIONS:
                raise MCPError(f"server 回傳不支援的 MCP protocolVersion：{version!r}")
            self.protocol_version = version
            self.notify("notifications/initialized", {})
        except Exception as exc:
            self.close(error=exc)
            if isinstance(exc, (OSError, ValueError)):
                raise MCPError(f"無法啟動 MCP server：{exc}") from exc
            raise

    def _receive(self, label: str, chunk: bytes) -> None:
        if label != "stdout" or self._closed.is_set():
            return
        try:
            self._incoming.put_nowait(chunk)
        except queue.Full:
            self._overflow.set()  # Continue draining; never grow protocol memory.

    def _stopped(self) -> bool:
        return (self._closed.is_set() or self.should_stop()
                or bool(self._call and self._call.cancelled))

    def _send(self, payload: dict, *, deadline: float | None = None) -> None:
        if self.proc is None or self.proc.stdin is None or self.proc.poll() is not None:
            raise MCPError("MCP server 已離線")
        try:
            raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        except (TypeError, ValueError) as exc:
            raise MCPError(f"無法編碼 MCP JSON-RPC 訊息：{exc}") from exc
        if len(raw) > MAX_MESSAGE_BYTES:
            raise MCPError("MCP JSON-RPC 訊息超過大小上限")
        deadline = deadline or (time.monotonic() + self.config.timeout)
        try:
            pending = memoryview(raw + b"\n")
            while pending:
                if self._stopped():
                    raise MCPError("已由使用者停止")
                if time.monotonic() >= deadline:
                    raise MCPError("寫入 MCP server 逾時")
                try:
                    pending = pending[os.write(self.proc.stdin.fileno(), pending):]
                except BlockingIOError:
                    time.sleep(.01)
        except (BrokenPipeError, OSError) as exc:
            raise MCPError("MCP server 提前關閉輸入管線") from exc

    def notify(self, method: str, params: dict) -> None:
        self._send({"jsonrpc": "2.0", "method": method, "params": params})

    def _decode_line(self, raw: bytes) -> dict:
        if len(raw) > MAX_MESSAGE_BYTES:
            raise MCPError("MCP server 回覆超過大小上限")
        try:
            message = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise MCPError("MCP server 回傳無效的 UTF-8 JSON line") from exc
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            raise MCPError("MCP server 回傳無效的 JSON-RPC 2.0 訊息")
        return message

    def _next_message(self, deadline: float) -> dict:
        while True:
            if self._overflow.is_set():
                raise MCPError("MCP server 輸出超過有界接收佇列")
            newline = self.buffer.find(b"\n")
            if newline >= 0:
                raw = bytes(self.buffer[:newline]).rstrip(b"\r")
                del self.buffer[:newline + 1]
                if not raw:
                    continue
                return self._decode_line(raw)
            if len(self.buffer) > MAX_MESSAGE_BYTES:
                raise MCPError("MCP server 回覆沒有換行且超過大小上限")
            if self._stopped():
                raise MCPError("已由使用者停止")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise MCPError("MCP server 回覆逾時")
            if self.proc is None:
                raise MCPError("MCP server 尚未啟動")
            try:
                chunk = self._incoming.get(timeout=min(remaining, .05))
            except queue.Empty:
                if self._scope._eof["stdout"]:
                    if self.buffer:
                        raw = bytes(self.buffer)
                        self.buffer.clear()
                        return self._decode_line(raw)
                    raise MCPError("MCP server 關閉輸出管線")
                continue
            self.buffer.extend(chunk)

    def _answer_server_request(self, message: dict) -> None:
        request_id = message.get("id")
        if message.get("method") == "ping":
            self._send({"jsonrpc": "2.0", "id": request_id, "result": {}})
        else:
            self._send({
                "jsonrpc": "2.0", "id": request_id,
                "error": {"code": -32601, "message": "Method not supported by ccb"},
            })

    def request(self, method: str, params: dict, timeout: float) -> dict:
        from ..jobs.manager import child_job, ResourceLease
        from ..jobs.records import CleanupReport
        # A call owns only the protocol request. The service is a sibling owned
        # by the turn, and is closed at turn disposal or on a broken connection.
        with child_job("mcp-call") as handle:
            returned = threading.Event()
            if handle is not None:
                handle.attach(ResourceLease("mcp-request", lambda: CleanupReport(
                    "mcp-request", scope="stdio-call-lease", acquired=True,
                    handles_released=returned.is_set())))
            acquired = False
            try:
                deadline = time.monotonic() + max(.1, float(timeout))
                while not self._request_lock.acquire(timeout=.025):
                    if self._closed.is_set() or self.should_stop() or (handle and handle.cancelled):
                        raise MCPError("已由使用者停止")
                    if time.monotonic() >= deadline:
                        raise MCPError("等待 MCP request lease 逾時")
                acquired = True
                self._call = handle
                return self._request(method, params, timeout)
            finally:
                if acquired:
                    self._call = None
                    self._request_lock.release()
                    if self._closed.is_set() and self.cleanup_report().released:
                        self.proc = None
                returned.set()

    def _request(self, method: str, params: dict, timeout: float) -> dict:
        request_id = self.next_id
        self.next_id += 1
        deadline = time.monotonic() + max(0.1, float(timeout))
        self._send({"jsonrpc": "2.0", "id": request_id,
                    "method": method, "params": params}, deadline=deadline)
        while True:
            message = self._next_message(deadline)
            if "method" in message and "id" in message:
                self._answer_server_request(message)
                continue
            if message.get("id") != request_id:
                continue
            if "error" in message:
                error = message.get("error") or {}
                if isinstance(error, dict):
                    code = error.get("code")
                    detail = _bounded_text(error.get("message"), 1000)
                    raise MCPError(f"MCP {method} 失敗（{code}）：{detail}")
                raise MCPError(f"MCP {method} 回傳錯誤")
            result = message.get("result", {})
            if not isinstance(result, dict):
                raise MCPError(f"MCP {method} 的 result 不是 object")
            return result

    def list_tools(self, timeout: float) -> list[dict]:
        tools: list[dict] = []
        cursor = None
        seen_cursors: set[str] = set()
        for _ in range(MAX_DISCOVERY_PAGES):
            params = {"cursor": cursor} if cursor is not None else {}
            result = self.request("tools/list", params, timeout)
            page = result.get("tools")
            if not isinstance(page, list):
                raise MCPError("MCP tools/list 的 tools 不是 array")
            for item in page:
                if not isinstance(item, dict):
                    raise MCPError("MCP tools/list 含有非 object 工具")
                tools.append(item)
                if len(tools) > MAX_TOOLS_PER_SERVER:
                    raise MCPError(f"MCP server 工具超過 {MAX_TOOLS_PER_SERVER} 個")
            next_cursor = result.get("nextCursor")
            if next_cursor in (None, ""):
                return tools
            if not isinstance(next_cursor, str) or len(next_cursor) > 4096:
                raise MCPError("MCP tools/list 的 nextCursor 不合法")
            if next_cursor in seen_cursors:
                raise MCPError("MCP tools/list 重複 nextCursor")
            seen_cursors.add(next_cursor)
            cursor = next_cursor
        raise MCPError(f"MCP tools/list 超過 {MAX_DISCOVERY_PAGES} 頁")

    def call_tool(self, name: str, arguments: dict, timeout: float) -> dict:
        return self.request("tools/call", {"name": name, "arguments": arguments}, timeout)

    def cleanup_report(self):
        return self._scope.cleanup_report()

    def close(self, *, error=None) -> None:
        self._closed.set()
        report = self._scope.close_interactive()
        # Compatibility facade clears its live handle only after release.
        if report.released and not self._request_lock.locked():
            self.proc = None
        if self._job is not None:
            self._job.finish(error=error)

    def __enter__(self):
        return self

    def __exit__(self, _type, _value, _traceback):
        self.close()


def _validate_schema_shape(schema: object, *, depth: int = 0) -> None:
    if depth > 12:
        raise MCPError("inputSchema 巢狀過深")
    if not isinstance(schema, dict):
        raise MCPError("inputSchema 必須是 object")
    ref = schema.get("$ref")
    if ref is not None and (not isinstance(ref, str) or not ref.startswith("#/")):
        raise MCPError("inputSchema 只接受本地 JSON Pointer $ref")
    schema_type = schema.get("type")
    valid_types = {"object", "array", "string", "number", "integer", "boolean", "null"}
    if schema_type is not None:
        types = schema_type if isinstance(schema_type, list) else [schema_type]
        if not types or any(item not in valid_types for item in types):
            raise MCPError("inputSchema 含有不支援的 type")
    properties = schema.get("properties")
    if properties is not None:
        if not isinstance(properties, dict) or len(properties) > 256:
            raise MCPError("inputSchema.properties 不合法或過多")
        for name, child in properties.items():
            if not isinstance(name, str) or not name or len(name) > 128:
                raise MCPError("inputSchema property 名稱不合法")
            _validate_schema_shape(child, depth=depth + 1)
    required = schema.get("required")
    if required is not None and (not isinstance(required, list)
                                 or any(not isinstance(x, str) for x in required)):
        raise MCPError("inputSchema.required 必須是字串陣列")
    additional = schema.get("additionalProperties")
    if additional is not None and not isinstance(additional, bool):
        _validate_schema_shape(additional, depth=depth + 1)
    enum = schema.get("enum")
    if enum is not None and (not isinstance(enum, list) or len(enum) > 256):
        raise MCPError("inputSchema.enum 必須是至多 256 項的 array")
    pattern = schema.get("pattern")
    if pattern is not None:
        if not isinstance(pattern, str) or len(pattern) > 4096:
            raise MCPError("inputSchema.pattern 不合法")
        try:
            re.compile(pattern)
        except re.error as exc:
            raise MCPError(f"inputSchema.pattern 不是有效 regex：{exc}") from exc
    numeric_keywords = ("minimum", "maximum", "exclusiveMinimum",
                        "exclusiveMaximum", "multipleOf")
    if any(key in schema and (not isinstance(schema[key], (int, float))
                              or isinstance(schema[key], bool)
                              or not math.isfinite(float(schema[key])))
           for key in numeric_keywords):
        raise MCPError("inputSchema 的數值限制必須是有限 number")
    if "multipleOf" in schema and schema["multipleOf"] <= 0:
        raise MCPError("inputSchema.multipleOf 必須大於 0")
    if "uniqueItems" in schema and not isinstance(schema["uniqueItems"], bool):
        raise MCPError("inputSchema.uniqueItems 必須是 boolean")
    integer_keywords = ("minLength", "maxLength", "minItems", "maxItems",
                        "minProperties", "maxProperties")
    if any(key in schema and (not isinstance(schema[key], int)
                              or isinstance(schema[key], bool)
                              or schema[key] < 0)
           for key in integer_keywords):
        raise MCPError("inputSchema 的長度限制必須是非負整數")
    items = schema.get("items")
    if items is not None:
        _validate_schema_shape(items, depth=depth + 1)
    for keyword in ("allOf", "anyOf", "oneOf"):
        branches = schema.get(keyword)
        if branches is not None:
            if not isinstance(branches, list) or not branches or len(branches) > 32:
                raise MCPError(f"inputSchema.{keyword} 不合法")
            for child in branches:
                _validate_schema_shape(child, depth=depth + 1)
    for defs_key in ("$defs", "definitions"):
        definitions = schema.get(defs_key)
        if definitions is not None:
            if not isinstance(definitions, dict) or len(definitions) > 128:
                raise MCPError(f"inputSchema.{defs_key} 不合法")
            for child in definitions.values():
                _validate_schema_shape(child, depth=depth + 1)


def _type_set(schema: dict) -> set[str]:
    raw = schema.get("type")
    if isinstance(raw, str):
        return {raw}
    if isinstance(raw, list):
        return {str(item) for item in raw}
    if "properties" in schema:
        return {"object"}
    return set()


def _object_parts(schema: dict, root: dict, *, depth: int = 0) -> tuple[dict, set[str]]:
    """Collect model-visible object fields across local refs/compositions."""
    if depth > 12:
        raise MCPError("inputSchema object composition 巢狀過深")
    schema = _resolve_ref(schema, root)
    properties = dict(schema.get("properties") or {})
    required = set(schema.get("required") or [])
    for branch in schema.get("allOf") or []:
        child_props, child_required = _object_parts(branch, root, depth=depth + 1)
        properties.update(child_props)
        required.update(child_required)
    for keyword in ("anyOf", "oneOf"):
        branches = schema.get(keyword) or []
        if not branches:
            continue
        branch_parts = [_object_parts(branch, root, depth=depth + 1)
                        for branch in branches]
        for child_props, _child_required in branch_parts:
            for name, child in child_props.items():
                properties.setdefault(name, child)
        common_required = set.intersection(
            *(child_required for _props, child_required in branch_parts))
        required.update(common_required)
    invisible = required - set(properties)
    if invisible:
        raise MCPError("inputSchema 有模型無法提供的 required 欄位："
                       + "、".join(sorted(invisible)))
    return properties, required


def _model_schema(schema: dict) -> dict:
    properties, required_set = _object_parts(schema, schema)
    required = [name for name in properties if name in required_set]
    adapted = {}
    for name, child in properties.items():
        types = _type_set(child)
        primitive_boolean = types == {"boolean"}
        item: dict = {"type": "boolean" if primitive_boolean else "string"}
        description = _bounded_text(child.get("description"), 1000).strip()
        if not primitive_boolean and types and types != {"string"}:
            expected = "/".join(sorted(types))
            description = (description + " " if description else "") \
                + f"請以 JSON {expected} 值傳入。"
        if "enum" in child and isinstance(child["enum"], list):
            choices = _bounded_text(json.dumps(child["enum"], ensure_ascii=False), 500)
            description = (description + " " if description else "") + f"允許值：{choices}。"
        if description:
            item["description"] = description
        adapted[name] = item
    result = {"type": "object", "properties": adapted,
              "additionalProperties": False}
    if required:
        result["required"] = required
    return result


def _exposed_name(server_id: str, remote_name: str, used: set[str]) -> str:
    safe = _SAFE_FUNCTION_CHARS.sub("_", remote_name).strip("_") or "tool"
    base = f"mcp__{server_id}__{safe}"
    if len(base) > MAX_TOOL_NAME:
        digest = hashlib.sha256(base.encode("utf-8")).hexdigest()[:8]
        base = base[:MAX_TOOL_NAME - 10].rstrip("_") + "__" + digest
    candidate = base
    if candidate in used:
        digest = hashlib.sha256((server_id + "\0" + remote_name).encode()).hexdigest()[:8]
        candidate = base[:MAX_TOOL_NAME - 10].rstrip("_") + "__" + digest
    if candidate in used:
        raise MCPError("工具名稱 namespace 發生無法消解的碰撞")
    used.add(candidate)
    return candidate


def _parse_tool(config: MCPServerConfig, raw: dict, used: set[str]) -> MCPTool:
    name = raw.get("name")
    if not isinstance(name, str) or not _REMOTE_TOOL_NAME.fullmatch(name):
        raise MCPError("server 回傳不合法的 tool name")
    schema = raw.get("inputSchema", {"type": "object", "properties": {}})
    try:
        encoded = json.dumps(schema, ensure_ascii=False, sort_keys=True).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise MCPError(f"{name} inputSchema 無法編碼成 JSON") from exc
    if len(encoded) > MAX_SCHEMA_BYTES:
        raise MCPError(f"{name} inputSchema 超過 {MAX_SCHEMA_BYTES} bytes")
    _validate_schema_shape(schema)
    types = _type_set(schema)
    if types and "object" not in types:
        raise MCPError(f"{name} inputSchema 最外層必須是 object")
    description = _bounded_text(raw.get("description") or f"MCP tool {name}", 2000)
    return MCPTool(
        server_id=config.server_id, remote_name=name,
        exposed_name=_exposed_name(config.server_id, name, used),
        description=description, input_schema=schema,
        model_schema=_model_schema(schema))


def discover(config: dict, root: Path, *,
             should_stop: Callable[[], bool] | None = None) -> MCPDiscovery:
    """Start configured servers only long enough to discover bounded tool schemas."""
    result = MCPDiscovery()
    if not bool(config.get("qwen_mcp_enabled", False)):
        return result
    servers, diagnostics = load_server_configs(config, root)
    result.diagnostics.extend(diagnostics)
    try:
        discovery_timeout = float(config.get("qwen_mcp_discovery_timeout", 10))
    except (TypeError, ValueError):
        discovery_timeout = 10
        result.diagnostics.append("qwen_mcp_discovery_timeout 無效；改用 10 秒")
    discovery_timeout = max(1.0, min(60.0, discovery_timeout))
    used: set[str] = set()
    for server in servers:
        result.servers[server.server_id] = server
        session = MCPSession(server, should_stop=should_stop)
        try:
            session.start(discovery_timeout)
            raw_tools = session.list_tools(discovery_timeout)
            advertised: set[str] = set()
            for raw in raw_tools:
                remote_name = raw.get("name")
                if isinstance(remote_name, str):
                    if remote_name in advertised:
                        result.diagnostics.append(
                            f"MCP {server.server_id} 重複宣告 {remote_name}；已略過重複項")
                        continue
                    advertised.add(remote_name)
                if "*" not in server.allowed_tools and remote_name not in server.allowed_tools:
                    continue
                try:
                    result.tools.append(_parse_tool(server, raw, used))
                except MCPError as exc:
                    result.diagnostics.append(f"MCP {server.server_id} 工具已略過：{exc}")
            if "*" not in server.allowed_tools:
                missing = sorted(server.allowed_tools - advertised)
                if missing:
                    result.diagnostics.append(
                        f"MCP {server.server_id} allowlist 中未發現：{'、'.join(missing)}")
        except MCPError as exc:
            result.diagnostics.append(f"MCP {server.server_id} 探索失敗：{exc}")
        finally:
            session.close()
    return result


def _metadata_terms(tool: MCPTool) -> set[str]:
    body = f"{tool.server_id} {tool.remote_name} {tool.description}".lower()
    terms = set(_ASCII_WORD.findall(body))
    for run in _CJK_RUN.findall(body):
        terms.update(run[index:index + 2] for index in range(len(run) - 1))
    return terms


def _name_in_text(name: str, body: str) -> bool:
    return bool(re.search(r"(?<![A-Za-z0-9_])" + re.escape(name.lower())
                          + r"(?![A-Za-z0-9_])", body))


def select_relevant(tools: list[MCPTool], text: str, *,
                    include_all: bool = False,
                    explicit_names: set[str] | None = None) -> list[MCPTool]:
    """Select connector tools without injecting every schema into ordinary chat."""
    if explicit_names is not None:
        return [tool for tool in tools if tool.exposed_name in explicit_names]
    if include_all:
        return list(tools)
    body = str(text or "").lower()
    prompt_terms = set(_ASCII_WORD.findall(body))
    for run in _CJK_RUN.findall(body):
        prompt_terms.update(run[index:index + 2] for index in range(len(run) - 1))
    chosen = []
    for tool in tools:
        direct = (_name_in_text(tool.server_id, body)
                  or _name_in_text(tool.remote_name, body)
                  or _name_in_text(tool.exposed_name, body))
        if direct or (prompt_terms & _metadata_terms(tool)):
            chosen.append(tool)
    return chosen


def _resolve_ref(schema: dict, root: dict) -> dict:
    ref = schema.get("$ref")
    if not ref:
        return schema
    node: object = root
    for raw in ref[2:].split("/"):
        key = raw.replace("~1", "/").replace("~0", "~")
        if not isinstance(node, dict) or key not in node:
            raise MCPError(f"inputSchema 找不到 $ref {ref}")
        node = node[key]
    if not isinstance(node, dict):
        raise MCPError(f"inputSchema $ref {ref} 不是 schema object")
    merged = dict(node)
    merged.update({key: value for key, value in schema.items() if key != "$ref"})
    return merged


def _coerce_scalar(value, expected: str):
    if expected == "string":
        return value if isinstance(value, str) else str(value)
    if expected == "boolean":
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            lowered = value.strip().lower()
            if lowered in ("true", "1", "yes", "on"):
                return True
            if lowered in ("false", "0", "no", "off"):
                return False
        raise MCPError("不是 boolean")
    if expected == "integer":
        if isinstance(value, bool):
            raise MCPError("不是 integer")
        if isinstance(value, int):
            return value
        if isinstance(value, str) and re.fullmatch(r"[-+]?\d+", value.strip()):
            return int(value)
        raise MCPError("不是 integer")
    if expected == "number":
        if isinstance(value, bool):
            raise MCPError("不是 number")
        if isinstance(value, (int, float)):
            if math.isfinite(float(value)):
                return value
            raise MCPError("number 必須是有限值")
        if isinstance(value, str):
            try:
                parsed = float(value.strip())
                if math.isfinite(parsed):
                    return parsed
            except ValueError:
                pass
        raise MCPError("不是 number")
    if expected in ("object", "array"):
        parsed = value
        if isinstance(value, str):
            try:
                parsed = json.loads(value)
            except json.JSONDecodeError as exc:
                raise MCPError(f"不是 JSON {expected}") from exc
        if expected == "object" and not isinstance(parsed, dict):
            raise MCPError("不是 object")
        if expected == "array" and not isinstance(parsed, list):
            raise MCPError("不是 array")
        return parsed
    if expected == "null":
        if value is None or (isinstance(value, str) and value.strip().lower() == "null"):
            return None
        raise MCPError("不是 null")
    return value


def _coerce_value(value, schema: dict, root: dict, *, depth: int = 0):
    if depth > 12:
        raise MCPError("參數巢狀過深")
    schema = _resolve_ref(schema, root)
    for keyword in ("oneOf", "anyOf"):
        branches = schema.get(keyword)
        if branches:
            failures = []
            for branch in branches:
                try:
                    return _coerce_value(value, branch, root, depth=depth + 1)
                except MCPError as exc:
                    failures.append(str(exc))
            raise MCPError(f"不符合 {keyword}：{'; '.join(failures[:3])}")
    types = _type_set(schema)
    if not types:
        converted = value
    else:
        failures = []
        converted = value
        for expected in sorted(types, key=lambda item: item == "string"):
            try:
                converted = _coerce_scalar(value, expected)
                break
            except MCPError as exc:
                failures.append(str(exc))
        else:
            raise MCPError("／".join(failures))
    if isinstance(converted, dict):
        properties = schema.get("properties") or {}
        required = schema.get("required") or []
        missing = [name for name in required if name not in converted]
        if missing:
            raise MCPError("缺少必要欄位：" + "、".join(missing))
        if schema.get("additionalProperties") is False:
            unknown = sorted(set(converted) - set(properties))
            if unknown:
                raise MCPError("不允許的欄位：" + "、".join(unknown))
        additional_schema = schema.get("additionalProperties")
        converted = {
            key: (_coerce_value(child, properties[key], root, depth=depth + 1)
                  if key in properties else
                  _coerce_value(child, additional_schema, root, depth=depth + 1)
                  if isinstance(additional_schema, dict) else child)
            for key, child in converted.items()
        }
    elif isinstance(converted, list) and isinstance(schema.get("items"), dict):
        converted = [_coerce_value(item, schema["items"], root, depth=depth + 1)
                     for item in converted]
    for branch in schema.get("allOf") or []:
        converted = _coerce_value(converted, branch, root, depth=depth + 1)
    if "enum" in schema and converted not in schema["enum"]:
        raise MCPError("不在 enum 允許值內")
    if "const" in schema and converted != schema["const"]:
        raise MCPError("不符合 const")
    if isinstance(converted, (int, float)) and not isinstance(converted, bool):
        if "minimum" in schema and converted < schema["minimum"]:
            raise MCPError("小於 minimum")
        if "maximum" in schema and converted > schema["maximum"]:
            raise MCPError("大於 maximum")
        if "exclusiveMinimum" in schema and converted <= schema["exclusiveMinimum"]:
            raise MCPError("未大於 exclusiveMinimum")
        if "exclusiveMaximum" in schema and converted >= schema["exclusiveMaximum"]:
            raise MCPError("未小於 exclusiveMaximum")
        if "multipleOf" in schema:
            quotient = converted / schema["multipleOf"]
            if not math.isclose(quotient, round(quotient), rel_tol=1e-9, abs_tol=1e-9):
                raise MCPError("不符合 multipleOf")
    if isinstance(converted, str):
        if "minLength" in schema and len(converted) < schema["minLength"]:
            raise MCPError("短於 minLength")
        if "maxLength" in schema and len(converted) > schema["maxLength"]:
            raise MCPError("長於 maxLength")
        if "pattern" in schema and re.search(schema["pattern"], converted) is None:
            raise MCPError("不符合 pattern")
    if isinstance(converted, list):
        if "minItems" in schema and len(converted) < schema["minItems"]:
            raise MCPError("少於 minItems")
        if "maxItems" in schema and len(converted) > schema["maxItems"]:
            raise MCPError("多於 maxItems")
        if schema.get("uniqueItems"):
            encoded = [json.dumps(item, sort_keys=True, ensure_ascii=False)
                       for item in converted]
            if len(encoded) != len(set(encoded)):
                raise MCPError("不符合 uniqueItems")
    if isinstance(converted, dict):
        if "minProperties" in schema and len(converted) < schema["minProperties"]:
            raise MCPError("少於 minProperties")
        if "maxProperties" in schema and len(converted) > schema["maxProperties"]:
            raise MCPError("多於 maxProperties")
    return converted


def coerce_arguments(arguments: object, schema: dict) -> dict:
    if not isinstance(arguments, dict):
        raise MCPError("工具參數必須是 object")
    try:
        raw = json.dumps(arguments, ensure_ascii=False).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise MCPError("工具參數不是可序列化的 JSON") from exc
    if len(raw) > MAX_ARGUMENT_BYTES:
        raise MCPError("工具參數超過大小上限")
    converted = _coerce_value(arguments, schema, schema)
    if not isinstance(converted, dict):
        raise MCPError("工具參數最外層必須是 object")
    return converted


def _json_text(value) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2)
    except (TypeError, ValueError):
        return _bounded_text(value, 2000)


def result_text(result: dict, limit: int) -> tuple[str, bool]:
    """Flatten text/structured MCP content and summarize binary payloads."""
    parts: list[str] = []
    content = result.get("content")
    if isinstance(content, list):
        for block in content[:256]:
            if not isinstance(block, dict):
                continue
            kind = block.get("type")
            if kind == "text":
                parts.append(str(block.get("text") or ""))
            elif kind == "resource":
                resource = block.get("resource") or {}
                if isinstance(resource, dict) and isinstance(resource.get("text"), str):
                    parts.append(resource["text"])
                else:
                    parts.append("[MCP binary resource omitted]")
            elif kind == "resource_link":
                parts.append("[MCP resource link] " + _bounded_text(
                    block.get("uri") or block.get("name"), 1000))
            elif kind in ("image", "audio"):
                mime = _bounded_text(block.get("mimeType"), 100)
                parts.append(f"[MCP {kind} payload omitted; mimeType={mime or 'unknown'}]")
            else:
                parts.append(f"[Unsupported MCP content block omitted: {kind!r}]")
    structured = result.get("structuredContent")
    if structured is not None:
        parts.append("structuredContent:\n" + _json_text(structured))
    if not parts:
        remaining = {key: value for key, value in result.items()
                     if key not in ("content", "structuredContent", "isError")}
        parts.append(_json_text(remaining) if remaining else "MCP tool completed with no content.")
    text = "\n\n".join(part for part in parts if part)
    hard_limit = max(500, min(limit, MAX_RESULT_CHARS))
    text = limits.clip(text, hard_limit)
    # limits.clip preserves both head and tail and adds an explanatory marker,
    # so its returned string can be slightly larger than the requested budget.
    # Connector data is an external trust boundary: enforce a true wire cap too.
    if len(text) > hard_limit:
        marker = "\n…（MCP 輸出已截斷）"
        text = text[:max(0, hard_limit - len(marker))] + marker
    return text, bool(result.get("isError"))


class MCPRuntime:
    """Own lazy execution sessions and approvals for exactly one Qwen turn."""

    def __init__(self, discovery: MCPDiscovery, *,
                 should_stop: Callable[[], bool] | None = None,
                 emit_activity: Callable[[str], None] | None = None):
        from ..jobs.manager import current_job
        self._parent = current_job()
        self.discovery = discovery
        self.should_stop = should_stop or (lambda: False)
        self.tools = {tool.exposed_name: tool for tool in discovery.tools}
        self.sessions: dict[str, MCPSession] = {}
        self._retiring: dict[str, MCPSession] = {}
        self._closed = False
        self._closed_sources: set[str] = set()
        self._source_lock = threading.RLock()
        self._source_disposers = {
            name: (lambda server_id=name: self.close_server(server_id))
            for name in discovery.servers}
        self._source_versions = {
            name: hashlib.sha256(json.dumps({
                "protocol": PROTOCOL_VERSION,
                "tools": [{"name": tool.remote_name, "schema": tool.input_schema}
                          for tool in discovery.tools if tool.server_id == name],
            }, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
            for name in discovery.servers}
        self.approved: set[str] = set()
        self.emit_activity = emit_activity

    def _emit(self, text: str) -> None:
        if self.emit_activity is not None:
            try:
                self.emit_activity(text)
            except Exception:
                pass

    def _approve(self, ctx, tool: MCPTool, config: MCPServerConfig,
                 arguments: dict) -> None:
        if config.approval == "never" or tool.exposed_name in self.approved:
            return
        if ctx.ask is None:
            raise ToolError(
                f"{tool.exposed_name} 需要使用者首次確認，但這個介面沒有 ask_user 通道。"
                "請把 server 的 approval 設為 never（只限你信任的 server），"
                "或改用可互動的 TUI/Web。")
        answer = ctx.ask(
            f"允許本回合呼叫 MCP 工具 {tool.exposed_name} 嗎？\n"
            f"Server：{tool.server_id}\n原始工具：{tool.remote_name}\n"
            f"參數：{_bounded_text(_json_text(arguments), 1200)}\n"
            f"功能：{tool.description}\n"
            "MCP annotations 不被視為安全保證；這個工具可能讀寫外部資料。",
            "允許這次|拒絕")
        lowered = str(answer or "").strip().lower()
        denied = (any(word in lowered for word in
                      ("拒絕", "不允許", "不可以", "不同意", "逾時", "停止"))
                  or bool(re.search(r"\b(?:no|deny|denied|reject|rejected)\b",
                                    lowered)))
        allowed = any(word in lowered for word in
                      ("允許", "同意", "可以", "allow", "yes", "批准"))
        if denied or not allowed:
            self._emit(f"MCP 呼叫未獲允許：{tool.exposed_name}")
            raise ToolError(f"使用者未允許呼叫 {tool.exposed_name}")
        self.approved.add(tool.exposed_name)

    def _session(self, config: MCPServerConfig) -> MCPSession:
        with self._source_lock:
            return self._session_locked(config)

    def _session_locked(self, config):
        if self._closed or config.server_id in self._closed_sources:
            raise MCPError("MCP 回合已關閉")
        retiring = self._retiring.get(config.server_id)
        if retiring is not None:
            if not retiring.cleanup_report().released:
                raise MCPError("上一個 MCP session 清理尚未確認；不會重啟 server")
            self._retiring.pop(config.server_id)
        session = self.sessions.get(config.server_id)
        if session is not None:
            return session
        session = MCPSession(config, should_stop=self.should_stop, parent_job=self._parent)
        try:
            session.start(config.timeout)
        except Exception:
            self._retiring[config.server_id] = session
            raise
        self.sessions[config.server_id] = session
        return session

    def call(self, ctx, exposed_name: str, arguments: dict) -> str:
        if self._closed:
            raise ToolError("MCP 回合已關閉")
        tool = self.tools.get(exposed_name)
        if tool is None:
            raise ToolError(f"MCP 工具 {exposed_name} 不在本回合的 discovery snapshot")
        config = self.discovery.servers[tool.server_id]
        if tool.server_id in self._closed_sources:
            raise ToolError("MCP 來源已撤銷；請開始新回合重新探索")
        try:
            converted = coerce_arguments(arguments, tool.input_schema)
            self._approve(ctx, tool, config, converted)
            session = self._session(config)
            # A server may change schemas between discovery and lazy execution.
            # Re-list once and fail closed instead of calling against stale authority.
            current = next((item for item in session.list_tools(config.timeout)
                            if item.get("name") == tool.remote_name), None)
            if current is None:
                raise MCPError(f"server 不再提供 {tool.remote_name}")
            current_schema = current.get("inputSchema", {"type": "object", "properties": {}})
            try:
                current_size = len(json.dumps(
                    current_schema, ensure_ascii=False, sort_keys=True).encode("utf-8"))
            except (TypeError, ValueError) as exc:
                raise MCPError("重新探索的工具 schema 無法編碼") from exc
            if current_size > MAX_SCHEMA_BYTES:
                raise MCPError("重新探索的工具 schema 超過大小上限")
            _validate_schema_shape(current_schema)
            current_types = _type_set(current_schema)
            if current_types and "object" not in current_types:
                raise MCPError("重新探索的工具 schema 最外層不是 object")
            if json.dumps(current_schema, sort_keys=True, ensure_ascii=False) != json.dumps(
                    tool.input_schema, sort_keys=True, ensure_ascii=False):
                raise MCPError("工具 schema 在 discovery 後改變；請開始新回合重新探索")
            self._emit(f"MCP 呼叫：{tool.exposed_name}（server={tool.server_id}）")
            response = session.call_tool(tool.remote_name, converted, config.timeout)
            text, failed = result_text(response, min(config.result_chars,
                                                       ctx.result_max_chars))
            if failed:
                self._emit(f"MCP 工具回報失敗：{tool.exposed_name}")
                raise ToolError("MCP server 回報工具失敗：" + text)
            return text
        except MCPError as exc:
            stale = self.sessions.pop(tool.server_id, None)
            if stale is not None:
                self._retiring[tool.server_id] = stale
                stale.close()
                self._emit(f"MCP 異常連線已要求關閉：{tool.server_id}")
            self._emit(f"MCP 呼叫失敗：{tool.exposed_name}（{exc}）")
            raise ToolError(f"MCP {tool.server_id}/{tool.remote_name}：{exc}") from exc

    def close_server(self, server_id):
        """Dispose one source only; keep uncertain sessions owned for retry."""
        from ..jobs.records import CleanupReport
        with self._source_lock:
            self._closed_sources.add(server_id)
            session = self.sessions.pop(server_id, None)
            if session is not None:
                self._retiring[server_id] = session
            session = self._retiring.get(server_id)
        if session is None:
            return CleanupReport("mcp-source", acquired=False)
        session.close()
        report = session.cleanup_report()
        if report.released:
            with self._source_lock:
                if self._retiring.get(server_id) is session:
                    self._retiring.pop(server_id, None)
        return report

    def close(self) -> None:
        self._closed = True
        count = len(self.sessions)
        for name in self.discovery.servers:
            self.close_server(name)
        if count:
            self._emit(f"MCP 本回合連線已要求關閉（{count} 個 server）")


def build_tool_specs(runtime: MCPRuntime, tools: list[MCPTool]):
    """Build ordinary ToolSpec objects without adding MCP names to global registry."""
    from .tools import ToolSpec

    specs = []
    for tool in tools:
        description = (f"外部 MCP connector（server={tool.server_id}）："
                       f"{tool.description}。首次使用可能要求使用者確認。")

        def handler(ctx, args, name=tool.exposed_name):
            return runtime.call(ctx, name, args)

        specs.append(ToolSpec(
            name=tool.exposed_name,
            description=_bounded_text(description, 2400),
            parameters=tool.model_schema,
            need=NEED_EXEC,
            handler=handler,
            source_id="mcp:" + tool.server_id,
            source_version=runtime._source_versions[tool.server_id],
            source_disposer=runtime._source_disposers[tool.server_id],
            summary=lambda args, name=tool.exposed_name:
                f"{name}（參數欄位："
                f"{'、'.join(sorted(str(key) for key in args)) if isinstance(args, dict) else '格式錯誤'}）",
        ))
    return specs
