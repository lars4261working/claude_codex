"""多行文字輸入緩衝（含游標），純邏輯、可獨立測試。

curses 檢視層只呼叫 layout(width) 拿到「要畫的行 + 游標座標」，
不必自己處理 CJK 寬字元與換行。
"""

from __future__ import annotations

from .tuiview import char_width


class InputBuffer:
    """一段可編輯文字 + 游標位置（字元索引）。支援換行（多行）。"""

    def __init__(self):
        self.text = ""
        self.cursor = 0     # 0..len(text)

    # ------------------------------------------------------------ 編輯

    def insert(self, s: str) -> None:
        self.text = self.text[:self.cursor] + s + self.text[self.cursor:]
        self.cursor += len(s)

    def newline(self) -> None:
        self.insert("\n")

    def backspace(self) -> None:
        if self.cursor > 0:
            self.text = self.text[:self.cursor - 1] + self.text[self.cursor:]
            self.cursor -= 1

    def delete(self) -> None:
        if self.cursor < len(self.text):
            self.text = self.text[:self.cursor] + self.text[self.cursor + 1:]

    def clear(self) -> None:
        self.text = ""
        self.cursor = 0

    def set(self, text: str) -> None:
        self.text = text
        self.cursor = len(text)

    # ------------------------------------------------------------ 游標移動

    def left(self) -> None:
        if self.cursor > 0:
            self.cursor -= 1

    def right(self) -> None:
        if self.cursor < len(self.text):
            self.cursor += 1

    def home(self) -> None:
        """移到目前邏輯行的行首。"""
        nl = self.text.rfind("\n", 0, self.cursor)
        self.cursor = nl + 1 if nl >= 0 else 0

    def end(self) -> None:
        """移到目前邏輯行的行尾。"""
        nl = self.text.find("\n", self.cursor)
        self.cursor = nl if nl >= 0 else len(self.text)

    def up(self) -> None:
        self._vertical(-1)

    def down(self) -> None:
        self._vertical(1)

    def _vertical(self, direction: int) -> None:
        """在邏輯行之間上下移動，盡量保持同一欄（以字元計）。"""
        lines = self.text.split("\n")
        row, col = self._row_col(lines)
        target = row + direction
        if target < 0 or target >= len(lines):
            return
        new_col = min(col, len(lines[target]))
        self.cursor = sum(len(l) + 1 for l in lines[:target]) + new_col

    def _row_col(self, lines: list[str]) -> tuple[int, int]:
        pos = 0
        for r, line in enumerate(lines):
            if self.cursor <= pos + len(line):
                return r, self.cursor - pos
            pos += len(line) + 1   # +1 為換行字元
        return len(lines) - 1, len(lines[-1])

    # ------------------------------------------------------------ 渲染

    def layout(self, width: int) -> tuple[list[str], int, int]:
        """回傳 (顯示行清單, 游標所在行索引, 游標所在顯示欄)。

        依顯示寬度（CJK=2）對每個邏輯行硬折行；游標座標換算成折行後的位置。
        """
        if width < 1:
            width = 1
        rows: list[str] = []
        cur_row = 0
        cur_col = 0
        idx = 0                      # 目前掃到的字元索引
        logical = self.text.split("\n")
        for li, line in enumerate(logical):
            seg = ""
            seg_w = 0
            start_idx = idx
            for ch in line:
                cw = char_width(ch)
                # seg 非空才折行；避免首字元比 width 寬時多出空行
                if seg and seg_w + cw > width:
                    rows.append(seg)
                    seg, seg_w = "", 0
                # 游標若落在此字元前，記錄座標
                if idx == self.cursor:
                    cur_row = len(rows)
                    cur_col = seg_w
                seg += ch
                seg_w += cw
                idx += 1
            # 行尾（含游標在行尾的情況）
            if self.cursor == idx:
                cur_row = len(rows)
                cur_col = seg_w
            rows.append(seg)
            idx += 1  # 跳過換行字元
            _ = start_idx
        if not rows:
            rows = [""]
        return rows, cur_row, cur_col
