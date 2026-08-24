"""/scope：把專案外的目錄加進 Qwen 的唯讀範圍。

存在的理由是一個真實情境：在 A 專案裡開 ccb，卻想問「B 資料夾裡那份文件在說
什麼」。以前只有兩條路——開 full-access（連危險指令攔截都一起拆掉），或把檔案
複製進專案。/scope 是第三條：只放寬讀取，寫入永遠只能在專案內。
"""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ccb.agent.sandbox import ToolError, Workspace
from ccb.agent.tools import ToolContext, execute
from ccb.chat.controller import TuiController
from ccb.config import Project


class SandboxExtraRootsTest(unittest.TestCase):
    def setUp(self):
        self.proj = Path(tempfile.mkdtemp(prefix="ccb-scope-p-"))
        self.outside = Path(tempfile.mkdtemp(prefix="ccb-scope-o-"))
        (self.outside / "doc.md").write_text("外部文件內容", encoding="utf-8")
        (self.proj / "inside.txt").write_text("專案內", encoding="utf-8")

    def test_outside_is_blocked_without_scope(self):
        ws = Workspace(self.proj)
        with self.assertRaises(ToolError) as ctx:
            ws.resolve(str(self.outside / "doc.md"), must_exist=True)
        # 錯誤訊息要教使用者怎麼解決，不能只說「不行」
        self.assertIn("/scope", str(ctx.exception))

    def test_scope_allows_reading_but_not_writing(self):
        ws = Workspace(self.proj, extra_roots=[str(self.outside)])
        path = ws.resolve(str(self.outside / "doc.md"), must_exist=True)
        self.assertEqual(path.name, "doc.md")
        with self.assertRaises(ToolError) as ctx:
            ws.resolve(str(self.outside / "new.md"), for_write=True)
        message = str(ctx.exception)
        self.assertIn("唯讀", message)
        self.assertIn("/qperm full-access", message)
        self.assertIn(str(self.proj.resolve()), message)
        self.assertNotIn("可以用 `/scope", message,
                         "/scope 永遠不能作為寫入補救方案")

    def test_outside_write_without_scope_never_recommends_read_only_scope(self):
        ws = Workspace(self.proj)
        with self.assertRaises(ToolError) as ctx:
            ws.resolve(str(self.outside / "new.md"), for_write=True)
        message = str(ctx.exception)
        self.assertIn("/scope", message)
        self.assertIn("不能", message)
        self.assertIn("/qperm full-access", message)

    def test_read_file_tool_works_through_scope(self):
        ws = Workspace(self.proj, extra_roots=[str(self.outside)])
        ctx = ToolContext(workspace=ws)
        out, failed = execute(ctx, "read_file", {"path": str(self.outside / "doc.md")})
        self.assertFalse(failed, out)
        self.assertIn("外部文件內容", out)

    def test_write_tools_still_confined_to_project(self):
        ws = Workspace(self.proj, extra_roots=[str(self.outside)])
        ctx = ToolContext(workspace=ws)
        out, failed = execute(ctx, "write_file",
                              {"path": str(self.outside / "hack.txt"),
                               "content": "不該寫得進去"})
        self.assertTrue(failed)
        self.assertFalse((self.outside / "hack.txt").exists(),
                         "額外範圍是唯讀的，寫入必須被擋下")

    def test_nonexistent_extra_root_is_ignored(self):
        """設定寫錯路徑不該讓整個工具層起不來。"""
        ws = Workspace(self.proj, extra_roots=["/definitely/not/here", 12345])
        self.assertEqual(ws.extra_roots, [])

    def test_full_access_ignores_boundaries_entirely(self):
        ws = Workspace(self.proj, permission="full-access")
        self.assertTrue(ws.resolve(str(self.outside / "doc.md"), must_exist=True))


