"""Capability contracts and captured CLI/template compatibility; no inference."""
import dataclasses
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ccb.config import (DEFAULTS, EFFORT_SETTINGS, MODEL_VARIANTS, VARIANT_DISPLAY,
                        VARIANT_LIMIT_KEYS, variant_settings)
from ccb.model_profiles import (Fact, Knowledge, ProfileError, resolve_profile)
from ccb.chat import backends
from ccb.agent.client import to_vlm_sampling
from tests.fake_cli import make_cli, read_argv
from tests.test_backends import claude_events, codex_events

FIXTURE = json.loads((Path(__file__).parent / "fixtures/model-profiles-v1.json").read_text())


class ModelProfilesTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ccb-profile-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.weights = self.root / "model"
        self.weights.mkdir()
        (self.weights / "config.json").write_text('{"max_position_embeddings":65536}')
        (self.weights / "tokenizer_config.json").write_text('{"chat_template":"fixture-v1"}')
        self.cfg = {**DEFAULTS, "qwen_model_path": str(self.weights),
                    "qwen_python": sys.executable, "qwen_vlm_python": sys.executable}

    def metadata(self, entries, **top):
        path = self.root / "profiles.json"
        path.write_text(json.dumps({"schema_version": 1, "models": entries, **top}))
        self.cfg["model_capability_metadata"] = str(path)
        return path

    def test_baseline_native_argv_and_safe_mapping(self):
        for row in FIXTURE["native"]:
            with self.subTest(row=row):
                name = row["backend"]
                cfg = {EFFORT_SETTINGS[name][0]: row["requested"]}
                p = resolve_profile(cfg, name, "fixture-model")
                self.assertEqual(p.effective_effort, row["effective"])
                events = claude_events() if name == "claude" else codex_events()
                cli = make_cli(self.root, events)
                with patch.object(backends, "find_" + name, return_value=str(cli)):
                    result = backends.BACKEND_CLASSES[name]().run(
                        "fixture prompt", "fixture-model", row["session"], ".", cfg, lambda *_: None)
                self.assertTrue(result["ok"], result)
                self.assertEqual(read_argv(cli), row["argv"])

    def test_template_and_flavor_fixture(self):
        for row in FIXTURE["qwen"]:
            cfg = {**self.cfg, "qwen_server": row["flavor"],
                   "qwen_enable_thinking": row["thinking"],
                   "qwen_reasoning_effort": row["requested"]}
            p = resolve_profile(cfg, "qwen")
            self.assertEqual(p.template_kwargs(), row["kwargs"])
            sampling = {"chat_template_kwargs": p.template_kwargs()}
            wire = to_vlm_sampling(sampling) if row["flavor"] == "mlx_vlm" else sampling
            self.assertEqual(wire, row["wire"])
            self.assertEqual(p.wire_model, str(self.weights) if row["flavor"] == "mlx_vlm" else "default_model")

    def test_variant_union_and_historical_budgets(self):
        cfg = dict(self.cfg)
        cfg.update({key:str(self.root / name) for name,key in MODEL_VARIANTS.items()})
        for name in ("flash_next", "flash_next_reap", "original", "mlx_6bit", "mlx_8bit"):
            row = FIXTURE["variants"][name]
            cfg.update(qwen_model_variant=name)
            cfg.update(variant_settings(name))
            p = resolve_profile(cfg, "qwen")
            self.assertEqual(MODEL_VARIANTS[name], row["key"])
            self.assertEqual(list(VARIANT_DISPLAY[name]), row["display"])
            self.assertEqual(p.resources.managed_settings, row["settings"])
            self.assertEqual({key:p.settings[key] for key in VARIANT_LIMIT_KEYS}, row["settings"])
            if p.resources.safe_request.value:
                self.assertLessEqual(p.context_tokens + max(p.output_tokens, p.final_output_tokens), p.resources.safe_request.value)
                self.assertEqual(p.resources.resident.knowledge, Knowledge.DECLARED)
            else:
                self.assertIsNone(p.resources.resident.value)
                self.assertEqual(p.resources.resident.knowledge, Knowledge.UNKNOWN)

    def test_snapshot_is_deeply_immutable_and_native_override_is_distinct(self):
        cfg = {**self.cfg, "claude_model":"sonnet", "claude_effort":"high"}
        p = resolve_profile(cfg, "claude", None)
        revision = p.revision
        cfg["claude_effort"] = "low"
        p.settings["claude_effort"] = "low"
        with self.assertRaises(dataclasses.FrozenInstanceError):
            p.effective_effort = "low"
        self.assertIsNone(p.model.identity)
        self.assertEqual(p.effective_effort, "high")
        self.assertEqual(p.revision, revision)
        self.assertEqual(resolve_profile(cfg, "claude").model.identity, "sonnet")

    def test_unknown_native_and_absent_limits_are_not_verified(self):
        p = resolve_profile({"codex_effort":"high"}, "codex", "custom-new-model")
        self.assertIsNone(p.image_input)
        self.assertIsNone(p.model.context.value)
        self.assertIsNone(p.runtime.version.value)
        self.assertEqual(p.effort_status, "unverified-passthrough")
        self.assertIsNone(resolve_profile({}, "codex", "custom-new-model").wire_effort)
        with self.assertRaises(ProfileError):
            Fact(None, Knowledge.VERIFIED, "not evidence")

    def test_metadata_can_only_narrow_transport_and_safe_enums(self):
        self.metadata([{"backend":"qwen", "model":str(self.weights),
                        "image_input":True, "tools":True, "efforts":["low"]}])
        p = resolve_profile({**self.cfg, "qwen_server":"mlx_lm", "qwen_reasoning_effort":"xhigh"}, "qwen")
        self.assertFalse(p.image_input)
        self.assertEqual(p.effective_effort, "low")
        self.assertTrue(p.reasons)
        self.assertEqual(p.model.image_input.knowledge, Knowledge.DECLARED)
        p = resolve_profile(self.cfg, "qwen", runtime_facts={"tools":False})
        self.assertFalse(p.tools)
        self.assertFalse(p.workers)

    def test_invalid_metadata_is_data_only_and_visible_fallback(self):
        for data in ({"import":"danger"}, {"argv":["bad"]}, {"env":{}},
                     {"efforts":["arbitrary"]}, {"image_input":"true"},
                     {"context_tokens":True}, {"source":{}}, {"runtime":[]}):
            self.metadata([{"backend":"qwen", "model":str(self.weights), **data}])
            p = resolve_profile(self.cfg, "qwen")
            self.assertIsNone(p.model.metadata_digest)
            self.assertTrue(any("metadata 未採用" in reason for reason in p.reasons))
        for version in (2, True, "1"):
            self.metadata([], schema_version=version)
            self.assertTrue(resolve_profile(self.cfg, "qwen").reasons)

    def test_metadata_symlink_and_oversize_rejected(self):
        actual = self.metadata([])
        alias = self.root / "alias.json"
        alias.symlink_to(actual)
        self.assertTrue(resolve_profile({**self.cfg,"model_capability_metadata":str(alias)}, "qwen").reasons)
        actual.write_text(" " * 65537)
        self.assertTrue(resolve_profile(self.cfg, "qwen").reasons)
        fifo = self.root / "metadata-pipe"
        os.mkfifo(fifo)
        self.assertTrue(resolve_profile({**self.cfg,"model_capability_metadata":str(fifo)}, "qwen").reasons)
        os.mkfifo(self.weights / "chat_template.jinja")
        self.assertIsNotNone(resolve_profile(self.cfg, "qwen"))

    def test_weight_and_template_changes_invalidate_declarations(self):
        before = resolve_profile(self.cfg, "qwen")
        self.metadata([{"backend":"qwen", "model":str(self.weights), "tools":True,
                        "weights_fingerprint":before.model.weights_fingerprint}])
        self.assertTrue(resolve_profile(self.cfg, "qwen").tools)
        (self.weights / "tokenizer_config.json").write_text('{"chat_template":"changed-template"}')
        after = resolve_profile(self.cfg, "qwen")
        self.assertNotEqual(before.model.template_fingerprint, after.model.template_fingerprint)
        self.assertIsNone(after.tools)
        self.assertTrue(any("fingerprint" in r for r in after.reasons))
        self.assertNotEqual(before.revision, after.revision)

    def test_runtime_change_invalidates_matching_metadata(self):
        before = resolve_profile(self.cfg, "qwen", runtime_facts={"version":"1"})
        self.metadata([{"backend":"qwen", "model":str(self.weights), "tools":True,
                        "runtime_fingerprint":before.runtime.fingerprint}])
        after = resolve_profile(self.cfg, "qwen", runtime_facts={"version":"2"})
        self.assertIsNone(after.tools)
        self.assertTrue(any("fingerprint" in r for r in after.reasons))

    def test_same_unit_caps_reserve_output_and_never_convert_chars(self):
        self.metadata([{"backend":"qwen", "model":str(self.weights),
                        "context_tokens":10000, "output_tokens":500}])
        p = resolve_profile({**self.cfg,"qwen_context_chars":9000}, "qwen")
        self.assertEqual(p.context_tokens, 9500)
        self.assertEqual(p.context_chars, 9000)
        self.assertEqual(p.output_tokens, 500)
        self.assertEqual(p.final_output_tokens, 500)
        self.metadata([{"backend":"qwen", "model":str(self.weights),"context_tokens":1}])
        with self.assertRaises(ProfileError):
            resolve_profile(self.cfg, "qwen")

    def test_venv_python_path_is_preserved_and_no_model_is_loaded(self):
        alias = self.root / "venv-python"
        alias.symlink_to(sys.executable)
        with patch("subprocess.Popen", side_effect=AssertionError("no probing")):
            p = resolve_profile({**self.cfg, "qwen_vlm_python":str(alias), "qwen_server":"mlx_vlm"}, "qwen")
        self.assertEqual(p.runtime.executable, str(alias))
        self.assertEqual(p.model.tokenizer, str(self.weights.resolve()))


if __name__ == "__main__":
    unittest.main()
