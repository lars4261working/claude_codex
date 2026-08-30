"""把已經落在本機的 Claude Artifact 變成對話上下文。

ccb 讀不到線上的 artifact，這不是缺功能，是三個後端都沒有那個能力：
`ccb tui` 的 Claude 後端跑的是 `claude -p`，print 模式裡沒有 Artifact 工具
（`--tools "Artifact"` 也拿不到——那個旗標只從內建工具集裡選，Artifact 不在裡面）；
Codex 與本機 Qwen 連 claude.ai 的帳號通道都沒有。私有 artifact 也擋掉未登入的抓取。

但互動式 Claude Code 讀過一次 artifact 之後，完整 HTML 就落在這台機器上。
所以這裡要的不是網路能力，是把那個檔案帶進對話的能力——不碰憑證、不連網路。

檔名格式（`artifact-<id 前 8 碼>-<版本>-<hash>.html`）是另一個程式的內部細節，
寫這個模組時本機只有一個樣本。所以 discover() 一律當它可能失效：任何一步出錯
都退回「請給我路徑」，不是拋例外。
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path

# 落地檔案的預設搜尋根目錄（互動式 Claude Code 的專案目錄）
DEFAULT_ROOTS = (Path.home() / ".claude" / "projects",)

# artifact-<id8>-<ver>-<hash>.html
_FILENAME_RE = re.compile(r"^artifact-([0-9a-f]{8})-", re.IGNORECASE)

# URL 裡的完整 uuid；檔名只留前 8 碼，所以比對時取前 8 碼
_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
                      re.IGNORECASE)
_ID8_RE = re.compile(r"^[0-9a-f]{8}$", re.IGNORECASE)

# 這些元素的內容不是給人讀的。artifact 的 <head> 由平台注入，第一行就是一大坨
# 內嵌 runtime script——不按元素剝掉的話，匯入預算會全花在壓縮過的 JavaScript 上。
_DROP = {"script", "style", "noscript", "template", "svg", "canvas", "iframe"}

_BLOCK = {"p", "div", "section", "article", "header", "footer", "main", "aside",
          "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li", "table", "tr",
          "blockquote", "figure", "figcaption", "pre", "hr", "br", "title"}

_HEADING = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}

MAX_FILE_BYTES = 8 * 1024 * 1024


@dataclass(frozen=True)
class LandedArtifact:
    """一份已經落在本機的 artifact。url 只有在使用者給了才知道。"""

    artifact_id: str          # 檔名裡的前 8 碼
    title: str
    path: Path
    mtime: float
    url: str | None = None

    def age_text(self, now: float | None = None) -> str:
        secs = max(0.0, (now if now is not None else time.time()) - self.mtime)
        if secs < 3600:
            return f"{int(secs // 60)} 分鐘前"
        if secs < 86400:
            return f"{int(secs // 3600)} 小時前"
        return f"{int(secs // 86400)} 天前"

    def with_url(self, url: str | None) -> "LandedArtifact":
        return self if url is None else LandedArtifact(
            self.artifact_id, self.title, self.path, self.mtime, url)


# --------------------------------------------------------------- HTML → 文字

class _Reducer(HTMLParser):
    """只留人讀得到的文字，並保住區塊順序。

    convert_charrefs 用預設的 True，所以 &amp; 這類實體會直接變成字元。
    """

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self._drop_depth = 0
        self._title_parts: list[str] = []
        self._in_title = False
        self._list_item = False

    # -- 內部小工具
    def _newline(self) -> None:
        if self.parts and self.parts[-1] != "\n":
            self.parts.append("\n")

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in _DROP:
            self._drop_depth += 1
            return
        if self._drop_depth:
            return
        if tag == "title":
            self._in_title = True
            return
        if tag in _BLOCK:
            self._newline()
        if tag in _HEADING:
            self.parts.append("#" * _HEADING[tag] + " ")
        elif tag == "li":
            self.parts.append("- ")
            self._list_item = True

    def handle_startendtag(self, tag, attrs):
        if tag.lower() in ("br", "hr") and not self._drop_depth:
            self._newline()

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in _DROP:
            # 沒配對的結束標籤不該把深度扣成負的，否則後面的內容會被當成該丟的
            self._drop_depth = max(0, self._drop_depth - 1)
            return
        if self._drop_depth:
            return
        if tag == "title":
            self._in_title = False
            self._newline()
            return
        if tag == "li":
            self._list_item = False
        if tag in ("td", "th"):
            self.parts.append("  ")
            return
        if tag in _BLOCK:
            self._newline()

    def handle_data(self, data):
        if self._drop_depth:
            return
        if self._in_title:
            self._title_parts.append(data)
        text = data.replace("\r", " ").replace("\n", " ")
        text = re.sub(r"[ \t ]+", " ", text)
        if not text.strip():
            # 純空白只在行內有意義，行首不留
            if self.parts and self.parts[-1] not in ("\n", " ", ""):
                self.parts.append(" ")
            return
        self.parts.append(text)

    @property
    def title(self) -> str:
        return " ".join("".join(self._title_parts).split()).strip()


def _tidy(text: str) -> str:
    """三個以上的連續換行壓成兩個——跟 tuiview._tidy 同一個理由（R-U17）。"""
    lines = [ln.rstrip() for ln in text.split("\n")]
    out = re.sub(r"\n{3,}", "\n\n", "\n".join(lines))
    return out.strip()


def reduce_html(html: str) -> str:
    """把 artifact HTML 變成可讀文字；script／style 一律按元素丟掉。"""
    reducer = _Reducer()
    try:
        reducer.feed(html)
        reducer.close()
    except Exception:                              # noqa: BLE001
        # html.parser 對壞掉的標記其實很寬容，真的炸了就退回「什麼都不給」，
        # 而不是把原始 HTML（含整包 runtime）丟進上下文。
        return ""
    return _tidy("".join(reducer.parts))


def extract_title(html: str) -> str:
    """找 <title>。artifact 的 head 由平台注入，作者的 title 落在 <body> 之後，
    所以要掃整份文件，不能只看 head。"""
    reducer = _Reducer()
    try:
        reducer.feed(html)
        reducer.close()
    except Exception:                              # noqa: BLE001
        return ""
    return reducer.title


# --------------------------------------------------------------- 發現

def _title_for(path: Path, artifact_id: str) -> tuple[str, str]:
    """回傳 (title, 讀檔失敗的原因)；失敗時 title 退回 artifact id。"""
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return artifact_id, f"{path.name}：超過 {MAX_FILE_BYTES // 1024 // 1024} MB，略過內容預覽"
        html = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return artifact_id, f"{path.name}：{exc.strerror or exc}"
    return (extract_title(html) or artifact_id), ""


def discover(roots=None) -> tuple[list[LandedArtifact], list[str]]:
    """掃出本機已落地的 artifact，新的在前。

    回傳 (清單, 略過的原因)。任何一步出錯都只影響那一筆——這個目錄佈局是
    另一個程式的內部細節，不該讓一個壞檔案毀掉整張清單。
    """
    found: list[LandedArtifact] = []
    skipped: list[str] = []
    for root in (roots if roots is not None else DEFAULT_ROOTS):
        root = Path(root).expanduser()
        try:
            if not root.is_dir():
                continue
            candidates = sorted(root.glob("*/*/tool-results/artifact-*.html"))
        except OSError as exc:
            skipped.append(f"{root}：{exc.strerror or exc}")
            continue
        for path in candidates:
            m = _FILENAME_RE.match(path.name)
            if not m:
                skipped.append(f"{path.name}：檔名不是預期的 artifact-<id>- 格式")
                continue
            try:
                mtime = path.stat().st_mtime
            except OSError as exc:
                skipped.append(f"{path.name}：{exc.strerror or exc}")
                continue
            artifact_id = m.group(1).lower()
            title, why = _title_for(path, artifact_id)
            if why:
                skipped.append(why)
            found.append(LandedArtifact(artifact_id, title, path, mtime))
    found.sort(key=lambda a: a.mtime, reverse=True)
    return found, skipped


# --------------------------------------------------------------- 解析參數

def _id8_from(arg: str) -> str | None:
    m = _UUID_RE.search(arg)
    if m:
        return m.group(0)[:8].lower()
    if _ID8_RE.match(arg.strip()):
        return arg.strip().lower()
    return None


def resolve(arg: str, landed: list[LandedArtifact]) -> tuple[LandedArtifact | None, str]:
    """把使用者給的參數解析成一份 artifact。

    接受：artifact URL、id 前 8 碼、上一次清單的序號（1 起算）、檔案路徑。
    回傳 (artifact, 失敗原因)；失敗原因要精確到可以直接印給使用者看。
    """
    arg = (arg or "").strip()
    if not arg:
        return None, "沒有給參數"

    # 路徑優先：使用者明講的路徑不該被任何猜測蓋過
    candidate = Path(arg).expanduser()
    if candidate.is_file():
        m = _FILENAME_RE.match(candidate.name)
        artifact_id = m.group(1).lower() if m else candidate.stem
        try:
            mtime = candidate.stat().st_mtime
        except OSError as exc:
            return None, f"讀不到 {candidate}：{exc.strerror or exc}"
        title, _ = _title_for(candidate, artifact_id)
        return LandedArtifact(artifact_id, title, candidate, mtime), ""
    if candidate.is_dir():
        return None, f"{candidate} 是資料夾，不是 artifact 檔案"
    if arg.startswith("/") or arg.startswith("~") or arg.startswith("./"):
        return None, f"找不到檔案：{candidate}"

    if arg.isdigit():
        idx = int(arg)
        if 1 <= idx <= len(landed):
            return landed[idx - 1], ""
        return None, (f"序號 {idx} 超出範圍（目前有 {len(landed)} 筆）"
                      if landed else "序號沒有意義：本機還沒有任何已落地的 artifact")

    id8 = _id8_from(arg)
    if id8 is None:
        return None, f"看不懂「{arg}」：不是 URL、id、序號，也不是存在的路徑"
    url = arg if "://" in arg else None
    for item in landed:
        if item.artifact_id == id8:
            return item.with_url(url), ""
    return None, f"這份 artifact（{id8}）還沒有在本機落地"
