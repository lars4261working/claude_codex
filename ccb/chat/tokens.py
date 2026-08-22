"""字元 ↔ token 的估算，並用真實用量自我校準。

為什麼不直接用 tokenizer：ccb 跑在系統 python、只用標準函式庫，而 mlx_lm
（唯一有 Qwen3 tokenizer 的地方）在另一個 venv 裡，載不進來。硬要載就得讓
ccb 依賴 mlx-lm，違反「零相依」的前提。

替代做法：每次回覆都會拿到**真實的** prompt_tokens，而我們知道自己送了多少
字元——兩者相除就是這個專案、這種語言混合下的真實比例。用它取代寫死的猜測，
幾回合之後就會相當準。

預設 1.6 是中英混合的保守值（純中文約 1.0–1.3、純英文約 3.5–4）。
"""

from __future__ import annotations

DEFAULT_CHARS_PER_TOKEN = 1.6
_MIN_RATIO, _MAX_RATIO = 0.5, 8.0
# 指數移動平均的權重：新樣本佔三成，避免單一異常回合把比例帶歪
_ALPHA = 0.3


def estimate_tokens(chars: int, ratio: float = DEFAULT_CHARS_PER_TOKEN) -> int:
    ratio = _sane(ratio)
    return int(chars / ratio) if chars > 0 else 0


def calibrate(previous: float, chars: int, tokens: int) -> float:
    """用一次真實用量修正比例。資料不合理就原樣返回，不要被髒資料帶歪。"""
    if not chars or not tokens or tokens <= 0:
        return _sane(previous)
    observed = chars / tokens
    if not (_MIN_RATIO <= observed <= _MAX_RATIO):
        return _sane(previous)
    previous = _sane(previous)
    return round(previous * (1 - _ALPHA) + observed * _ALPHA, 3)


def _sane(ratio) -> float:
    try:
        value = float(ratio)
    except (TypeError, ValueError):
        return DEFAULT_CHARS_PER_TOKEN
    if not (_MIN_RATIO <= value <= _MAX_RATIO):
        return DEFAULT_CHARS_PER_TOKEN
    return value


def format_tokens(n: int) -> str:
    if n >= 1000:
        return f"{n / 1000:.1f}k"
    return str(n)
