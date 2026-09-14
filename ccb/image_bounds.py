"""送進視覺塔之前先把圖片的長邊壓到上限。

為什麼要有這一層：ccb 目前把使用者指到的檔案**原樣**送出去，相機或截圖是多少
就是多少。27B 模型的視覺 prefill 是「立刻回答」與「使用者以為當掉了」的差別，
而這個成本是算得出來的，不是猜的。

用模型自己的 `smart_resize`（`patch_size=16`、`merge_size=2`，一個視覺 token
蓋 32×32）算出來的視覺 token 數：

| 來源 | 原尺寸 | 視覺 tokens | 壓到 1536 | 省下 |
|---|---|---:|---:|---:|
| 手機照片 | 4032×3024 | 11,844 | 1,728 | 85.4% |
| Retina 全螢幕 | 2880×1800 | 5,040 | 1,440 | 71.4% |
| 一般截圖 | 1920×1080 | 2,040 | 1,296 | 36.5% |
| 小截圖 | 1280×800 | 1,000 | 1,000 | 0%（原樣送） |

一張手機照片今天要付約 11.8k tokens 的視覺 prefill，而且**每次追問重新附圖就再
付一次**。1536 這個預設值在一般截圖密度下還讀得到 UI 文字與文件標題，小圖完全
不碰。

刻意的界限：

* **絕不修改使用者的原檔。** 縮的是一份副本，原檔連開啟模式都是唯讀。
* **只做等比縮放。** 不裁切、不分塊、不挑重點區域——那些都是內容相關的猜測，
  而且模型自己的 patch/tiling 邏輯才該決定一張圖怎麼變成 token。
* **縮不動就原樣送，並且講出來。** 預處理失敗是降級，不是讓整個回合失敗；
  但「送出去的是全尺寸」這件事一定要出現在活動列，否則使用者只會覺得很慢。
* **上限以下完全不付代價。** 小截圖是最常見的情況，它不該為這個功能多花時間。
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

# 長邊上限。1536 的理由見模組開頭的表：它砍掉手機照片 85% 的視覺 prefill，
# 又還留得住一般截圖上的文字。
DEFAULT_MAX_EDGE = 1536
MIN_MAX_EDGE = 256
MAX_MAX_EDGE = 8192

_SIPS_TIMEOUT = 30
_PILLOW_TIMEOUT = 60


@dataclass(frozen=True)
class BoundedImage:
    """一張準備好要送出去的圖：送哪個檔、原檔是哪個、發生了什麼事。"""

    send: Path
    source: Path
    width: int = 0
    height: int = 0
    resized: bool = False
    degraded: str = ""

    @property
    def describe(self) -> str:
        """活動列要說的那一句。永遠說得出「實際送出去的是什麼」。"""
        size = f"{self.width}×{self.height}" if self.width and self.height else "未知尺寸"
        if self.resized:
            return f"{self.source.name}：已縮到 {size} 後送出（原檔未更動）"
        if self.degraded:
            return f"{self.source.name}：以原尺寸 {size} 送出（{self.degraded}）"
        return f"{self.source.name}：{size}，在上限內，原樣送出"


def clamp_edge(value, default: int = DEFAULT_MAX_EDGE) -> int:
    """設定值轉成合法的長邊上限。"""
    try:
        edge = int(value)
    except (TypeError, ValueError):
        return default
    return max(MIN_MAX_EDGE, min(MAX_MAX_EDGE, edge))


# ------------------------------------------------------------------ 讀尺寸

def _size_via_sips(path: Path) -> tuple[int, int] | None:
    if not shutil.which("sips"):
        return None
    try:
        done = subprocess.run(
            ["sips", "-g", "pixelWidth", "-g", "pixelHeight", str(path)],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, timeout=_SIPS_TIMEOUT, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    width = height = 0
    for line in done.stdout.splitlines():
        cleaned = line.strip()
        if cleaned.startswith("pixelWidth:"):
            width = _int_after(cleaned)
        elif cleaned.startswith("pixelHeight:"):
            height = _int_after(cleaned)
    return (width, height) if width > 0 and height > 0 else None


def _int_after(line: str) -> int:
    try:
        return int(line.split(":", 1)[1].strip())
    except (IndexError, ValueError):
        return 0


def _png_size(path: Path) -> tuple[int, int] | None:
    """純 stdlib 讀 PNG 標頭。沒有 sips 的平台至少還認得最常見的格式。"""
    try:
        with open(path, "rb") as handle:
            header = handle.read(24)
    except OSError:
        return None
    if len(header) < 24 or header[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    width = int.from_bytes(header[16:20], "big")
    height = int.from_bytes(header[20:24], "big")
    return (width, height) if width and height else None


def image_size(path: Path) -> tuple[int, int] | None:
    """量出圖片尺寸；量不出來就回 None（呼叫端據此原樣送並說一聲）。"""
    return _size_via_sips(path) or _png_size(path)


# ------------------------------------------------------------------ 縮放

def _cache_name(source: Path, edge: int) -> str:
    """以來源路徑、mtime、大小與目標邊長定址，同一個問題問第二次就直接命中。"""
    try:
        info = source.stat()
        stamp = f"{info.st_mtime_ns}:{info.st_size}"
    except OSError:
        stamp = "0:0"
    digest = hashlib.sha256(
        f"{source.resolve()}|{stamp}|{edge}".encode("utf-8")).hexdigest()[:12]
    suffix = source.suffix.lower() or ".png"
    return f"{source.stem[:40]}-{digest}-{edge}{suffix}"


def _resize_via_sips(source: Path, target: Path, edge: int) -> bool:
    if not shutil.which("sips"):
        return False
    temporary = target.with_name(target.name + ".tmp")
    try:
        done = subprocess.run(
            ["sips", "-Z", str(edge), str(source), "--out", str(temporary)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=_SIPS_TIMEOUT, check=False)
    except (OSError, subprocess.SubprocessError):
        _unlink(temporary)
        return False
    if done.returncode != 0 or not temporary.is_file():
        _unlink(temporary)
        return False
    try:
        os.replace(temporary, target)
    except OSError:
        _unlink(temporary)
        return False
    return True


_PILLOW_SNIPPET = """
import sys
from PIL import Image, ImageOps
src, dst, edge = sys.argv[1], sys.argv[2], int(sys.argv[3])
image = ImageOps.exif_transpose(Image.open(src))
image.thumbnail((edge, edge), Image.LANCZOS)
image.save(dst)
"""


def _resize_via_pillow(source: Path, target: Path, edge: int,
                       python: Path | None) -> bool:
    """Pillow 跑在圖片環境的 venv 裡；ccb 本身維持 stdlib-only。"""
    if python is None or not Path(python).is_file():
        return False
    temporary = target.with_name(target.name + ".tmp" + target.suffix)
    try:
        done = subprocess.run(
            [str(python), "-c", _PILLOW_SNIPPET,
             str(source), str(temporary), str(edge)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=_PILLOW_TIMEOUT, check=False)
    except (OSError, subprocess.SubprocessError):
        _unlink(temporary)
        return False
    if done.returncode != 0 or not temporary.is_file():
        _unlink(temporary)
        return False
    try:
        os.replace(temporary, target)
    except OSError:
        _unlink(temporary)
        return False
    return True


def _unlink(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


# ------------------------------------------------------------------ 對外

def bound_image(source, *, max_edge: int = DEFAULT_MAX_EDGE,
                cache_dir=None, pillow_python=None,
                force_original: bool = False) -> BoundedImage:
    """把一張圖壓到長邊上限以內，回傳「實際要送哪個檔」。

    上限以內、或使用者明確要原圖時，**原檔原樣回傳**，不做任何事。
    每一條失敗路徑都退回原檔並填 `degraded`，絕不讓回合因為縮圖失敗而失敗。
    """
    source = Path(source)
    edge = clamp_edge(max_edge)
    size = image_size(source)

    if force_original:
        width, height = size or (0, 0)
        return BoundedImage(source, source, width, height, False,
                            "使用者要求原尺寸")
    if size is None:
        return BoundedImage(source, source, 0, 0, False, "量不出尺寸")

    width, height = size
    if max(width, height) <= edge:
        return BoundedImage(source, source, width, height, False)

    if cache_dir is None:
        return BoundedImage(source, source, width, height, False,
                            "沒有可用的快取目錄")
    target = Path(cache_dir) / _cache_name(source, edge)
    if target.is_file():
        cached = image_size(target) or (0, 0)
        return BoundedImage(target, source, cached[0], cached[1], True)

    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return BoundedImage(source, source, width, height, False,
                            f"快取目錄建不起來：{exc}")

    if _resize_via_sips(source, target, edge) or \
            _resize_via_pillow(source, target, edge, pillow_python):
        done = image_size(target) or (0, 0)
        return BoundedImage(target, source, done[0], done[1], True)

    return BoundedImage(source, source, width, height, False,
                        "縮圖工具都不可用")


def wants_original(text: str) -> bool:
    """使用者這則訊息有沒有明確要求看原圖。

    只認**明講**的說法。猜錯的代價不對稱：誤判成要原圖只是慢一點，
    誤判成不要則是把使用者要看的細節縮掉了。
    """
    body = (text or "").replace(" ", "").lower()
    return any(word in body for word in (
        # body 已經把空白拿掉了，所以這裡的英文關鍵字也一律不帶空白。
        # "fullres" 同時涵蓋 "full resolution"。
        "原圖", "原始解析度", "原尺寸", "原始尺寸", "不要縮", "別縮",
        "fullres", "originalresolution", "don'tresize", "donotresize",
    ))