class ScopeCommandTest(unittest.TestCase):
    def setUp(self):
        root = Path(tempfile.mkdtemp(prefix="ccb-scope-c-"))
        (root / ".ai-shared").mkdir()
        self.outside = Path(tempfile.mkdtemp(prefix="ccb-scope-t-"))
        (self.outside / "note.md").write_text("x", encoding="utf-8")
        self.ctl = TuiController(Project(root))

    def notices(self):
        return " ".join(self.ctl.take_notices())

    def test_scope_without_arg_reports_empty(self):
        self.ctl.handle_input("/scope")
        self.assertIn("沒有額外唯讀範圍", self.notices())

    def test_scope_adds_directory(self):
        self.ctl.handle_input(f"/scope {self.outside}")
        self.assertIn("已加入唯讀範圍", self.notices())
        # macOS 的 /var 實際是 /private/var，比對前要跟 resolve() 一致
        self.assertIn(str(self.outside.resolve()), self.ctl.scope_list())

    def test_scope_accepts_a_file_and_uses_its_directory(self):
        """使用者手上通常是檔案路徑，不該逼他自己去掉檔名。"""
        self.ctl.handle_input(f"/scope {self.outside / 'note.md'}")
        self.assertIn(str(self.outside.resolve()), self.ctl.scope_list())

    def test_scope_rejects_missing_directory(self):
        self.ctl.handle_input("/scope /definitely/not/here")
        self.assertIn("找不到目錄", self.notices())

    def test_scope_is_idempotent(self):
        self.ctl.handle_input(f"/scope {self.outside}")
        self.ctl.take_notices()
        self.ctl.handle_input(f"/scope {self.outside}")
        self.assertIn("已經在唯讀範圍內", self.notices())
        self.assertEqual(len(self.ctl.scope_list()), 1)

    def test_scope_clear(self):
        self.ctl.handle_input(f"/scope {self.outside}")
        self.ctl.take_notices()
        self.ctl.handle_input("/scope clear")
        self.assertIn("已清除", self.notices())
        self.assertEqual(self.ctl.scope_list(), [])

    def test_scope_shows_up_on_startup_screen(self):
        self.ctl.handle_input(f"/scope {self.outside}")
        self.assertTrue(any("唯讀範圍" in line for line in self.ctl.startup_info()),
                        "啟動畫面要讓人看到目前放寬了哪些範圍")

    def test_broad_scope_warns(self):
        """開放整個家目錄仍然允許（寫入受限），但一定要講一聲。"""
        self.ctl.handle_input(f"/scope {Path.home()}")
        notices = self.notices()
        self.assertIn("已加入唯讀範圍", notices)
        self.assertIn("非常大", notices)

    def test_qperm_accepts_explicit_mode(self):
        self.ctl.handle_input("/qperm read-only")
        self.assertEqual(self.ctl.qwen_permission, "read-only")
        self.ctl.take_notices()
        self.ctl.handle_input("/qperm 亂打")
        self.assertIn("權限只能是", self.notices())
        self.assertEqual(self.ctl.qwen_permission, "read-only")


class ScopePlumbingTest(unittest.TestCase):
    """/scope 加的範圍要真的傳到後端——中間斷一節就等於沒做。"""

    def test_extra_roots_reach_backend_options(self):
        from tests.fake_backend import make_fake
        import ccb.chat.engine as engine_mod
        from ccb.chat.conversation import Conversation
        from ccb.chat.engine import TurnControl, run_turn

        root = Path(tempfile.mkdtemp(prefix="ccb-scope-pl-"))
        (root / ".ai-shared").mkdir()
        outside = Path(tempfile.mkdtemp(prefix="ccb-scope-pr-"))
        project = Project(root)
        conv = Conversation.new(root / ".ai-shared" / "chat")
        fake = make_fake(reply="ok", session_id=None)
        original = engine_mod.BACKEND_CLASSES
        engine_mod.BACKEND_CLASSES = {"qwen": fake}
        try:
            run_turn(project, conv, root / ".ai-shared" / "chat" / "images",
                     "qwen", "", "問題",
                     {"qwen_extra_roots": [str(outside)]},
                     lambda ev: None, TurnControl())
        finally:
            engine_mod.BACKEND_CLASSES = original
        passed = fake.last_call["options"]["qwen"]["qwen_extra_roots"]
        self.assertIn(str(outside), passed)


if __name__ == "__main__":
    unittest.main()
