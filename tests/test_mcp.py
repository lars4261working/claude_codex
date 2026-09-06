"""MCP stdio discovery/execution tests using a deterministic local fake server."""

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ccb.agent import mcp
from ccb.agent.sandbox import Workspace
from ccb.agent.tools import ToolContext, execute


_FAKE_SERVER = r'''#!/usr/bin/env python3
import json
import os
import sys
import time

mode = os.environ.get("MCP_MODE", "normal")
log_path = os.environ.get("MCP_LOG", "")

def log(text):
    if log_path:
        with open(log_path, "a", encoding="utf-8") as stream:
            stream.write(text + "\n")

def send(value):
    sys.stdout.write(json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n")
    sys.stdout.flush()

log("started:" + str(os.getpid()))
for line in sys.stdin:
    message = json.loads(line)
    log("recv:" + str(message.get("method") or message.get("id")))
    if message.get("method") == "initialize":
        if mode == "hang_init":
            time.sleep(30)
            continue
        if mode == "server_request":
            send({"jsonrpc":"2.0","id":900,"method":"roots/list","params":{}})
            reply = json.loads(sys.stdin.readline())
            log("server_reply:" + str((reply.get("error") or {}).get("code")))
        version = "2099-01-01" if mode == "bad_version" else "2025-11-25"
        send({"jsonrpc":"2.0","id":message["id"],"result":{
            "protocolVersion":version,"capabilities":{"tools":{}},
            "serverInfo":{"name":"fake","version":"1"}}})
    elif message.get("method") == "notifications/initialized":
        log("initialized")
    elif message.get("method") == "tools/list":
        cursor = (message.get("params") or {}).get("cursor")
        echo_schema = {"type":"object","properties":{
            "text":{"type":"string","description":"text to echo"},
            "count":{"type":"integer","minimum":1}},
            "required":["text","count"],"additionalProperties":False}
        if mode == "changed_schema":
            echo_schema["properties"]["extra"] = {"type":"string"}
        if cursor is None:
            result = {"tools":[
                {"name":"echo","description":"Echo text through demo connector",
                 "inputSchema":echo_schema},
                {"name":"denied","description":"Not allowlisted",
                 "inputSchema":{"type":"object","properties":{}}}],
                "nextCursor":"page-2"}
        else:
            result = {"tools":[
                {"name":"failure","description":"Return an MCP tool error",
                 "inputSchema":{"type":"object","properties":{}}},
                {"name":"binary","description":"Return bounded binary metadata",
                 "inputSchema":{"type":"object","properties":{}}}]}
        send({"jsonrpc":"2.0","id":message["id"],"result":result})
    elif message.get("method") == "tools/call":
        params = message.get("params") or {}
        name = params.get("name")
        args = params.get("arguments") or {}
        log("call:" + str(name) + ":" + json.dumps(args, sort_keys=True))
        if name == "failure":
            result = {"isError":True,"content":[{"type":"text","text":"remote failed"}]}
        elif name == "binary":
            result = {"content":[
                {"type":"image","mimeType":"image/png","data":"A" * 200000},
                {"type":"text","text":"Z" * 5000}]}
        else:
            result = {"content":[{"type":"text","text":"echo:" + args["text"]}],
                      "structuredContent":{"count":args["count"],
                                           "count_type":type(args["count"]).__name__}}
        send({"jsonrpc":"2.0","id":message["id"],"result":result})
log("eof")
'''


class MCPTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="ccb-mcp-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.server = self.root / "fake_mcp.py"
        self.server.write_text(_FAKE_SERVER, encoding="utf-8")
        self.log = self.root / "server.log"

    def raw_server(self, **overrides):
        value = {
            "command": [sys.executable, str(self.server)],
            "env": {"MCP_MODE": "normal", "MCP_LOG": str(self.log)},
            "tools": ["echo", "failure", "binary"],
            "approval": "first-use",
            "timeout": 3,
            "result_chars": 1000,
        }
        value.update(overrides)
        return value

    def config(self, **server_overrides):
        return {"qwen_mcp_enabled": True,
                "qwen_mcp_discovery_timeout": 2,
                "qwen_mcp_servers": {"demo": self.raw_server(**server_overrides)}}

    def discovery(self, **overrides):
        return mcp.discover(self.config(**overrides), self.root)

    def test_disabled_by_default_starts_nothing(self):
        result = mcp.discover({"qwen_mcp_servers": {"demo": self.raw_server()}},
                              self.root)
        self.assertEqual(result.tools, [])
        self.assertFalse(self.log.exists())

    def test_revoking_one_source_keeps_other_session_and_stable_metadata(self):
        config = self.config(approval="never", tools=["echo"])
        config["qwen_mcp_servers"]["second"] = self.raw_server(approval="never", tools=["echo"])
        discovery = mcp.discover(config, self.root)
        runtime = mcp.MCPRuntime(discovery)
        self.addCleanup(runtime.close)
        specs = mcp.build_tool_specs(runtime, discovery.tools)
        ctx = ToolContext(Workspace(self.root, permission="workspace-write"))
        args = {"text": "hello", "count": "1"}
        for spec in specs:
            self.assertIn("echo:hello", runtime.call(ctx, spec.name, args))
        first = runtime.sessions["demo"].proc
        second = runtime.sessions["second"].proc
        self.assertTrue(runtime.close_server("demo").released)
        self.assertIsNotNone(first.poll())
        self.assertIsNone(second.poll())
        self.assertTrue(runtime.close_server("demo").released)
        with self.assertRaises(mcp.ToolError):
            runtime.call(ctx, "mcp__demo__echo", args)
        self.assertIn("echo:hello", runtime.call(ctx, "mcp__second__echo", args))
        rebuilt = mcp.build_tool_specs(runtime, [discovery.tools[-1]])[0]
        original = next(spec for spec in specs if spec.name == rebuilt.name)
        self.assertEqual(rebuilt.source_version, original.source_version)
        self.assertIs(rebuilt.source_disposer, original.source_disposer)

    def test_configuration_requires_explicit_allowlist_and_argv(self):
        cfg = {"qwen_mcp_servers": {
            "missing-tools": {"command": [sys.executable, str(self.server)]},
            "shell-string": {"command": "python fake.py", "tools": ["echo"]},
        }}
        servers, diagnostics = mcp.load_server_configs(cfg, self.root)
        self.assertEqual(servers, [])
        self.assertEqual(len(diagnostics), 2)
        self.assertIn("tools 必須明確列出", diagnostics[0])
        self.assertIn("argv 陣列", diagnostics[1])

    def test_environment_reference_is_resolved_without_logging_secret(self):
        old = os.environ.get("CCB_MCP_TEST_SECRET")
        os.environ["CCB_MCP_TEST_SECRET"] = "super-secret"
        self.addCleanup(lambda: (os.environ.__setitem__("CCB_MCP_TEST_SECRET", old)
                                 if old is not None
                                 else os.environ.pop("CCB_MCP_TEST_SECRET", None)))
        raw = self.raw_server(env={"TOKEN": "${CCB_MCP_TEST_SECRET}"})
        servers, diagnostics = mcp.load_server_configs(
            {"qwen_mcp_servers": {"demo": raw}}, self.root)
        self.assertEqual(diagnostics, [])
        self.assertEqual(servers[0].env["TOKEN"], "super-secret")
        self.assertNotIn("super-secret", repr(servers[0].command))

    def test_initialization_pagination_allowlist_and_namespace(self):
        result = self.discovery(tools=["echo", "failure"])
        self.assertEqual(result.diagnostics, [])
        self.assertEqual([tool.remote_name for tool in result.tools],
                         ["echo", "failure"])
        self.assertEqual([tool.exposed_name for tool in result.tools],
                         ["mcp__demo__echo", "mcp__demo__failure"])
        self.assertEqual(result.tools[0].model_schema["properties"]["count"]["type"],
                         "string")
        log = self.log.read_text(encoding="utf-8")
        self.assertIn("recv:initialize", log)
        self.assertIn("recv:tools/list", log)

    def test_unsupported_server_request_gets_json_rpc_error(self):
        result = self.discovery(env={"MCP_MODE": "server_request",
                                     "MCP_LOG": str(self.log)}, tools=["echo"])
        self.assertEqual(len(result.tools), 1)
        self.assertIn("server_reply:-32601", self.log.read_text(encoding="utf-8"))

    def test_bad_protocol_and_timeout_are_bounded_and_cleaned_up(self):
        bad = self.discovery(env={"MCP_MODE": "bad_version",
                                  "MCP_LOG": str(self.log)})
        self.assertEqual(bad.tools, [])
        self.assertIn("protocolVersion", bad.diagnostics[0])

        server, diagnostics = mcp.load_server_configs(
            {"qwen_mcp_servers": {"demo": self.raw_server(
                env={"MCP_MODE": "hang_init", "MCP_LOG": str(self.log)})}}, self.root)
        self.assertEqual(diagnostics, [])
        session = mcp.MCPSession(server[0])
        started = time.monotonic()
        with self.assertRaisesRegex(mcp.MCPError, "逾時"):
            session.start(0.15)
        self.assertLess(time.monotonic() - started, 2)
        self.assertIsNone(session.proc)

    def test_relevance_selection_does_not_pollute_ordinary_chat(self):
        tools = self.discovery().tools
        self.assertEqual(mcp.select_relevant(tools, "你好，今天天氣如何"), [])
        chosen = mcp.select_relevant(tools, "請用 demo connector echo 這段話")
        self.assertEqual(chosen[0].exposed_name, "mcp__demo__echo")
        manual = mcp.select_relevant(
            tools, "unrelated", explicit_names={"mcp__demo__binary"})
        self.assertEqual([item.remote_name for item in manual], ["binary"])

    def _runtime(self, *, approval="first-use", tools=None):
        discovery = self.discovery(approval=approval, tools=tools or ["echo"])
        runtime = mcp.MCPRuntime(discovery)
        specs = mcp.build_tool_specs(runtime, discovery.tools)
        return runtime, specs

    def test_first_use_approval_argument_coercion_and_execution(self):
        runtime, specs = self._runtime()
        self.addCleanup(runtime.close)
        questions = []
        ctx = ToolContext(
            workspace=Workspace(self.root, permission="workspace-write"),
            result_max_chars=2000,
            ask=lambda question, options: questions.append((question, options))
            or "使用者回答：允許這次",
            allowed_tools=frozenset(spec.name for spec in specs),
            dynamic_tools={spec.name: spec for spec in specs})
        output, failed = execute(ctx, "mcp__demo__echo", {"text": "hi", "count": "12"})
        self.assertFalse(failed)
        self.assertIn("echo:hi", output)
        self.assertIn('"count_type": "int"', output)
        output, failed = execute(ctx, "mcp__demo__echo", {"text": "again", "count": "2"})
        self.assertFalse(failed)
        self.assertEqual(len(questions), 1)
        question, options = questions[0]
        self.assertIn("原始工具：echo", question)
        self.assertIn('"count": 12', question)
        self.assertEqual(options, "允許這次|拒絕")

    def test_guessed_dynamic_tool_name_is_not_executable(self):
        runtime, specs = self._runtime(approval="never")
        self.addCleanup(runtime.close)
        guessed = "mcp__demo__made_up"
        ctx = ToolContext(
            workspace=Workspace(self.root, permission="workspace-write"),
            allowed_tools=frozenset([guessed]),
            dynamic_tools={spec.name: spec for spec in specs})
        output, failed = execute(ctx, guessed, {})
        self.assertTrue(failed)
        self.assertIn("沒有名為", output)
        self.assertEqual(runtime.sessions, {})

    def test_denied_or_missing_approval_starts_no_execution_session(self):
        runtime, specs = self._runtime()
        self.addCleanup(runtime.close)
        ctx = ToolContext(
            workspace=Workspace(self.root, permission="workspace-write"),
            ask=lambda _question, _options: "使用者回答：拒絕",
            allowed_tools=frozenset(spec.name for spec in specs),
            dynamic_tools={spec.name: spec for spec in specs})
        _, failed = execute(ctx, specs[0].name, {"text": "x", "count": "1"})
        self.assertTrue(failed)
        self.assertEqual(runtime.sessions, {})

        no_ask = ToolContext(
            workspace=Workspace(self.root, permission="workspace-write"),
            allowed_tools=frozenset(spec.name for spec in specs),
            dynamic_tools={spec.name: spec for spec in specs})
        _, failed = execute(no_ask, specs[0].name, {"text": "x", "count": "1"})
        self.assertTrue(failed)
        self.assertEqual(runtime.sessions, {})

    def test_never_approval_is_explicit_bypass_and_read_only_still_blocks(self):
        runtime, specs = self._runtime(approval="never")
        self.addCleanup(runtime.close)
        writable = ToolContext(
            workspace=Workspace(self.root, permission="workspace-write"),
            allowed_tools=frozenset(spec.name for spec in specs),
            dynamic_tools={spec.name: spec for spec in specs})
        _, failed = execute(writable, specs[0].name, {"text": "x", "count": "1"})
        self.assertFalse(failed)

        readonly = ToolContext(
            workspace=Workspace(self.root, permission="read-only"),
            allowed_tools=frozenset(spec.name for spec in specs),
            dynamic_tools={spec.name: spec for spec in specs})
        _, failed = execute(readonly, specs[0].name, {"text": "x", "count": "1"})
        self.assertTrue(failed)

    def test_remote_tool_error_and_binary_result_are_bounded(self):
        runtime, specs = self._runtime(approval="never", tools=["failure", "binary"])
        self.addCleanup(runtime.close)
        ctx = ToolContext(
            workspace=Workspace(self.root, permission="workspace-write"),
            result_max_chars=800,
            allowed_tools=frozenset(spec.name for spec in specs),
            dynamic_tools={spec.name: spec for spec in specs})
        output, failed = execute(ctx, "mcp__demo__failure", {})
        self.assertTrue(failed)
        self.assertIn("remote failed", output)
        output, failed = execute(ctx, "mcp__demo__binary", {})
        self.assertFalse(failed)
        self.assertIn("image payload omitted", output)
        self.assertNotIn("A" * 100, output)
        self.assertLessEqual(len(output), 801)

    def test_runtime_close_terminates_process_group(self):
        runtime, specs = self._runtime(approval="never")
        ctx = ToolContext(
            workspace=Workspace(self.root, permission="workspace-write"),
            allowed_tools=frozenset(spec.name for spec in specs),
            dynamic_tools={spec.name: spec for spec in specs})
        _, failed = execute(ctx, specs[0].name, {"text": "x", "count": "1"})
        self.assertFalse(failed)
        proc = runtime.sessions["demo"].proc
        self.assertIsNotNone(proc)
        runtime.close()
        self.assertIsNotNone(proc.poll())
        self.assertEqual(runtime.sessions, {})

    def test_stale_schema_fails_closed(self):
        discovery = self.discovery(tools=["echo"])
        changed = self.config(tools=["echo"], env={"MCP_MODE": "changed_schema",
                                                    "MCP_LOG": str(self.log)})
        servers, diagnostics = mcp.load_server_configs(changed, self.root)
        self.assertEqual(diagnostics, [])
        discovery.servers["demo"] = servers[0]
        runtime = mcp.MCPRuntime(discovery)
        self.addCleanup(runtime.close)
        specs = mcp.build_tool_specs(runtime, discovery.tools)
        ctx = ToolContext(
            workspace=Workspace(self.root, permission="workspace-write"),
            allowed_tools=frozenset(spec.name for spec in specs),
            dynamic_tools={spec.name: spec for spec in specs}, ask=None)
        # Use approval=never in the execution snapshot so the schema check is reached.
        discovery.servers["demo"] = mcp.MCPServerConfig(
            **{**servers[0].__dict__, "approval": "never"})
        output, failed = execute(ctx, specs[0].name, {"text": "x", "count": "1"})
        self.assertTrue(failed)
        self.assertIn("schema", output)


if __name__ == "__main__":
    unittest.main()
