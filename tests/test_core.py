"""核心模組測試：sources 解析、sync 水位線、context 輪替（全部用假資料）。"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import ccb.claude_source as claude_source
import ccb.codex_source as codex_source
from ccb.chat.conversation import Conversation
from ccb.config import Project
from ccb.context import Handoff
from ccb.sync import run_sync


def write_codex_session(path, cwd, msgs, subagent=False):
    meta = {"type": "session_meta", "payload": {"cwd": cwd, "id": "x"}}
    if subagent:
        meta["payload"]["thread_source"] = "subagent"
    lines = [json.dumps(meta)]
    for role, text in msgs:
        lines.append(json.dumps(
            {"type": "event_msg", "payload": {"type": role, "message": text}},
            ensure_ascii=False))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


class SyncTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ccb-core-"))
        self.proj_dir = self.tmp / "proj"
        self.codex_dir = self.tmp / "codex-sessions" / "2026" / "01" / "01"
        self.claude_dir = self.tmp / "claude-projects"
        for d in (self.proj_dir, self.codex_dir, self.claude_dir):
            d.mkdir(parents=True)
        # monkeypatch 來源目錄（兩個模組是 from-import，各自 patch）
        self._orig = (codex_source.CODEX_SESSIONS_DIR,
                      claude_source.CLAUDE_PROJECTS_DIR)
        codex_source.CODEX_SESSIONS_DIR = self.tmp / "codex-sessions"
        claude_source.CLAUDE_PROJECTS_DIR = self.claude_dir
        self.project = Project(self.proj_dir)
        self.project.shared_dir.mkdir()

    def tearDown(self):
        codex_source.CODEX_SESSIONS_DIR, claude_source.CLAUDE_PROJECTS_DIR = self._orig

    def _write_claude(self, records, name="s1.jsonl"):
        d = self.claude_dir / claude_source.project_slug(self.proj_dir)
        d.mkdir(parents=True, exist_ok=True)
        (d / name).write_text(
            "\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n",
            encoding="utf-8")

    def test_filtering_dedup_increment(self):
        # chat prompt（含前言）→ 只收真正的使用者訊息
        conv = Conversation.new(self.tmp / "chat")
        conv.add_user("上文"); conv.add_assistant("claude", "opus", "上文回覆", True)
        chat_prompt = conv.build_prompt("codex", "真正的新問題")

        write_codex_session(self.codex_dir / "a.jsonl", str(self.proj_dir), [
            ("user_message", "<environment_context>濾掉</environment_context>"),
            ("user_message", chat_prompt),
            ("agent_message", "看到了。"),
        ])
        write_codex_session(self.codex_dir / "b.jsonl", "/other", [
            ("user_message", "別專案")])
        write_codex_session(self.codex_dir / "c.jsonl", str(self.proj_dir), [
            ("user_message", "子代理")], subagent=True)
        self._write_claude([
            {"type": "user", "message": {"role": "user", "content": "看看 bug"}},
            {"type": "user", "isMeta": True,
             "message": {"role": "user", "content": "meta"}},
            {"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "thinking", "thinking": "内心戲"},
                {"type": "text", "text": "第 42 行修好"}]}},
        ])

        counts = run_sync(self.project, quiet=True)
        self.assertEqual(counts, {"claude": 2, "codex": 2})
        content = Handoff(self.project).read()
        self.assertIn("真正的新問題", content)
        self.assertNotIn("系統交接", content)
        self.assertNotIn("別專案", content)
        self.assertNotIn("子代理", content)
        self.assertNotIn("内心戲", content)

        # 去重
        self.assertEqual(run_sync(self.project, quiet=True),
                         {"claude": 0, "codex": 0})
        # 增量
        with (self.codex_dir / "a.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"type": "event_msg", "payload": {
                "type": "agent_message", "message": "新增行"}}) + "\n")
        self.assertEqual(run_sync(self.project, quiet=True)["codex"], 1)


class RotationTest(unittest.TestCase):
    def test_rotate_archives_oldest(self):
        tmp = Path(tempfile.mkdtemp(prefix="ccb-rot-"))
        (tmp / ".ai-shared").mkdir(parents=True)
        project = Project(tmp)
        project.config_file.write_text(
            json.dumps({"max_handoff_kb": 8, "keep_recent_kb": 4}))
        h = Handoff(project)
        for i in range(30):
            h.append_messages("note", [{"role": "user",
                                        "text": f"第 {i} 批 " + "x" * 500}])
        self.assertLessEqual(h.path.stat().st_size, 8 * 1024)
        archives = list(project.archive_dir.glob("*.md"))
        self.assertTrue(archives)
        self.assertIn("第 29 批", h.read())
        self.assertTrue(any("第 0 批" in a.read_text() for a in archives))


if __name__ == "__main__":
    unittest.main()
