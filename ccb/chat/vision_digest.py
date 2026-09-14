"""把「看過的圖」記成一段有界描述，讓追問不必每次重付視覺 prefill。

現況是這樣的：追問沒帶圖時，harness 會把最近一張圖重新附上去——這是對的，不然
模型會突然瞎掉。但代價是同一張圖被重送很多次，而一張手機照片的視覺 prefill 約
11,844 個 token。三則追問就付三次，即使那三則要的只是「你剛剛說的那個結論」。

這個模組記下第一次看圖時的結構化描述（主體、圖上的文字、版面、顏色、與當時問題
相關的細節），之後的追問改附這段文字。

**這是一個有損投影，所以規則很硬：**

* **產生 digest 的那一回合自己不准用它。** 那一輪手上有真圖，用投影去回答等於
  平白把品質換掉（spec：Digest never replaces its own source turn）。
* **每一次替換都要講。** 使用者一定要知道這次的答案是看著描述講的，否則答案
  變模糊時他無從判斷原因。
* **有疑慮就附真圖。** 重看一次只是慢，看著不完整的描述回答則是錯的。判斷
  偏向保守：問到細節、位置、顏色、圖上文字，或明講要再看，一律附真圖。
* **永遠留得住回頭的路。** digest 不取代圖片檔，只是在追問時代班。
"""

from __future__ import annotations

import hashlib
import time
from pathlib import Path

# 一則 digest 的上限。它要能代替一張圖回答追問，但不能長到反而比重附圖還貴。
MAX_DIGEST_CHARS = 1_200
MAX_DIGESTS = 24

# 問這些東西時不要用描述回答——描述再好也只是投影，這些維度它多半沒蓋到。
_NEEDS_REAL_IMAGE = (
    "再看一次", "重新看", "仔細看", "放大", "看清楚", "確認一下圖", "回頭看",
    "原圖", "左上", "右上", "左下", "右下", "第幾行", "第幾個", "數一數",
    "幾個", "顏色是", "色碼", "像素", "座標", "對齊", "字型", "字體",
    "look again", "zoom", "exactly", "pixel", "coordinate",
)

_DIGEST_INSTRUCTION = (
    "用繁體中文寫一段**給未來的自己看**的圖片描述，之後沒有圖也要能靠它回答追問。"
    "必須涵蓋：主體是什麼、圖上出現的文字（原文照抄，這最常被追問）、版面與相對"
    "位置、主要顏色，以及跟剛才那個問題有關的細節。"
    f"不要客套、不要開場白，直接寫；總長不超過 {MAX_DIGEST_CHARS} 字。"
)


def instruction(question: str = "") -> str:
    """產生 digest 時要給模型的指示。"""
    if question.strip():
        return _DIGEST_INSTRUCTION + f"\n剛才使用者問的是：{question.strip()[:300]}"
    return _DIGEST_INSTRUCTION


def image_key(path) -> str:
    """以內容定址：同一個檔案改過之後就是另一張圖，不能沿用舊描述。"""
    path = Path(path)
    try:
        info = path.stat()
        stamp = f"{info.st_mtime_ns}:{info.st_size}"
    except OSError:
        stamp = "0:0"
    return hashlib.sha256(
        f"{path.name}|{stamp}".encode("utf-8")).hexdigest()[:16]


def record(text: str, *, question: str = "", name: str = "") -> dict:
    """把模型寫的描述收成一筆有界紀錄。空的描述回空 dict（等於沒記）。"""
    body = " ".join(str(text or "").split())
    if not body:
        return {}
    return {"text": body[:MAX_DIGEST_CHARS],
            "question": str(question or "")[:300],
            "name": str(name or "")[:120],
            "ts": time.time()}


def merge(existing, key: str, entry: dict) -> dict:
    """把新的一筆併進去並維持有界；最舊的先走。"""
    digests = {k: v for k, v in (existing or {}).items()
               if isinstance(k, str) and isinstance(v, dict) and v.get("text")}
    if not entry:
        return digests
    digests[key] = entry
    if len(digests) > MAX_DIGESTS:
        for stale in sorted(digests.items(),
                            key=lambda kv: kv[1].get("ts", 0)
                            )[:len(digests) - MAX_DIGESTS]:
            digests.pop(stale[0], None)
    return digests


def lookup(digests, paths) -> list[dict]:
    """這些圖有沒有記過描述。缺一張就回空——半套投影比沒有更危險。"""
    store = digests if isinstance(digests, dict) else {}
    found = []
    for path in paths or ():
        entry = store.get(image_key(path))
        if not isinstance(entry, dict) or not entry.get("text"):
            return []
        found.append(entry)
    return found


def needs_real_image(text: str) -> bool:
    """這則追問該不該看真圖。有疑慮就回 True——重看只是慢，看錯是錯。"""
    body = (text or "").replace(" ", "").lower()
    return any(word.replace(" ", "").lower() in body
               for word in _NEEDS_REAL_IMAGE)


def as_message_text(records: list[dict]) -> str:
    """把描述組成要送進對話的文字，並明講這是描述而不是圖。"""
    if not records:
        return ""
    lines = ["（以下是先前那張圖的記錄描述，這一輪沒有重新附上原圖。"
             "需要看真正的圖時請說「再看一次」。）"]
    for index, entry in enumerate(records, 1):
        label = entry.get("name") or f"圖片 {index}"
        lines.append(f"【{label}】{entry.get('text', '')}")
    return "\n".join(lines)


def activity_line(records: list[dict]) -> str:
    """替換一定要講出來的那一句。"""
    names = "、".join(entry.get("name") or "圖片" for entry in records)
    return (f"這一輪用先前記錄的圖片描述作答（{names}），沒有重新送出原圖；"
            "要重看原圖請說「再看一次」")
