"""「自動」模式的意圖路由器：判斷一則訊息該交給哪個後端與模型。

兩層判斷：
    1. 便宜模型分類（預設 Claude Haiku）—— 把訊息歸到一個意圖類別
    2. 關鍵字 fallback —— 分類器不可用/逾時/回傳無法解析時的保底

類別 → 後端/模型 的對應表放在 config.json 的 "routes"，使用者可自訂。
預設：找檔案→Claude Sonnet、生圖→Codex、寫程式→Codex、其他→Claude 預設。
"""

from __future__ import annotations

import re
import subprocess

from ..config import Project
from ..launcher import find_claude

# 分類器只能回傳這些類別；也是 config "routes" 的合法 key
CATEGORIES = ("find_files", "image", "code", "general")

# 關鍵字 fallback（分類器失效時用）。順序即優先序（image → find_files → code）。
_KEYWORDS = {
    "image": ("生圖", "生成圖", "畫一", "畫張", "畫個", "海報", "圖片", "插圖",
              "logo", "poster", "image", "picture", "圖示", "貼圖", "縮圖",
              "banner", "橫幅", "示意圖", "封面"),
    "find_files": ("找檔", "找一下", "搜尋", "在哪", "哪個檔", "哪些檔", "grep",
                   "find file", "search", "locate", "列出", "檔案", "有哪些"),
    # code 的「測試」需帶動作語境，避免「列出測試檔」被誤判成寫程式
    "code": ("重構", "改一下", "修 bug", "修bug", "實作", "寫一個", "寫個",
             "函式", "寫測試", "加測試", "跑測試", "單元測試",
             "refactor", "implement", "fix", "debug"),
}

# 分類提示語：要求只回一個類別詞，方便解析
_PROMPT = """你是一個意圖分類器。把使用者訊息歸到下列其中一個類別，只回覆類別英文代號，不要有其他任何字：

- find_files：只是要尋找、搜尋、列出檔案或程式碼位置
- image：要生成或編輯圖片、海報、插圖、logo 等點陣圖
- code：要寫程式、重構、修 bug、寫測試等實作工作
- general：其他一般問答、討論、規劃

使用者訊息：
{msg}

只回覆一個代號（find_files / image / code / general）："""


def classify(project: Project, message: str) -> dict:
    """回傳 {"backend", "model", "category", "reason"}。永不拋例外。"""
    routes = project.config.get("routes") or {}
    category = _classify_by_model(project, message)
    source = "模型分類"
    if category is None:
        category = _classify_by_keyword(message)
        source = "關鍵字"
    route = routes.get(category) or routes.get("general")
    if not isinstance(route, dict):     # config 的 routes 值非物件時退回安全預設
        route = {"backend": "claude", "model": ""}
    backend = route.get("backend", "claude")
    if backend not in ("claude", "codex", "qwen"):
        backend = "claude"
    return {
        "backend": backend,
        "model": route.get("model", "") or "",
        "category": category,
        "reason": f"{source} → {category}",
    }


def _classify_by_model(project: Project, message: str) -> str | None:
    """用便宜模型分類；失敗回 None（交給關鍵字 fallback）。"""
    binary = find_claude()
    if not binary:
        return None
    model = project.config.get("router_model") or "haiku"
    prompt = _PROMPT.format(msg=message[:1500])
    try:
        proc = subprocess.run(
            [binary, "-p", "--model", model, "--", prompt],
            capture_output=True, text=True, timeout=45, cwd=project.root,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    if proc.returncode != 0:
        return None
    out = (proc.stdout or "").strip().lower()
    for cat in CATEGORIES:               # 容忍模型多回幾個字，取第一個命中的類別
        if cat in out:
            return cat
    return None


def _keyword_hit(word: str, low: str) -> bool:
    """CJK 關鍵字用子字串比對；純 ASCII 關鍵字用詞邊界，避免 fix⊂prefix 之類誤判。"""
    w = word.lower()
    if w.isascii() and w.isalpha():
        return re.search(rf"(?<![a-z]){re.escape(w)}(?![a-z])", low) is not None
    return w in low


def _classify_by_keyword(message: str) -> str:
    low = message.lower()
    for category, words in _KEYWORDS.items():
        if any(_keyword_hit(w, low) for w in words):
            return category
    return "general"
