"""超過內嵌上限的工具輸出：落盤保存，讓「省略」從遺失變成索引。

`limits.clip()` 一直是**刻意看得見**的：模型看到「中間省略 N 字元」才知道自己
沒讀全，才會換更精確的查詢。這件事是對的，不動它。

但它同時也是**終局**的——被丟掉的中段就真的沒了。一次 audit 把大檔剪掉中間、
三輪之後才發現答案就在那裡，模型只能重跑一次原來的工具（前提是它還想得起來
要重跑）。回合內的濃縮筆記是快路徑，但筆記漏掉的那一行同樣救不回來。

這個模組只做一件事：把**完整**輸出寫進工作區裡的一個有界資料夾，並把路徑接在
既有的省略標記後面。於是：

* 預覽照舊（頭尾 + 省略字數），模型的行為不需要改變；
* 需要中段時用**既有的** `read_file` 去讀，不必新增工具、schema 或權限——
  工具集刻意維持小而穩定，為了取回一段文字去動它並不划算；
* 寫不進去就明講並退回純預覽，**絕不給一個不存在的路徑**——那比不給更糟，
  模型會拿讀取失敗當成「這段內容不存在」。

刻意的界限：

* **只存超過上限的那些。** 沒截斷就什麼都不寫，磁碟不該為正常輸出付錢。
* **有界，且舊的先走。** 檔案數與總位元組雙重上限，超過就從最舊的開始刪。
* **跟著對話一起消失。** 這裡放的是某一回合的中間材料，不是使用者的資料。
* **不跨對話取回。** 路徑是工作區相對的，讀取仍走一般路徑邊界檢查。
"""

from __future__ import annotations

import os
import re
import tempfile
import time
from pathlib import Path

STORE_RELATIVE = Path(".ai-shared") / "tool-output"

# 單筆上限。比 read_file 的 20MB 拒讀線小一階：這裡存的是「已經大到要截斷」的
# 工具輸出，真的到了幾十 MB，該做的是縮小查詢而不是整包留著。
MAX_FILE_BYTES = 4 * 1024 * 1024
# 整個資料夾的上限與檔案數上限，兩者先到先算。
MAX_STORE_BYTES = 64 * 1024 * 1024
MAX_FILES = 200

# 檔名裡的工具名只允許這些字元，其餘一律換掉——工具名將來可能來自 MCP
# discovery，那是外部輸入，不能讓它決定我們在磁碟上寫出什麼路徑。
_SAFE_NAME = re.compile(r"[^A-Za-z0-9_.-]")


def _safe_tool_name(name: str) -> str:
    cleaned = _SAFE_NAME.sub("-", str(name or "tool")).strip("-.") or "tool"
    return cleaned[:40]


class ToolOutputStore:
    """有界、容錯的完整工具輸出保存區。寫失敗是降級，不是錯誤。"""

    def __init__(self, root, *, relative: Path = STORE_RELATIVE,
                 directory=None) -> None:
        # root 只用來把存放路徑換算成工作區相對路徑（模型要拿它餵 read_file）；
        # directory 才是實際存放位置。分開是因為對話的工作區是 per-conversation
        # 的子目錄，但相對路徑一定要以工作區根目錄為基準才可讀。
        self.root = Path(root)
        self.dir = Path(directory) if directory else self.root / relative
        # 非空字串 = 這一輪有寫不進去的東西，呼叫端必須說一聲。
        self.degraded = ""
        self._seq = 0

    # ------------------------------------------------------------ 內部
    def _existing(self) -> list[Path]:
        try:
            return [p for p in self.dir.iterdir() if p.is_file()]
        except OSError:
            return []

    def _prune(self, keep_bytes: int) -> None:
        """刪到「再放得下 keep_bytes」為止，最舊的先走。

        失敗不回報：清不掉舊檔不該讓新的一筆寫不成，下一次還會再試。
        """
        files = self._existing()
        stats: list[tuple[float, int, Path]] = []
        total = 0
        for path in files:
            try:
                info = path.stat()
            except OSError:
                continue
            stats.append((info.st_mtime, info.st_size, path))
            total += info.st_size
        stats.sort(key=lambda item: item[0])
        while stats and (len(stats) + 1 > MAX_FILES
                         or total + keep_bytes > MAX_STORE_BYTES):
            _, size, path = stats.pop(0)
            try:
                path.unlink()
                total -= size
            except OSError:
                # 刪不掉就別卡在同一個檔上，繼續看下一個舊檔。
                continue

    # ------------------------------------------------------------ 對外
    def persist(self, tool: str, text: str) -> str | None:
        """存下完整輸出，回傳**工作區相對路徑**；沒存成回 None 並填 `degraded`。

        回傳相對路徑而不是絕對路徑，是為了讓模型可以原封不動地餵給 `read_file`
        ——它本來就以工作區為基準解析。
        """
        body = text if isinstance(text, str) else str(text)
        encoded = body.encode("utf-8")
        if len(encoded) > MAX_FILE_BYTES:
            self.degraded = (
                f"工具輸出 {len(encoded)} 位元組，超過單筆保存上限 "
                f"{MAX_FILE_BYTES} 位元組，這一筆沒有保存完整內容")
            return None

        self._seq += 1
        stamp = time.strftime("%Y%m%d-%H%M%S")
        filename = f"{stamp}-{self._seq:03d}-{_safe_tool_name(tool)}.txt"
        target = self.dir / filename
        temp_path: Path | None = None
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            self._prune(len(encoded))
            with tempfile.NamedTemporaryFile(
                    mode="wb", dir=self.dir, prefix=f".{filename}.",
                    suffix=".tmp", delete=False) as handle:
                temp_path = Path(handle.name)
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, target)
            temp_path = None
        except OSError as exc:
            self.degraded = f"完整工具輸出寫不進去（{exc}）"
            return None
        finally:
            if temp_path is not None:
                try:
                    temp_path.unlink()
                except OSError:
                    pass

        try:
            return str(target.resolve().relative_to(self.root.resolve()))
        except (OSError, ValueError):
            # 解析不出工作區相對路徑就等於給不出可讀的引用，寧可不給。
            self.degraded = "完整工具輸出的位置不在工作區內，這一筆不提供取回路徑"
            return None

    def clear(self) -> None:
        """對話結束或被清除時一併清掉。清不乾淨不拋，這只是中間材料。"""
        for path in self._existing():
            try:
                path.unlink()
            except OSError:
                continue
        try:
            self.dir.rmdir()
        except OSError:
            pass


def retrieval_hint(path: str) -> str:
    """接在省略標記後面的一行：完整內容在哪、用什麼讀。"""

    return (f"\n\n（完整輸出已保存在 `{path}`；需要被省略的中段時，"
            f"用 read_file 讀這個路徑，不必重跑這個工具。）")


def failure_hint(reason: str) -> str:
    """存不下來時的一行。講清楚「沒有可讀的完整版」，不給假路徑。"""

    return (f"\n\n（注意：{reason}。這一筆沒有可取回的完整輸出，"
            f"被省略的中段只能用更精確的查詢重新取得。）")
