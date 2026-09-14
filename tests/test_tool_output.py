"""有界但可取回的工具輸出（agent-context-budget / qwen-agent-tools）。

驗的是一件事：截斷仍然看得見，但**不再是終局**——被省略的中段落在工作區裡，
用既有的 `read_file` 就能拿回來，不必重跑原來的工具。

一律用 tempfile 暫存工作區；不呼叫任何模型，不碰使用者的真實檔案。
"""

import dataclasses
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ccb.agent import limits, tool_output as tool_output_mod
from ccb.agent.sandbox import Workspace
from ccb.agent.tools import TOOLS, ToolContext, execute


class _TmpWorkspace(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="ccb-tool-output-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def ws(self, permission="workspace-write"):
        return Workspace(self.root, permission=permission)

    def run_tool(self, text, *, limit=100, ctx=None, name="list_dir"):
        """讓 list_dir 回傳指定文字，走完整的 execute() 路徑。"""
        original = TOOLS[name]
        TOOLS[name] = dataclasses.replace(
            original, handler=lambda _ctx, _args: text)
        try:
            ctx = ctx or ToolContext(workspace=self.ws(), result_max_chars=limit)
            return execute(ctx, name, {}), ctx
        finally:
            TOOLS[name] = original


# ================================================== 1. 落盤與取回

class PersistenceTest(_TmpWorkspace):
    def test_oversized_output_is_persisted_and_path_is_offered(self):
        """超過上限 → 預覽 + 省略標記 + 可讀路徑。"""
        long_text = "START" + ("A" * 600) + "END"
        (result, failed), ctx = self.run_tool(long_text)

        self.assertFalse(failed)
        self.assertIn("中間省略", result)
        self.assertIn("完整輸出已保存在", result)
        self.assertIsNotNone(ctx.tool_output)

        rel = result.split("`")[1]
        stored = self.root / rel
        self.assertTrue(stored.is_file(), f"{rel} 應該真的存在")
        self.assertEqual(stored.read_text(encoding="utf-8"), long_text)

    def test_offered_path_is_inside_the_workspace_and_relative(self):
        """路徑必須是工作區相對的，模型才能直接餵給 read_file。"""
        (result, _), _ = self.run_tool("B" * 700)
        rel = result.split("`")[1]

        self.assertFalse(Path(rel).is_absolute())
        resolved = (self.root / rel).resolve()
        self.assertTrue(str(resolved).startswith(str(self.root.resolve())))

    def test_read_file_recovers_the_omitted_middle(self):
        """spec：讀那個路徑就拿得回完整輸出，不必重跑原來的工具。"""
        middle = "NEEDLE-IN-THE-MIDDLE"
        long_text = ("A" * 300) + middle + ("Z" * 300)
        (result, _), _ = self.run_tool(long_text)

        # 預覽裡確實看不到中段——不然這個測試什麼都沒證明。
        self.assertNotIn(middle, result)

        rel = result.split("`")[1]
        ctx = ToolContext(workspace=self.ws())
        recovered, failed = execute(ctx, "read_file", {"path": rel})
        self.assertFalse(failed)
        self.assertIn(middle, recovered)

    def test_result_within_limit_persists_nothing(self):
        """沒截斷就完全不碰：不寫檔、不加字。"""
        (result, failed), ctx = self.run_tool("短輸出", limit=10_000)

        self.assertFalse(failed)
        self.assertEqual(result, "短輸出")
        self.assertNotIn("完整輸出已保存在", result)
        self.assertIsNone(ctx.tool_output)
        self.assertFalse((self.root / ".ai-shared" / "tool-output").exists())


# ================================================== 2. 失敗與降級

class PersistenceFailureTest(_TmpWorkspace):
    def test_write_failure_still_returns_preview_and_reports(self):
        """spec：寫不進去 → 仍回預覽與省略標記，並說明沒有完整版可取回。"""
        with mock.patch.object(tool_output_mod.ToolOutputStore, "persist",
                               return_value=None):
            (result, failed), _ = self.run_tool("C" * 700)

        self.assertFalse(failed)
        self.assertIn("中間省略", result)
        self.assertIn("沒有可取回的完整輸出", result)
        self.assertNotIn("完整輸出已保存在", result)

    def test_failure_never_offers_a_path_that_does_not_exist(self):
        """給讀不到的路徑比不給更糟——模型會把讀取失敗當成內容不存在。"""
        def _boom(self, *_a, **_k):
            self.degraded = "磁碟寫入失敗（測試注入）"
            return None

        with mock.patch.object(tool_output_mod.ToolOutputStore, "persist", _boom):
            (result, _), _ = self.run_tool("D" * 700)

        self.assertIn("磁碟寫入失敗（測試注入）", result)
        self.assertNotIn("`", result.split("中間省略")[-1].split("）")[0])

    def test_oversized_single_result_is_refused_with_a_reason(self):
        """單筆超過保存上限：明講沒存，不假裝存了。"""
        store = tool_output_mod.ToolOutputStore(self.root)
        huge = "E" * (tool_output_mod.MAX_FILE_BYTES + 10)

        self.assertIsNone(store.persist("run_bash", huge))
        self.assertIn("超過單筆保存上限", store.degraded)


# ================================================== 3. 有界與清理

class BoundsTest(_TmpWorkspace):
    def test_file_count_is_pruned_oldest_first(self):
        store = tool_output_mod.ToolOutputStore(self.root)
        with mock.patch.object(tool_output_mod, "MAX_FILES", 3):
            paths = [store.persist("list_dir", f"payload-{i}") for i in range(6)]

        self.assertTrue(all(paths))
        remaining = sorted(p.name for p in store.dir.iterdir() if p.is_file())
        self.assertLessEqual(len(remaining), 3)
        # 最後寫進去的一定留得住。
        self.assertTrue((self.root / paths[-1]).is_file())

    def test_total_bytes_is_bounded(self):
        store = tool_output_mod.ToolOutputStore(self.root)
        with mock.patch.object(tool_output_mod, "MAX_STORE_BYTES", 4_000):
            for i in range(12):
                store.persist("run_bash", "F" * 1_000)

        total = sum(p.stat().st_size for p in store.dir.iterdir() if p.is_file())
        self.assertLessEqual(total, 4_000)

    def test_tool_name_cannot_escape_the_directory(self):
        """工具名可能來自 MCP discovery，是外部輸入，不能決定寫到哪裡。"""
        store = tool_output_mod.ToolOutputStore(self.root)
        rel = store.persist("../../etc/passwd", "payload")

        self.assertIsNotNone(rel)
        self.assertNotIn("..", rel)
        self.assertTrue((self.root / rel).resolve().is_relative_to(
            store.dir.resolve()))

    def test_clear_removes_everything(self):
        store = tool_output_mod.ToolOutputStore(self.root)
        store.persist("list_dir", "payload")
        self.assertTrue(any(store.dir.iterdir()))

        store.clear()
        self.assertFalse(store.dir.exists())


# ================================================== 4. 跟著對話一起消失

class ConversationPruningTest(_TmpWorkspace):
    def test_store_uses_the_conversation_directory_when_given(self):
        conv_dir = self.root / ".ai-shared" / "chat" / "tool-output" / "abc123"
        ctx = ToolContext(workspace=self.ws(), result_max_chars=100,
                          tool_output_dir=conv_dir)
        (result, _), ctx = self.run_tool("G" * 700, ctx=ctx)

        rel = result.split("`")[1]
        self.assertTrue((self.root / rel).is_file())
        self.assertTrue((self.root / rel).resolve().is_relative_to(
            conv_dir.resolve()))

    def test_deleting_the_conversation_removes_its_tool_output(self):
        from ccb.chat.conversation import Conversation

        chat_dir = self.root / ".ai-shared" / "chat"
        chat_dir.mkdir(parents=True, exist_ok=True)
        conv = Conversation(chat_dir, {"id": "abc123", "title": "t",
                                       "messages": []})
        conv.save()

        store_dir = chat_dir / "tool-output" / "abc123"
        store = tool_output_mod.ToolOutputStore(self.root, directory=store_dir)
        store.persist("list_dir", "payload")
        self.assertTrue(store_dir.exists())

        conv.delete()
        self.assertFalse(store_dir.exists())
        self.assertFalse((chat_dir / "abc123.json").exists())


if __name__ == "__main__":
    unittest.main()
