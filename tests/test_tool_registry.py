"""Immutable request authority, schema parity and revocable source lifetimes."""

import dataclasses
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from ccb.agent.client import parse_tool_calls_from_text, _normalise_native_call
from ccb.agent.sandbox import Workspace
from ccb.agent.tools import TOOL_SPECS, WRITABLE_WORKER_TOOLS, available_tools, openai_schema, ToolSpec
from ccb.agent.tool_registry import ToolRegistry, RegistryError, wire_bytes
from ccb.jobs.records import CleanupReport


class RegistryTest(unittest.TestCase):
    def test_exact_native_schema_catalog_permissions_and_qwen_parser(self):
        baseline = json.loads((Path(__file__).parent / "fixtures/tool-registry-v1.json").read_text())
        self.assertEqual(openai_schema(list(TOOL_SPECS)), baseline["catalog"])
        with tempfile.TemporaryDirectory() as tmp:
            for key, expected in baseline["profiles"].items():
                if key == "worker":
                    specs = available_tools(Workspace(tmp, permission="workspace-write"),
                                            sorted(WRITABLE_WORKER_TOOLS))
                else:
                    permission, web, parent = key.split(":")
                    specs = available_tools(Workspace(tmp, permission=permission, allow_web=web.endswith("1")),
                                            include_writable_workers=parent.endswith("1"))
                registry = ToolRegistry()
                registry.register(specs)
                snapshot = registry.snapshot()
                try:
                    self.assertEqual(list(snapshot.discovered), expected["names"], key)
                    self.assertEqual(hashlib.sha256(wire_bytes(snapshot.schema())).hexdigest(),
                                     expected["wire_sha256"], key)
                finally:
                    snapshot.close()
                    self.assertTrue(registry.close().released)
        parser = baseline["parser"]
        _, parsed = parse_tool_calls_from_text(parser["xml"])
        native = _normalise_native_call(parser["native"])
        for call in [*parsed, native]:
            self.assertEqual({"name": call.name, "arguments": call.arguments}, parser["expected"])

    def spec(self, name="fixture", handler=lambda _c, _a: "ok"):
        return ToolSpec(name, "fixture", {"type": "object", "properties": {
            "value": {"type": "string"}}, "required": []}, 0, handler, lambda _a: "fixture")

    def test_duplicate_batch_is_atomic_and_other_scopes_are_independent(self):
        one, two = ToolRegistry(scope="one"), ToolRegistry(scope="two")
        original = one.register([self.spec()], source_id="first")[0]
        with self.assertRaisesRegex(RegistryError, "collision"):
            one.register([self.spec("new"), self.spec()], source_id="other")
        snapshot = one.snapshot()
        self.addCleanup(snapshot.close)
        self.assertEqual(snapshot.discovered, ("fixture",))
        self.assertEqual(snapshot.lookup("fixture").id, original.id)
        two.register([self.spec()], source_id="first")
        self.assertNotEqual(two.scope, one.scope)
        with self.assertRaisesRegex(RegistryError, "another scope"):
            two.admit(snapshot, "fixture")

    def test_definition_and_snapshot_cannot_be_mutated_through_caller_objects(self):
        spec = self.spec()
        registry = ToolRegistry()
        registry.register([spec])
        snapshot = registry.snapshot()
        self.addCleanup(snapshot.close)
        expected = snapshot.schema()
        spec.parameters["properties"]["value"]["type"] = "boolean"
        escaped = snapshot.lookup("fixture").definition.to_spec()
        escaped.parameters.clear()
        wire = snapshot.schema()
        wire[0]["function"]["parameters"].clear()
        self.assertEqual(snapshot.schema(), expected)
        with self.assertRaises(dataclasses.FrozenInstanceError):
            snapshot.executable = frozenset()

    def test_discovery_does_not_authorize_guessed_or_forged_request_snapshot(self):
        registry = ToolRegistry()
        registry.register([self.spec("shown"), self.spec("hidden")])
        snapshot = registry.snapshot(shown=["shown"], allowed=["shown", "hidden"])
        self.addCleanup(snapshot.close)
        self.assertIn("hidden", snapshot.discovered)
        with self.assertRaisesRegex(RegistryError, "not shown"):
            registry.admit(snapshot, "hidden")
        forged = dataclasses.replace(snapshot, shown=frozenset({"hidden"}), executable=frozenset({"hidden"}))
        with self.assertRaises(RegistryError):
            registry.admit(forged, "hidden")
        lease = registry.admit(snapshot, "shown")
        self.assertEqual(registry.dispatch(lease).name, "shown")
        with self.assertRaisesRegex(RegistryError, "already dispatched"):
            registry.dispatch(lease)
        self.assertTrue(lease.release(CleanupReport("fixture")))

    def test_revoke_before_dispatch_denies_and_keeps_definition_until_release(self):
        disposed, cancelled = [], []

        def dispose():
            disposed.append(True)
            return CleanupReport("fixture-source")

        registry = ToolRegistry()
        registry.register([self.spec()], source_id="source", disposer=dispose)
        snapshot = registry.snapshot()
        lease = registry.admit(snapshot, "fixture")
        lease.bind_cancel(lambda: cancelled.append(True))
        registry.revoke("source")
        registry.revoke("source")
        with self.assertRaisesRegex(RegistryError, "revoked"):
            registry.dispatch(lease)
        with self.assertRaises(RegistryError):
            registry.admit(snapshot, "fixture")
        self.assertEqual(cancelled, [True])
        snapshot.close()
        self.assertEqual(disposed, [])
        self.assertFalse(lease.release(CleanupReport("fixture", handles_released=False)))
        self.assertEqual(disposed, [])
        self.assertTrue(lease.release(CleanupReport("fixture")))
        self.assertTrue(lease.release(CleanupReport("fixture")))
        self.assertEqual(disposed, [True])
        self.assertTrue(registry.close().released)

    def test_disposal_failure_holds_generation_and_other_sources_still_dispose(self):
        attempted, other = [], []
        permit = []

        def disposer():
            attempted.append(True)
            return CleanupReport("source", handles_released=bool(permit))

        registry = ToolRegistry()
        original = registry.register([self.spec("first"), self.spec("old")],
                                     source_id="source", disposer=disposer)[0]
        registry.revoke("source")
        self.assertEqual(attempted, [True])
        registry.revoke("source")
        self.assertEqual(attempted, [True])
        with self.assertRaisesRegex(RegistryError, "pending"):
            registry.register([self.spec("first")], source_id="source")
        registry.register([self.spec("second")], source_id="second", disposer=lambda:
                          (other.append(True) or CleanupReport("second")))
        registry.revoke("second")
        self.assertEqual(other, [True])
        permit.append(True)
        registry.collect(retry=True)
        replacement = registry.register([self.spec("first")], source_id="source")[0]
        self.assertGreater(replacement.generation, original.generation)
        snapshot = registry.snapshot()
        self.assertEqual(snapshot.discovered, ("first",))
        snapshot.close()
        self.assertTrue(registry.close().released)
