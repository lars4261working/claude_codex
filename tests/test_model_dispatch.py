"""Actual argv, HTTP, tokenizer process and product controller contracts."""
import json
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from ccb.config import DEFAULTS, EFFORT_SETTINGS, MODEL_VARIANTS, Project, variant_settings
from ccb.model_profiles import (bind_dispatch, capability_catalog, resolve_profile,
                                validate_local_identity, ProfileError)
from ccb.chat import backends, engine, compact, router, tokens
from ccb.chat.controller import TuiController
from ccb.chat.server import ChatServer
from ccb.chat.conversation import Conversation
from ccb.agent.client import MlxClient, ClientError
from tests.fake_cli import make_cli, read_argv
from tests.test_backends import claude_events, codex_events
from tests.test_qwen_backend import _FakeQwenHandler
from tests.test_model_profiles import FIXTURE


class ModelDispatchTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ccb-model-dispatch-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.handler = type("ProfileHTTPFixture", (_FakeQwenHandler,), {"requests":[], "delay":0})
        self.server = ThreadingHTTPServer(("127.0.0.1",0), self.handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_http)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.cfg = {**DEFAULTS, "qwen_base_url":self.base, "qwen_auto_start":False,
            "qwen_tools":False, "qwen_project_memory":False, "qwen_explore":False,
            "qwen_exact_tokens":False, "auto_compact":False,
            "qwen_python":sys.executable, "qwen_vlm_python":sys.executable,
            "model_capabilities_mode":"enforce"}
        self.cfg.update({key:str(self.root / name) for name,key in MODEL_VARIANTS.items()})

    def close_http(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)

    def project(self):
        project = Project(self.root)
        project.update_config(self.cfg)
        return project

    def metadata(self, backend, model, **extra):
        file = self.root / "capabilities.json"
        file.write_text(json.dumps({"schema_version":1,"models":[
            {"backend":backend,"model":model,**extra}]}))
        self.cfg["model_capability_metadata"] = str(file)

    def test_native_modes_keep_captured_argv_resume_and_send_once(self):
        for mode in ("observe", "enforce"):
            for row in FIXTURE["native"]:
                with self.subTest(mode=mode, row=row):
                    name = row["backend"]
                    events = claude_events() if name == "claude" else codex_events()
                    cli = make_cli(self.root, events)
                    cls = backends.ClaudeBackend if name == "claude" else backends.CodexBackend
                    instance, observations = cls(), []
                    options = {EFFORT_SETTINGS[name][0]:row["requested"],"model_capabilities_mode":mode}
                    with patch.object(backends,"find_"+name,return_value=str(cli)), \
                         patch.object(instance,"_run_cli",wraps=instance._run_cli) as run:
                        result = instance.run("fixture prompt","fixture-model",row["session"],".",
                            options,lambda k,p:observations.append(p) if k=="profile_observation" else None)
                    self.assertTrue(result["ok"],result)
                    self.assertEqual(run.call_count,1)
                    self.assertEqual(read_argv(cli),row["argv"])
                    self.assertEqual(observations[0]["differences"],[])

    def test_known_native_fallback_observe_and_reject_never_retry(self):
        self.metadata("codex","limited",efforts=["","low"])
        for mode in ("observe","enforce"):
            cli = make_cli(self.root,[json.dumps({"type":"turn.failed","error":{"message":"effort rejected"}})],exit_code=1)
            b, seen = backends.CodexBackend(), []
            with patch.object(backends,"find_codex",return_value=str(cli)), \
                 patch.object(b,"_run_cli",wraps=b._run_cli) as run:
                result = b.run("private prompt","limited","existing-session",".",
                    {**self.cfg,"model_capabilities_mode":mode,"codex_effort":"high"},
                    lambda k,p:seen.append(p) if k=="profile_observation" else None)
            argv = read_argv(cli)
            self.assertFalse(result["ok"])
            self.assertIn("effort rejected",result["error"])
            self.assertIn("existing-session",argv)
            self.assertIn("limited",argv)
            self.assertEqual("-c" in argv,mode=="observe")
            self.assertEqual(run.call_count,1)
            self.assertEqual(seen[0]["differences"],["effort"] if mode=="observe" else [])
            self.assertNotIn("private prompt",json.dumps(seen))
            self.assertNotIn("existing-session",json.dumps(seen))

    def test_http_profile_is_bound_once_and_observer_only_sends_legacy(self):
        for mode in ("observe","enforce"):
            for flavor in ("mlx_lm","mlx_vlm"):
                for thinking in (True,False):
                    cfg = {**self.cfg,"model_capabilities_mode":mode,"qwen_server":flavor,
                           "qwen_enable_thinking":thinking,"qwen_reasoning_effort":"xhigh"}
                    p = resolve_profile(cfg,"qwen")
                    client = MlxClient(self.base,flavor=flavor,model=p.wire_model)
                    client.model_profile = p
                    observations = []
                    client.profile_observer = observations.append
                    sampling = {"max_tokens":100,"chat_template_kwargs":
                        {"enable_thinking":thinking,**({"reasoning_effort":"medium"} if thinking else {})}}
                    before = len(self.handler.requests)
                    client.stream([{"role":"user","content":"private prompt"}],sampling=sampling)
                    client.close()
                    self.assertEqual(len(self.handler.requests),before+1)
                    body = self.handler.requests[-1]
                    kwargs = body if flavor=="mlx_vlm" else body["chat_template_kwargs"]
                    self.assertEqual(body["model"],p.wire_model)
                    if thinking:
                        self.assertEqual(kwargs["reasoning_effort"],"xhigh" if mode=="enforce" else "medium")
                    else:
                        self.assertNotIn("reasoning_effort",kwargs)
                    self.assertEqual(observations[0]["differences"],["effort"] if thinking and mode=="observe" else [])
                    self.assertNotIn("private prompt",json.dumps(observations))

    def test_final_override_cannot_reenable_thinking_or_expand_output(self):
        p = resolve_profile({**self.cfg,"qwen_enable_thinking":True,"qwen_reasoning_effort":"xhigh"},"qwen")
        client = MlxClient(self.base,flavor=p.runtime.flavor,model=p.wire_model)
        client.model_profile = p
        client.stream([{"role":"user","content":"final"}],sampling={"max_tokens":99999,
            "chat_template_kwargs":{"enable_thinking":False,"reasoning_effort":"xhigh"}})
        body = self.handler.requests[-1]
        kwargs = body if p.runtime.flavor=="mlx_vlm" else body["chat_template_kwargs"]
        self.assertFalse(kwargs["enable_thinking"])
        self.assertNotIn("reasoning_effort",kwargs)
        self.assertEqual(body["max_tokens"],p.final_output_tokens)
        client.close()
        with self.assertRaises(ClientError):
            wrong = MlxClient(self.base,flavor="mlx_lm" if p.runtime.flavor=="mlx_vlm" else "mlx_vlm")
            wrong.model_profile = p
            wrong.stream([{"role":"user","content":"wrong"}])

    def test_controller_and_web_catalog_share_model_choices_and_revision(self):
        self.metadata("codex","limited",efforts=["","low"])
        project = self.project()
        ctl, hub = TuiController(project), ChatServer(project)
        ctl.mode, ctl.model = "codex","limited"
        expected = hub.capabilities({"codex":"limited"})
        self.assertEqual(ctl.capabilities()["revision"],expected["revision"])
        row = next(item for item in ctl.settings_items() if item["key"]=="codex_effort")
        self.assertEqual(row["options"],["","low"])
        ctl.set_effort("high")
        self.assertNotEqual(project.config["codex_effort"],"high")
        ok, _ = hub.update_settings({"codex_effort":"high"},{"codex":"limited"})
        self.assertFalse(ok)
        ctl.set_effort("low")
        self.assertEqual(project.config["codex_effort"],"low")
        unknown = hub.capabilities({"codex":"unfamiliar"})["backends"]["codex"]
        self.assertEqual(unknown["effort"]["status"],"unverified-passthrough")
        self.assertIsNone(unknown["profile"]["model"]["context"]["value"])

    def test_engine_freezes_before_compact_and_actual_wire_uses_that_variant(self):
        self.cfg.update(qwen_model_variant="mlx_6bit",qwen_server="mlx_vlm")
        project = self.project()
        conv = Conversation.new(project.shared_dir / "chat")
        control, events = engine.TurnControl(), []
        before = resolve_profile(project.config,"qwen")
        def switch_during_compact(*_args):
            project.update_config({"qwen_model_variant":"original","qwen_reasoning_effort":"xhigh"})
            return False
        with patch.object(engine,"BACKEND_CLASSES",{"qwen":backends.QwenBackend}), \
             patch.object(compact,"maybe_auto_compact",side_effect=switch_during_compact):
            result = engine.run_turn(project,conv,project.shared_dir / "chat/images",
                                     "qwen","arbitrary display","hello",{},events.append,control)
        self.assertTrue(result["ok"],result)
        self.assertEqual(result["model_profile"]["revision"],before.revision)
        self.assertEqual(self.handler.requests[-1]["model"],self.cfg["qwen_mlx_6bit_path"])
        self.assertEqual(control.model_profile.model.variant,"mlx_6bit")
        self.assertEqual(resolve_profile(project.config,"qwen").model.variant,"original")
        self.assertTrue(any(row["phase"]=="chat-http" for row in result["profile_diagnostics"]))

    def test_known_image_rejected_before_model_or_mcp_start_and_user_retained(self):
        self.cfg.update(qwen_server="mlx_lm",qwen_mcp_enabled=True)
        project = self.project()
        picture = self.root / "attached.png"
        picture.write_bytes(b"\x89PNG\r\n\x1a\nfixture")
        conv = Conversation.new(project.shared_dir / "chat")
        message = f"看看圖片 {picture}"
        with patch.object(engine,"BACKEND_CLASSES",{"qwen":backends.QwenBackend}), \
             patch.object(backends._QWEN_MANAGER,"ensure") as ensure, \
             patch.object(backends.mcp_mod,"discover") as discover:
            result = engine.run_turn(project,conv,project.shared_dir / "chat/images",
                                     "qwen","",message,{},lambda _:None,engine.TurnControl())
        self.assertFalse(result["ok"])
        self.assertIn("不支援圖片",result["error"])
        ensure.assert_not_called()
        discover.assert_not_called()
        self.assertEqual(conv.messages[0]["text"],message)
        self.assertEqual(self.handler.requests,[])

    def test_summary_and_classifier_capture_thinking_off(self):
        self.cfg.update(qwen_enable_thinking=True,qwen_reasoning_effort="xhigh")
        project = self.project()
        with patch.object(backends,"BACKEND_CLASSES",{"qwen":backends.QwenBackend}):
            text,error = compact.summarize(project,[{"role":"user","text":"summarize fixture"}],backend="qwen")
        self.assertTrue(text,error)
        first = self.handler.requests[-1]
        kwargs = first if self.cfg["qwen_server"]=="mlx_vlm" else first["chat_template_kwargs"]
        self.assertFalse(kwargs["enable_thinking"])
        self.assertNotIn("reasoning_effort",kwargs)
        router._classify_by_qwen(project,{"general":{"backend":"qwen"}},"test")
        last = self.handler.requests[-1]
        kwargs = last if self.cfg["qwen_server"]=="mlx_vlm" else last["chat_template_kwargs"]
        self.assertFalse(kwargs["enable_thinking"])
        self.assertNotIn("reasoning_effort",kwargs)

    def test_variant_chain_through_web_resets_all_managed_keys(self):
        from ccb.config import VARIANT_LIMIT_KEYS
        hub = ChatServer(self.project())
        for variant in ("flash_next","flash_next_reap","original"):
            ok,note = hub.update_settings({"qwen_model_variant":variant})
            self.assertTrue(ok,note)
            cfg = hub.project.config
            self.assertEqual({key:cfg[key] for key in VARIANT_LIMIT_KEYS},variant_settings(variant))
            p = resolve_profile(cfg,"qwen")
            self.assertEqual(p.tools,variant!="flash_next" if p.model.tools.value is not None else False if variant=="flash_next" else None)

    def test_real_tokenizer_process_uses_frozen_python_model_and_template(self):
        model = self.root / "weights"
        model.mkdir()
        (model / "tokenizer_config.json").write_text('{"chat_template":"snapshot-v1"}')
        executable, receipt = self.root / "python-fixture", self.root / "tokenizer.json"
        executable.write_text(f"#!{sys.executable}\n" +
            "import sys,json\nfrom pathlib import Path\n" +
            f"receipt=Path({str(receipt)!r})\n" +
            "for line in sys.stdin:\n req=json.loads(line)\n" +
            " receipt.write_text(json.dumps({'model':sys.argv[-1],'request':req}))\n" +
            " print(json.dumps({'ok':True,'id':req['id'],'tokens':17}),flush=True)\n")
        executable.chmod(0o700)
        cfg = {**self.cfg,"qwen_server":"mlx_vlm","qwen_exact_tokens":True,
               "qwen_model_path":str(model),"qwen_vlm_python":str(executable),"qwen_enable_thinking":False}
        frozen,p = bind_dispatch(cfg,"qwen")
        frozen.update(qwen_model_path="/wrong/model",qwen_vlm_python="/wrong/python")
        try:
            counted = tokens.count_chat_tokens(frozen,[{"role":"user","content":"count fixture"}],
                chat_template_kwargs={"enable_thinking":False,"reasoning_effort":"xhigh"})
            self.assertTrue(counted.exact,counted.error)
            self.assertEqual(counted.tokens,17)
            row = json.loads(receipt.read_text())
            self.assertEqual(row["model"],str(model.resolve()))
            self.assertNotIn("reasoning_effort",row["request"]["chat_template_kwargs"])
            (model / "tokenizer_config.json").write_text('{"chat_template":"changed-v2"}')
            with self.assertRaises(ProfileError):
                validate_local_identity(p)
            self.assertNotEqual(resolve_profile(cfg,"qwen").revision,p.revision)
        finally:
            with tokens._WORKERS_LOCK:
                worker = tokens._WORKERS.pop((str(executable),str(model.resolve())),None)
            if worker:
                worker.close()


if __name__ == "__main__":
    unittest.main()
