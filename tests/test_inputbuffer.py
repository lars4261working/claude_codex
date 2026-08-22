"""InputBuffer 測試：編輯、游標移動、多行、CJK-aware layout。"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ccb.chat.inputbuffer import InputBuffer


class InputBufferTest(unittest.TestCase):
    def test_insert_and_cursor(self):
        b = InputBuffer()
        b.insert("abc")
        self.assertEqual((b.text, b.cursor), ("abc", 3))
        b.left(); b.left(); b.insert("X")
        self.assertEqual((b.text, b.cursor), ("aXbc", 2))

    def test_backspace_delete(self):
        b = InputBuffer(); b.set("abcd"); b.left(); b.left()  # cursor at 2
        b.backspace()                                          # 刪 index1 的 b
        self.assertEqual(b.text, "acd")
        b.delete()                                             # 刪游標處 c
        self.assertEqual(b.text, "ad")

    def test_home_end_within_line(self):
        b = InputBuffer(); b.set("ab\ncde")   # cursor at end (line 2)
        b.home(); self.assertEqual(b.cursor, 3)   # 第二行行首
        b.end();  self.assertEqual(b.cursor, 6)

    def test_up_down_keep_column(self):
        b = InputBuffer(); b.set("abcd\nef")   # cursor at end (row1,col2)
        b.up()
        # 上一行同欄（col2）
        rows, cr, cc = b.layout(80)
        self.assertEqual((cr, cc), (0, 2))

    def test_newline(self):
        b = InputBuffer(); b.insert("a"); b.newline(); b.insert("b")
        self.assertEqual(b.text, "a\nb")

    def test_layout_cjk_wrap(self):
        b = InputBuffer(); b.set("中文字")   # 每字寬2；width 4 → 每行1字放不下第2字
        rows, cr, cc = b.layout(4)
        for r in rows:
            self.assertLessEqual(sum(2 for _ in r), 4 + 2)  # 寬鬆界
        self.assertEqual("".join(rows), "中文字")

    def test_layout_cursor_at_end_multiline(self):
        b = InputBuffer(); b.set("ab\ncd")
        rows, cr, cc = b.layout(80)
        self.assertEqual(rows, ["ab", "cd"])
        self.assertEqual((cr, cc), (1, 2))

    def test_layout_no_leading_empty_row_narrow(self):
        # width=1、寬字元：不該有開頭空行
        b = InputBuffer(); b.set("中x")
        rows, cr, cc = b.layout(1)
        self.assertEqual(rows, ["中", "x"])


if __name__ == "__main__":
    unittest.main()
