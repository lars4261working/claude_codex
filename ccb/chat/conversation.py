"""統一對話狀態。

一個 Conversation 是「唯一事實來源」：所有訊息（不分後端）依序存放。
每個後端各自維護：

    session_id  該後端原生 session 的 id（claude session / codex thread）
    seen        已看過本對話前幾則訊息（水位線）

送訊息給某後端時，用 build_prompt() 把它沒看過的訊息組成交接前言。
對話以 JSON 存在 .ai-shared/chat/ 下，重開伺服器不會遺失。
"""

from __future__ import annotations

import json
import shutil
import time
import uuid
from pathlib import Path

from ..agent import budget
from ..markers import CHAT_END_MARKER, CHAT_PREAMBLE_PREFIX, delimit_untrusted

BACKENDS = ("claude", "codex", "qwen")

# 交接前言中單則訊息的長度上限；總量上限（避免 prompt 爆炸）
_HANDOFF_MSG_CHARS = 6000
_HANDOFF_TOTAL_CHARS = 60000

_ROLE_LABEL = {"claude": "Claude", "codex": "Codex", "qwen": "Qwen"}

# 空白的中止回合只能帶回唯讀活動與階段結果；shell／寫檔指令不進歷史，避免把
# 模型控制的參數重新當成提示詞。這是給舊對話的保底，新回合會直接保存中止摘要。
_SAFE_INTERRUPTED_ACTIVITY_PREFIXES = (
    "list_dir ", "read_file ", "glob_files ", "search_text ",
    "探索：list_dir ", "探索：read_file ", "探索：glob_files ",
    "探索：search_text ", "探索取得：", "探索更新：", "探索結果：",
    "探索中止前已知：", "探索受阻：", "已達第 ", "已達時間上限",
    "上下文超過 ", "本回合共呼叫工具 ",
)
_INTERRUPTED_ACTIVITY_MAX_ITEMS = 10
_INTERRUPTED_ACTIVITY_MAX_CHARS = 320


