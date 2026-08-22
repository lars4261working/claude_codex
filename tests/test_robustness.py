"""壓力測試工作流確認的健壯性回歸：畸形輸入不得讓工具崩潰。"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import ccb.claude_source as claude_source
import ccb.codex_source as codex_source
import ccb.hooks as hooks
from ccb.chat.engine import resolve_image
from ccb.chat.router import classify, classify_by_keyword
from ccb.config import DEFAULTS, Project

# 關鍵字表現在來自設定（routes[*].keywords），測的是預設那一份
DEFAULT_ROUTES = DEFAULTS["routes"]
from ccb.context import Handoff
from ccb.sync import run_sync


class ConfigRobustTest(unittest.TestCase):
    def test_non_dict_config_falls_back(self):
        for content in ("42", '"hi"', "[1,2,3]", "true", "null", "{oops"):
            tmp = Path(tempfile.mkdtemp())
            (tmp / ".ai-shared").mkdir()
            (tmp / ".ai-shared" / "config.json").write_text(content, encoding="utf-8")
            cfg = Project(tmp).config          # 不得拋例外
            self.assertEqual(cfg["claude_permission"], "acceptEdits")  # 退回預設


class EngineImageRobustTest(unittest.TestCase):
    def test_resolve_image_null_byte(self):
        d = Path(tempfile.mkdtemp())
        self.assertIsNone(resolve_image(d, "cid/a\x00b.png"))   # 不得拋 ValueError
        self.assertIsNone(resolve_image(d, "../../etc/passwd"))


class SyncRobustTest(unittest.TestCase):
    def test_non_dict_jsonl_line_does_not_abort_sync(self):
        tmp = Path(tempfile.mkdtemp())
        proj = tmp / "proj"
        cdir = tmp / "codex" / "2026" / "01" / "01"
        cldir = tmp / "claude"
        for x in (proj, cdir, cldir):
            x.mkdir(parents=True)
        self._orig = (codex_source.CODEX_SESSIONS_DIR, claude_source.CLAUDE_PROJECTS_DIR)
        codex_source.CODEX_SESSIONS_DIR = tmp / "codex"
        claude_source.CLAUDE_PROJECTS_DIR = cldir
        try:
            # codex session：meta 正常，但夾一行「合法 JSON 但非物件」
            lines = [json.dumps({"type": "session_meta", "payload": {"cwd": str(proj)}}),
                     "[1,2,3]", "42", '"x"',
                     json.dumps({"type": "event_msg",
                                 "payload": {"type": "agent_message", "message": "嗨"}})]
            (cdir / "s.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
            # claude session：夾非物件行
            cslug = cldir / claude_source.project_slug(proj)
            cslug.mkdir(parents=True)
            (cslug / "c.jsonl").write_text(
                '[1,2,3]\n42\n' + json.dumps(
                    {"type": "assistant", "message": {"content": [
                        {"type": "text", "text": "答"}]}}) + "\n", encoding="utf-8")
            proj_obj = Project(proj)
            proj_obj.shared_dir.mkdir()
            counts = run_sync(proj_obj, quiet=True)   # 不得崩潰
            content = Handoff(proj_obj).read()
            self.assertIn("嗨", content)
            self.assertIn("答", content)
        finally:
            codex_source.CODEX_SESSIONS_DIR, claude_source.CLAUDE_PROJECTS_DIR = self._orig


class RouterRobustTest(unittest.TestCase):
    def test_non_dict_route_value(self):
        tmp = Path(tempfile.mkdtemp())
        (tmp / ".ai-shared").mkdir()
        (tmp / ".ai-shared" / "config.json").write_text(
            json.dumps({"routes": {"general": "claude"}}), encoding="utf-8")  # 值非物件
        r = classify(Project(tmp), "隨便問")     # 不得拋 AttributeError
        self.assertIn(r["backend"], ("claude", "codex"))

    def test_keyword_word_boundary(self):
        # 英文詞邊界：fix 不該在 prefix/suffix 命中、search 不該在 research 命中
        self.assertEqual(classify_by_keyword(DEFAULT_ROUTES, "explain prefix vs suffix"), "general")
        self.assertEqual(classify_by_keyword(DEFAULT_ROUTES, "what is research about"), "general")
        self.assertEqual(classify_by_keyword(DEFAULT_ROUTES, "fix this bug"), "code")


class HooksRobustTest(unittest.TestCase):
    def test_malformed_settings(self):
        for content in ("[1,2,3]", '"hi"', "42", '{"hooks": "notadict"}'):
            tmp = Path(tempfile.mkdtemp())
            (tmp / ".ai-shared").mkdir()
            (tmp / ".claude").mkdir()
            (tmp / ".claude" / "settings.json").write_text(content, encoding="utf-8")
            hooks.install_claude_stop_hook(Project(tmp))   # 不得崩潰
            data = json.loads((tmp / ".claude" / "settings.json").read_text())
            cmds = [h["command"] for g in data["hooks"]["Stop"] for h in g["hooks"]]
            self.assertTrue(any("ccb sync" in c for c in cmds))


if __name__ == "__main__":
    unittest.main()
