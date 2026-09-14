"""一套預算詞彙，給回合、歷史與壓縮三個地方共用。

在這個模組出現之前，三個預算用三種單位講同一件事：回合預算與歷史預算數**字元**
（配一個固定的 1.6 字元╱token 假設），自動壓縮則用模型自己的 tokenizer 數
**token**。三個數字沒辦法互相比較，使用者看到一個百分比也說不出它是哪一個上限、
怎麼算出來的。更糟的是「歷史不需要摘要，262K 反正夠用」這個結論，它的可信度
完全建立在那個字元估算上。

固定比例對這個工作負載特別不準：繁體中文散文、英文識別字與稠密程式碼三者差很遠。
`tokens.py` 早就知道這件事——`calibrate()` 會用觀測到的伺服器 usage 去修正比例，
但只有估算路徑在用它。

這個模組只做一件事：**把「量多少」和「怎麼量的」一起回傳**，讓呼叫端一律看
`used` / `limit` / `over`，永遠不必分支在「這個數字是精確的還是估的」上面。

刻意的界限：

* **精確優先，估算永遠標出來。** 沒有 tokenizer 環境不可以讓回合停住；退回
  估算是合法的，假裝它是精確的不是。
* **字元設定不會失效。** 既有的字元鍵繼續有效，重新詮釋為 fallback 上限；
  新的 token 鍵有設才蓋過它。不做設定遷移。
* **這個模組不決定何時壓縮，只把判斷變誠實。** 觸發點與積極程度都不動。
* **分層**：放在 agent 層，因為迴圈要用它；真正的 tokenizer 在 chat 層，
  由呼叫端把計數函式**注入**進來（跟 ask／checkpoint 同一個模式）。
"""

from __future__ import annotations

from dataclasses import dataclass

TOKENS = "tokens"
CHARS = "字元"


@dataclass(frozen=True)
class Measurement:
    """一次預算計量：用了多少、上限多少、什麼單位、準不準。

    `diverged` 記的是「換成 token 之後，判斷跟字元估算不一樣了」。這件事值得對
    使用者講一次——壓縮比以前早或晚，不講就變成無法診斷的怪行為。
    """

    name: str
    used: int
    limit: int
    unit: str = CHARS
    exact: bool = False
    error: str = ""
    diverged: bool = False

    @property
    def over(self) -> bool:
        return self.limit > 0 and self.used > self.limit

    @property
    def fraction(self) -> float:
        if self.limit <= 0:
            return 0.0
        return self.used / self.limit

    @property
    def percent(self) -> int:
        return int(self.fraction * 100)

    def describe(self) -> str:
        """一行人看的說明。估算一定帶「估算」兩個字。"""
        label = "精確" if self.exact else "估算"
        return (f"{self.name}：{self.used:,}／{self.limit:,} {self.unit}"
                f"（{self.percent}%，{label}）")


def measure(name: str, messages, *, char_limit: int,
            token_limit: int = 0, counter=None,
            char_sizer=None) -> Measurement:
    """一個入口量一個預算。呼叫端只看結果，不看它是怎麼來的。

    `counter(messages)` 由上層注入，回傳帶 `.tokens` / `.exact` 的物件（實務上
    是 `chat.tokens.TokenCount`）。它不可用、拋例外或回報不精確時，一律退回字元
    上限——**回合不能因為數不出 token 就停住**。

    `token_limit` 沒設（<= 0）就算 counter 可用也走字元路徑：使用者沒有要求以
    token 計價時，不該因為環境剛好有 tokenizer 就悄悄換掉他設定的界線。
    """
    sizer = char_sizer or _default_char_sizer
    chars = sizer(messages)
    char_limit = max(0, int(char_limit or 0))
    token_limit = max(0, int(token_limit or 0))

    if token_limit <= 0 or counter is None:
        return Measurement(name, chars, char_limit, CHARS, exact=False)

    try:
        count = counter(messages)
    except Exception as exc:                      # noqa: BLE001 —— 數不出來不能拖垮回合
        return Measurement(name, chars, char_limit, CHARS, exact=False,
                           error=f"{type(exc).__name__}：{exc}")
    tokens = getattr(count, "tokens", None)
    if not isinstance(tokens, int) or tokens < 0:
        return Measurement(name, chars, char_limit, CHARS, exact=False,
                           error="計數器沒有回傳可用的 token 數")
    exact = bool(getattr(count, "exact", False))
    error = str(getattr(count, "error", "") or "")
    # 換單位之後判斷有沒有翻面：這是使用者唯一感覺得到的差別。
    diverged = (tokens > token_limit) != (chars > char_limit)
    return Measurement(name, tokens, token_limit, TOKENS, exact=exact,
                       error=error, diverged=diverged)


def nearest(measurements) -> Measurement | None:
    """最接近上限的那一個。`/context` 用它回答「現在是哪個界線先到」。"""
    usable = [m for m in measurements if isinstance(m, Measurement) and m.limit > 0]
    if not usable:
        return None
    return max(usable, key=lambda m: m.fraction)


def divergence_notice(measurement: Measurement) -> str:
    """單位換成 token 之後判斷翻面時，對使用者講的那一句。"""
    if not measurement.diverged:
        return ""
    direction = "提早" if measurement.over else "延後"
    return (f"（{measurement.name}改以 token 計算後{direction}觸發："
            f"{measurement.used:,} {measurement.unit}／上限 {measurement.limit:,}；"
            f"先前的字元估算會做出相反的判斷。）")


def _default_char_sizer(messages) -> int:
    """預設把 messages 當成 role/content 陣列數字元；字串就直接數。"""
    if isinstance(messages, str):
        return len(messages)
    total = 0
    for item in messages or ():
        if isinstance(item, dict):
            content = item.get("content")
            if isinstance(content, str):
                total += len(content)
            elif isinstance(content, list):
                total += sum(len(str(part.get("text") or ""))
                             for part in content if isinstance(part, dict))
        elif isinstance(item, str):
            total += len(item)
    return total