class Conversation:
    """一場統一對話。所有變更後呼叫 save() 持久化。"""

    def __init__(self, chat_dir: Path, data: dict):
        self.chat_dir = chat_dir
        self.id: str = data["id"]
        self.title: str = data.get("title", "")
        self.created: float = data.get("created", time.time())
        self.updated: float = data.get("updated", self.created)
        self.messages: list[dict] = data.get("messages", [])
        # 這個對話上次用的介面選擇（後端／模型）。存在對話裡而不是全域設定，
        # 因為「跟哪個 AI 談」本來就是對話的屬性：重開 ccb 後回到同一個對話，
        # 應該還是跟同一個 AI 講話。不記住的話會悄悄退回 auto，而預設路由表
        # 裡沒有 qwen，使用者就會發現「我明明開 Qwen 卻是 Claude 回話」。
        self.ui: dict = data.get("ui") or {}
        # 一場對話最多一個未完成的 Qwen action checkpoint。舊檔沒有這欄時
        # 自然是 None；格式驗證在 agent.checkpoint，Conversation 只負責保存。
        checkpoint = data.get("qwen_checkpoint")
        self.qwen_checkpoint: dict | None = checkpoint if isinstance(checkpoint, dict) else None
        # 每個後端都補齊預設，避免舊檔或未來新增後端時 build_prompt KeyError
        self.backends: dict = {
            name: {"session_id": None, "seen": 0} for name in BACKENDS
        }
        for name, st in (data.get("backends") or {}).items():
            self.backends[name] = st

    # ------------------------------------------------------------ 建立 / 載入

    @classmethod
    def new(cls, chat_dir: Path) -> "Conversation":
        # 極低機率但成本近零：避開已存在的 id，杜絕 save() 無聲覆寫既有對話
        while True:
            cid = uuid.uuid4().hex[:12]
            if not (chat_dir / f"{cid}.json").exists():
                break
        return cls(chat_dir, {"id": cid, "created": time.time()})

    @classmethod
    def load(cls, chat_dir: Path, cid: str) -> "Conversation | None":
        path = chat_dir / f"{cid}.json"
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return None
        if not isinstance(data, dict):
            return None   # 合法 JSON 但非物件（如 [..]、"x"）：視為損壞
        data["id"] = cid  # 以檔名為準，避免檔名與內容 id 不符造成對話分裂
        try:
            return cls(chat_dir, data)
        except (KeyError, TypeError):
            return None

    @staticmethod
    def list_all(chat_dir: Path) -> list[dict]:
        """側欄用的對話清單（新到舊）。損壞檔一律略過，絕不讓 ccb chat 起不來。"""
        items = []
        for path in chat_dir.glob("*.json"):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    continue
                items.append({
                    "id": data.get("id") or path.stem,
                    "title": data.get("title") or "（空白對話）",
                    "updated": data.get("updated", 0),
                    "count": len(data.get("messages", []) or []),
                })
            except (json.JSONDecodeError, OSError, TypeError, AttributeError):
                continue
        return sorted(items, key=lambda x: x["updated"], reverse=True)

    # ------------------------------------------------------------ 持久化

    def to_dict(self) -> dict:
        data = {
            "id": self.id, "title": self.title,
            "created": self.created, "updated": self.updated,
            "messages": self.messages, "backends": self.backends,
            "ui": self.ui,
        }
        if self.qwen_checkpoint is not None:
            data["qwen_checkpoint"] = self.qwen_checkpoint
        return data

    def save(self) -> None:
        self.chat_dir.mkdir(parents=True, exist_ok=True)
        self.updated = time.time()
        path = self.chat_dir / f"{self.id}.json"
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=1),
                       encoding="utf-8")
        tmp.replace(path)  # 原子寫入，中途斷電不會壞檔

    def delete(self) -> None:
        (self.chat_dir / f"{self.id}.json").unlink(missing_ok=True)
        # 這個對話保存的完整工具輸出只是中間材料，跟著對話一起走。刪不乾淨
        # 不拋：對話已經沒了，為了殘留的暫存檔讓刪除失敗並不合理。
        shutil.rmtree(self.chat_dir / "tool-output" / self.id,
                      ignore_errors=True)

    def set_qwen_checkpoint(self, value: dict | None) -> None:
        """Set/clear trusted machine state; caller decides when to save atomically."""
        self.qwen_checkpoint = dict(value) if isinstance(value, dict) else None

    # ------------------------------------------------------------ 訊息

    def add_user(self, text: str) -> dict:
        msg = {"role": "user", "text": text, "ts": time.time()}
        self.messages.append(msg)
        if not self.title:
            self.title = _make_title(text)
        return msg

    def add_artifact(self, text: str, *, title: str, source: str,
                     provenance: dict | None = None,
                     truncated: int = 0) -> dict:
        """匯入一份 artifact。

        它有自己的 role，不是折進 user 訊息裡——匯入來的文字後面會被重播進
        build_prompt()／build_messages()，還會被 ccb sync 收進 HANDOFF.md，
        「這段不是使用者寫的」必須在每一層都活著（跟 role="summary" 同一個理由）。
        """
        msg = {
            "role": "artifact", "text": text, "ts": time.time(),
            "title": title, "source": source,
            "provenance": dict(provenance or {}),
        }
        if truncated:
            msg["truncated"] = int(truncated)
        self.messages.append(msg)
        if not self.title:
            self.title = _make_title(title)
        return msg

    def add_assistant(self, backend: str, model: str | None, text: str,
                      ok: bool, error: str | None = None,
                      activities: list[str] | None = None,
                      images: list[str] | None = None,
                      parts: list[dict] | None = None,
                      completion: dict | None = None,
                      trace_id: str | None = None,
                      turn_id: str | None = None,
                      outcome: str | None = None,
                      evidence: list[dict] | None = None,
                      pending_work: list[str] | None = None,
                      durable_progress: str = "",
                      prompt_reference: dict | None = None) -> dict:
        msg = {
            "role": "assistant", "backend": backend, "model": model,
            "text": text, "ts": time.time(), "ok": ok,
        }
        if error:
            msg["error"] = error
        if activities:
            msg["activities"] = activities
        if images:
            msg["images"] = images   # 相對於 chat/images/ 的檔名（供 /api/image 服務）
        if parts:
            # 按發生順序排好的片段：{"t": "text"|"act"|"img", "v": …}。
            # text/activities 兩個欄位是「分類收好」的版本（交接、複製、匯出都用它），
            # parts 則保留**時間序**——渲染時才看得出哪段思考對應哪句話。
            # 舊對話沒有這個欄位，渲染層要能退回舊行為。
            msg["parts"] = parts
        if completion:
            # Qwen harness 的機器可讀完成證據；不混進文字或 activities，後續
            # benchmark 可直接彙整，不必解析人類介面。
            msg["completion"] = dict(completion)
        if trace_id:
            msg["trace_id"] = str(trace_id)[:256]
        if turn_id:
            msg["turn_id"] = str(turn_id)[:256]
        if outcome in {"running", "complete", "partial", "stopped",
                       "blocked", "failed"}:
            msg["outcome"] = outcome
        if evidence:
            msg["evidence"] = [dict(item) for item in evidence[:200]
                               if isinstance(item, dict)]
        if pending_work:
            msg["pending_work"] = [str(item)[:500]
                                   for item in pending_work[:40]
                                   if str(item).strip()]
        if durable_progress:
            msg["durable_progress"] = str(durable_progress)[:4000]
        if prompt_reference:
            msg["prompt_reference"] = {
                str(key)[:100]: (str(value)[:500]
                                 if not isinstance(value, (int, float, bool))
                                 else value)
                for key, value in list(prompt_reference.items())[:20]
            }
        self.messages.append(msg)
        return msg

    # ------------------------------------------------------------ 交接組裝

    def build_prompt(self, backend: str, user_text: str,
                     full_history: bool = False,
                     total_char_limit: int | None = None) -> str:
        """組出送給 backend 的 prompt：交接前言（它沒看過的部分）＋ 新訊息。

        必須在 add_user() **之前**呼叫（gap 不含這則新訊息本身，
        新訊息以原文附在最後）。

        full_history 給沒有原生 session 的後端（目前為本機 Qwen）：每回合都
        重帶完整近期對話。total_char_limit 同時限制歷史與本次輸入，避免超過
        本機模型 context；Claude/Codex 不傳這兩個參數時維持原本行為。
        """
        gap = (self.messages if full_history else
               self.messages[self._backend_state(backend)["seen"]:])

        current_text = user_text
        history_limit = _HANDOFF_TOTAL_CHARS
        message_limit = _HANDOFF_MSG_CHARS
        if total_char_limit is not None:
            try:
                total_char_limit = max(1000, int(total_char_limit))
            except (TypeError, ValueError):
                total_char_limit = _HANDOFF_TOTAL_CHARS
            if len(current_text) > total_char_limit:
                current_text = (current_text[:total_char_limit]
                                + "\n\n…（輸入超過本機 Qwen 上下文安全上限，已截斷）")
            # 前言本身保留約 800 字元空間；本次輸入優先，剩餘額度才放歷史。
            history_limit = max(0, total_char_limit - len(current_text) - 800)
            message_limit = max(1000, total_char_limit)

        if not gap:
            return current_text

        lines, dropped = self._format_gap(
            gap, message_limit=message_limit, total_limit=history_limit)
        if not lines:
            return current_text
        preamble = (
            f"{CHAT_PREAMBLE_PREFIX}這個對話同時由多個 AI 助手協作，你是其中之一。"
            "以下是你尚未看到的先前對話，請直接接續脈絡，"
            "不要自我介紹、不要重述這段內容。）\n\n"
        )
        if dropped:
            preamble += f"（更早的 {dropped} 則訊息因篇幅略過）\n\n"
        return (preamble + "\n\n".join(lines) +
                f"\n\n{CHAT_END_MARKER}\n\n" + current_text)

    def build_messages(self, backend: str,
                       char_limit: int | None = None, *,
                       token_limit: int = 0, counter=None) -> list[dict]:
        """把對話歷史轉成 OpenAI role 訊息（給沒有原生 session 的後端）。

        與 build_prompt() 的差別，也是加工具層之後非做不可的一件事：
        build_prompt 把所有東西壓成**一個 user 字串**，一問一答夠用，但
        agentic 迴圈需要真正的 role 結構——尤其工具結果一定要是 role="tool"。
        Qwen3 的 chat template 會用「最後一則真正的 user 訊息」當界線來清除
        更早的思考內容，工具結果若被誤標成 user，多步推理就會被切斷
        （AI-Agent 精讀課 ch2 明確點出這個 Qwen3 專屬的坑）。

        回傳的清單**不含本次新訊息**，由呼叫端自己接在後面。
        超過 char_limit 時從最舊的開始丟，並在第一則保留訊息前面註明丟了幾則。
        """
        limit = _HANDOFF_TOTAL_CHARS if char_limit is None else max(1000, int(char_limit))

        def _select(bound: int) -> tuple[list[dict], int]:
            kept: list[dict] = []
            total = 0
            dropped = 0
            for index in range(len(self.messages) - 1, -1, -1):
                msg = self.messages[index]
                content = self._as_message_content(backend, msg)
                if not content:
                    continue
                content = _neutralise_unbacked_claim(msg, content)
                if total + len(content) > bound and kept:
                    dropped = index + 1
                    break
                # 摘要放在 user 位置：它是「給模型的背景資料」，不是模型說過的話。
                role = ("user" if msg["role"] in ("user", "summary", "artifact")
                        else "assistant")
                kept.insert(0, {"role": role, "content": content})
                total += len(content)
            return kept, dropped

        kept, dropped = _select(limit)
        # 選「幾則」用字元增量（便宜）；有 token 上限與計數器時再**量一次**，
        # 真的超標才按比例收緊重選一次。最多數兩次 token，不是每則都數。
        if token_limit > 0 and counter is not None and kept:
            measured = budget.measure("對話歷史", kept, char_limit=limit,
                                      token_limit=token_limit, counter=counter)
            if measured.unit == budget.TOKENS and measured.over:
                tighter = max(1000, int(limit * measured.limit
                                        / max(1, measured.used)))
                kept, dropped = _select(tighter)
        if dropped and kept:
            kept[0]["content"] = (f"（更早的 {dropped} 則訊息因篇幅略過）\n\n"
                                  + kept[0]["content"])
        return kept

    def has_other_backends(self, backend: str) -> bool:
        """歷史裡是否有別的 AI 回覆過（決定要不要跟模型解釋【】標記）。"""
        return any(m["role"] == "assistant" and m.get("backend") not in (backend, None)
                   for m in self.messages)

    @staticmethod
    def _as_message_content(backend: str, msg: dict) -> str:
        """單則訊息轉成內容字串；空訊息回空字串代表略過。"""
        text = (msg.get("text") or "").strip()
        if not text:
            text = _interrupted_turn_summary(msg)
            if not text:
                return ""
        if len(text) > _HANDOFF_MSG_CHARS:
            text = text[:_HANDOFF_MSG_CHARS] + "…（截斷）"
        if msg["role"] == "user":
            return text
        if msg["role"] == "summary":
            return f"（先前 {msg.get('covers', '?')} 則對話的摘要）\n{text}"
        if msg["role"] == "artifact":
            # 先截斷再包邊界（上面已截過），順序反過來會把結束標記切掉
            return _artifact_body(msg, text)
        # 別的 AI 的回覆放在 assistant 位置，但標明來源，免得模型把它當成
        # 自己說過的話而前後矛盾。標記的意義由系統提示詞解釋。
        origin = msg.get("backend")
        if origin and origin != backend:
            label = _ROLE_LABEL.get(origin, "AI")
            model = msg.get("model") or ""
            return f"【{label}{'·' + model if model else ''}】{text}"
        return text

    def remember_ui(self, mode: str, model: str) -> None:
        """記住這個對話用的後端與模型（下次載入這個對話時恢復）。"""
        self.ui["mode"] = mode
        self.ui["model"] = model or ""

    def recall_ui(self, default_mode: str = "auto") -> tuple[str, str]:
        """取回上次的後端與模型；沒記錄過就回預設值。"""
        mode = self.ui.get("mode") or default_mode
        return str(mode), str(self.ui.get("model") or "")

    def mark_seen(self, backend: str) -> None:
        """該後端已看完目前所有訊息（在它成功回覆後呼叫）。"""
        self._backend_state(backend)["seen"] = len(self.messages)

    def session_id(self, backend: str) -> str | None:
        return self._backend_state(backend).get("session_id")

    def set_session_id(self, backend: str, sid: str) -> None:
        self._backend_state(backend)["session_id"] = sid

    def _backend_state(self, backend: str) -> dict:
        """取得（必要時建立）某後端的水位線狀態，容忍未知後端名。"""
        return self.backends.setdefault(backend, {"session_id": None, "seen": 0})

    @staticmethod
    def _format_gap(gap: list[dict],
                    message_limit: int = _HANDOFF_MSG_CHARS,
                    total_limit: int = _HANDOFF_TOTAL_CHARS) -> tuple[list[str], int]:
        """把訊息清單格式化成交接段落；超過總量時從最舊的開始丟。"""
        lines: list[str] = []
        total = 0
        dropped = 0
        for msg in reversed(gap):  # 從最新往回收，超量就丟更舊的
            if msg["role"] == "user":
                label = "【使用者】"
            elif msg["role"] == "summary":
                label = f"【先前 {msg.get('covers', '?')} 則對話的摘要】"
            elif msg["role"] == "artifact":
                label = f"【匯入的 artifact：{msg.get('title') or '未命名'}】\n"
            else:
                who = _ROLE_LABEL.get(msg.get("backend", ""), "AI")
                model = msg.get("model") or ""
                label = f"【{who}{'·' + model if model else ''}】"
            text = msg["text"]
            if len(text) > message_limit:
                text = text[:message_limit] + "…（截斷）"
            if msg["role"] == "artifact":
                # 邊界要成對，所以先截內文再包；包好之後就不能再切了
                text = _artifact_body(msg, text)
            entry = f"{label}{text}"
            if msg["role"] == "artifact" and len(entry) > total_limit:
                # 切下去會留下沒有結束標記的容器——界線不明比缺席更糟，整則丟掉
                dropped = len(gap) - len(lines)
                break
            if total + len(entry) > total_limit and lines:
                dropped = len(gap) - len(lines)
                break
            if total_limit <= 0:
                dropped = len(gap)
                break
            if len(entry) > total_limit:
                entry = entry[:total_limit] + "…（截斷）"
            lines.insert(0, entry)
            total += len(entry)
        return lines, dropped



