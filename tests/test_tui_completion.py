"""TUI 的指令補全與提示列邏輯（不啟動 curses）。

_View 的補全方法只碰 self.inp 與 self.ctl，所以可以用 __new__ 借出來單測——
比起用 pty 抓 curses 畫格穩定太多（畫格會因為最小重繪而抓不到變化）。
"""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ccb.chat.controller import TuiController
from ccb.chat.inputbuffer import InputBuffer
from ccb.chat.tui import _View, _common_prefix
from ccb.config import Project


def _make_view():
    root = Path(tempfile.mkdtemp(prefix="ccb-comp-"))
    (root / ".ai-shared").mkdir()
    view = _View.__new__(_View)          # 不跑 __init__，避開 curses
    view.ctl = TuiController(Project(root))
    view.inp = InputBuffer()
    return view


class CommonPrefixTest(unittest.TestCase):
    def test_common_prefix(self):
        self.assertEqual(_common_prefix(["/codex", "/compact", "/context"]), "/co")
        self.assertEqual(_common_prefix(["/qwen"]), "/qwen")
        self.assertEqual(_common_prefix(["/auto", "/copy"]), "/")
        self.assertEqual(_common_prefix([]), "")


class CompletionTest(unittest.TestCase):
    def setUp(self):
        self.view = _make_view()

    def _complete(self, text: str) -> str:
        self.view.inp.clear()
        for ch in text:
            self.view.inp.insert(ch)
        self.view._complete_command()
        return self.view.inp.text

    def test_unique_prefix_completes_fully(self):
        self.assertEqual(self._complete("/comp"), "/compact")
        self.assertEqual(self._complete("/qw"), "/qwen")
        self.assertEqual(self._complete("/mou"), "/mouse")

    def test_ambiguous_prefix_stops_at_common_prefix(self):
        """跟 shell 的 Tab 一樣：只補到共同前綴，候選由提示列顯示。"""
        self.assertEqual(self._complete("/co"), "/co")

    def test_non_command_input_is_left_alone(self):
        self.assertEqual(self._complete("hello"), "hello")
        self.assertEqual(self._complete("/xyz"), "/xyz")

    def test_command_with_argument_is_not_completed(self):
        """已經在打參數了就不該再動指令本身。"""
        self.assertEqual(self._complete("/copy 3"), "/copy 3")

    def test_command_prefix_detection(self):
        for text, expected in (("/comp", "/comp"), ("/", "/"),
                               ("/copy 3", None), ("hello", None)):
            self.view.inp.clear()
            for ch in text:
                self.view.inp.insert(ch)
            self.assertEqual(self.view._command_prefix(), expected, text)

    def test_alias_is_shown_as_typed(self):
        """打 /c 會命中 /new（別名 /clear）——提示列要顯示 /clear 才對得起來。"""
        suggestions = self.view.ctl.command_suggestions("/cl")
        names = [s.display for s in suggestions]
        self.assertIn("/clear", names)
        self.assertNotIn("/new", names)     # 不該顯示成使用者沒打的那個名字
        clear = next(s for s in suggestions if s.name == "/clear")
        self.assertIn("/new", clear.summary)   # 但要說明它等於哪個正式指令
        claude = next(s for s in suggestions if s.name == "/claude")
        self.assertNotIn("＝", claude.summary)  # 正式名稱不必加註等於誰


if __name__ == "__main__":
    unittest.main()