def _artifact_body(msg: dict, text: str) -> str:
    """匯入的 artifact 內文：截斷說明在裡面，外面包一層不受信任邊界。"""
    omitted = int(msg.get("truncated") or 0)
    if omitted:
        text = f"{text}\n\n（此處截斷，省略約 {omitted:,} 字元）"
    return delimit_untrusted(text, source=msg.get("source") or "未知來源")

def _make_title(text: str) -> str:
    """從使用者訊息取側欄標題：首個非空行、去掉 markdown 記號、截 40 字。"""
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        line = line.lstrip("#>-*・ ").strip()   # 去掉標題/引用/清單記號
        if line:
            return line[:40]
    return "（空白對話）"


def _interrupted_turn_summary(msg: dict) -> str:
    """讓舊的 activity-only 中止回合能被下一輪看見，但不重播原始工具輸出。"""
    if msg.get("role") != "assistant":
        return ""
    completion = msg.get("completion")
    completion = completion if isinstance(completion, dict) else {}
    incomplete = (msg.get("ok") is False
                  or completion.get("task_completed") is False)
    if not incomplete:
        return ""
    raw_activities = msg.get("activities")
    activities = list(raw_activities) if isinstance(raw_activities, list) else []
    activities.extend(
        part.get("v")
        for part in (msg.get("parts") or [])
        if isinstance(part, dict) and part.get("t") == "act"
    )
    safe: list[str] = []
    seen: set[str] = set()
    for raw in activities:
        value = " ".join(str(raw or "").split())
        if (not value or value in seen
                or not value.startswith(_SAFE_INTERRUPTED_ACTIVITY_PREFIXES)):
            continue
        seen.add(value)
        safe.append(value[:_INTERRUPTED_ACTIVITY_MAX_CHARS])
    def count(name: str) -> int:
        try:
            return max(0, int(completion.get(name) or 0))
        except (TypeError, ValueError):
            return 0

    tool_calls = count("tool_calls")
    rounds = count("model_rounds")
    if not safe and not tool_calls and not rounds:
        return ""
    metrics = []
    if tool_calls:
        metrics.append(f"工具 {tool_calls} 次")
    if rounds:
        metrics.append(f"模型 {rounds} 輪")
    header = "（上一個 Qwen 回合被中止，沒有產生最終回答"
    if metrics:
        header += "；已執行" + "、".join(metrics)
    header += "。以下是保存下來的階段記錄，不代表分析已完成。）"
    if not safe:
        return header
    body = "\n".join(f"- {value}" for value in safe[-_INTERRUPTED_ACTIVITY_MAX_ITEMS:])
    return header + "\n" + body


def _neutralise_unbacked_claim(msg: dict, content: str) -> str:
    """把「宣稱做過某件事、當時卻一次工具都沒呼叫」的舊回覆換成一句說明。

    **理由是實測出來的**：歷史裡累積三句一模一樣的「改好了」之後，模型就不再
    呼叫工具了——它直接把那句話抄一遍。R-H26 的事實查核擋得住當下那一次，
    但擋不住「上一輪的謊被當成範本」。

    判斷依據是存在對話裡的事實：活動列有沒有「本回合共呼叫工具」那一行
    （只有 tool_calls > 0 才會寫進去），不是猜語氣。
    """
    from ..agent.limits import claims_action
    if msg.get("role") != "assistant" or not claims_action(content):
        return content
    activities = msg.get("activities") or []
    if any("本回合共呼叫工具" in str(a) for a in activities):
        return content          # 真的做過，原樣保留
    return ("（這則先前的回覆宣稱做過某件事，但當時一次工具都沒有呼叫，"
            "實際上什麼都沒發生。不要照抄它的說法。）")
