"""對話摘要與壓縮（/compact、/recap 的核心）。

為什麼需要它：ccb 的對話是「唯一事實來源」，每次切後端都要把對方沒看過的部分
重帶一次。談久了這份歷史會越來越長，Claude/Codex 的 context 會被塞滿，
本機 Qwen 更是每回合都重帶完整歷史——不壓縮的話，同一段舊對話會被反覆付費。

設計取捨：

* **摘要用真模型做，不用規則式。** 參考實作（claw-code 的 `compact.rs`）是規則式
  （數角色、抓檔名、抓含 todo 的句子），便宜但摘出來的東西不能用。這裡花一次
  便宜模型的呼叫換一份真的能接續的摘要。

* **舊訊息不會被刪掉。** 壓縮前先把整個對話原封不動備份到 `chat/archive/`，
  壓縮只是換掉 `conv.messages`。使用者反悔或摘要爛掉時還救得回來。

* **摘要是一個獨立的 role（"summary"）**，不是偽裝成 user 或 assistant 的訊息。
  渲染層看得出「這裡壓縮過」，模型也看得到「（先前 N 則對話的摘要）」的明確標示。

* **內部呼叫帶 `<ccb-internal>` 標記**，`ccb sync` 會整筆略過，
  免得摘要 prompt 把 HANDOFF.md 洗版。
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from ..markers import CCB_INTERNAL_MARKER
from .backends import MODEL_VARIANTS

# 壓縮時保留最近幾則原文（其餘進摘要）
KEEP_RECENT_DEFAULT = 6

# 送進摘要器的對話上限（字元）；太長的話摘要器自己也會爆
_TRANSCRIPT_LIMIT = 120_000
_MSG_LIMIT = 8_000

_ROLE_LABEL = {"claude": "Claude", "codex": "Codex", "qwen": "Qwen"}

_PROMPT = """{marker}
你正在為一段「多個 AI 協作」的對話做摘要。這份摘要會**取代原始訊息**成為後續對話
唯一的上下文，所以漏掉的東西就等於永遠消失了。請用繁體中文寫，並嚴格遵守：

必須保留：
- 使用者的目標與需求（原話的意思，不要美化）
- 已經做出的決定**與理由**
- 動過的檔案路徑、執行過的指令、具體的數值與名稱
- 還沒做完的事、卡住的地方、待確認的問題

必須丟掉：
- 寒暄、客套、重複的內容
- 已經被推翻的做法（除非「為什麼被推翻」很重要）
- 工具輸出的原文（保留結論即可）

格式要求：
- 不要呼叫任何工具，直接輸出摘要本文
- 不要寫「以下是摘要」這種開場白，也不要寫結語
- 用條列，必要時分小標題
{task}{extra}
以下是要摘要的對話：

<對話>
{transcript}
</對話>"""


# 未完成的 todo 狀態要帶進摘要——回合內的筆記那一關早就這樣做了（它會把「正在
# 回答的問題」一起餵給濃縮器）；對話層級的 /compact 卻是任務盲的，明明手上就
# 有待辦清單。摘要會**取代**原始訊息，把下一步要用的東西摘掉等於白做。
_TASK_MAX_ITEMS = 12
_TASK_MAX_CHARS = 500
_UNFINISHED = {"pending", "in_progress"}
_TASK_MARK = {"in_progress": "[~]", "pending": "[ ]"}


def task_context(checkpoint) -> str:
    """從對話的 checkpoint 抽出目標與未完成項目；沒有就回空字串。

    回空字串是**刻意**的合約：沒有待辦狀態時 prompt 必須跟今天一字不差，
    這個功能才不會在沒有任務的對話裡改變既有行為。
    """
    if not isinstance(checkpoint, dict):
        return ""
    goal = str(checkpoint.get("question") or "").strip()[:_TASK_MAX_CHARS]
    items = []
    raw = checkpoint.get("todos")
    if isinstance(raw, list):
        for entry in raw[:_TASK_MAX_ITEMS]:
            if not isinstance(entry, dict):
                continue
            status = str(entry.get("status") or "pending")
            if status not in _UNFINISHED:
                continue
            content = str(entry.get("content") or "").strip()[:_TASK_MAX_CHARS]
            if content:
                items.append(f"{_TASK_MARK.get(status, '[ ]')} {content}")
    if not goal and not items:
        return ""
    lines = ["", "這段對話手上還有沒做完的工作。摘要**必須**保留這些項目要用到的"
             "檔案路徑、決定、數值與卡住的原因："]
    if goal:
        lines.append(f"目前的目標：{goal}")
    if items:
        lines.append("未完成項目：")
        lines.extend(f"  {item}" for item in items)
    lines.append("")
    return "\n".join(lines)


def build_transcript(messages: list[dict], limit: int = _TRANSCRIPT_LIMIT) -> str:
    """把訊息攤平成摘要器讀得懂的文字。太長時從最舊的開始丟。"""
    lines: list[str] = []
    total = 0
    dropped = 0
    for index in range(len(messages) - 1, -1, -1):
        msg = messages[index]
        text = (msg.get("text") or "").strip()
        if not text:
            continue
        if len(text) > _MSG_LIMIT:
            text = text[:_MSG_LIMIT] + "…（截斷）"
        if msg["role"] == "user":
            label = "【使用者】"
        elif msg["role"] == "summary":
            label = "【更早的摘要】"
        else:
            who = _ROLE_LABEL.get(msg.get("backend", ""), "AI")
            label = f"【{who}】"
        entry = f"{label}{text}"
        if total + len(entry) > limit and lines:
            dropped = index + 1
            break
        lines.insert(0, entry)
        total += len(entry)
    if dropped:
        lines.insert(0, f"（更早的 {dropped} 則訊息因篇幅未納入）")
    return "\n\n".join(lines)


def build_prompt(messages: list[dict], instruction: str = "",
                 checkpoint=None) -> str:
    extra = ""
    if instruction.strip():
        extra = (f"\n使用者特別要求這份摘要著重於：{instruction.strip()}\n"
                 f"（仍然要遵守上面的必須保留/丟掉規則）\n")
    return _PROMPT.format(marker=CCB_INTERNAL_MARKER, extra=extra,
                          task=task_context(checkpoint),
                          transcript=build_transcript(messages))


def resolve_backend(project, requested: str) -> tuple[str, str]:
    """決定摘要要用哪個後端。回傳 (後端, 為什麼)。

    "auto" 的意思是「用最省的那個」：本機 Qwen 服務**已經**載入好的話就用它
    （免費、離線、不動 Max 額度）；沒載入就不為了摘要去載 52 GB，退回 Claude haiku。
    """
    requested = (requested or "auto").strip().lower()
    if requested != "auto":
        return requested, ""
    from .backends import _qwen_health
    base_url = str(project.config.get("qwen_base_url") or "http://127.0.0.1:8766")
    if _qwen_health(base_url):
        return "qwen", "本機 Qwen 服務已載入，直接用它（離線、不計費）"
    return "claude", "本機 Qwen 未載入，改用 Claude haiku（不為了摘要載入 52 GB）"


def summarize(project, messages: list[dict], *, backend: str, model: str = "",
              instruction: str = "", stopped=None,
              checkpoint=None) -> tuple[str, str]:
    """跑一次摘要。回傳 (摘要文字, 錯誤訊息)；成功時錯誤為空字串。"""
    from .backends import BACKEND_CLASSES

    usable = [m for m in messages if (m.get("text") or "").strip()]
    if not usable:
        return "", "這個對話還沒有內容可以摘要。"
    if backend not in BACKEND_CLASSES:
        return "", f"未知的摘要後端：{backend}"

    from ..model_profiles import project_config, bind_dispatch, mode_for
    cfg = project_config(project)
    # A summary is a separate request; never inherit a routed parent model.
    cfg.pop("_model_profile", None)
    prompt = build_prompt(usable, instruction, checkpoint)
    options: dict = {}
    if backend == "qwen":
        options["qwen"] = {
            key: cfg.get(key) for key in (
                # 權重版本與路徑要一起帶，否則摘要會去載原檔而不是選用的版本
                "qwen_model_variant", *MODEL_VARIANTS.values(),
                "model_capabilities_mode", "model_capability_metadata",
                "qwen_python", "qwen_base_url",
                "qwen_server", "qwen_vlm_python",
                "qwen_auto_start", "qwen_start_timeout", "qwen_enable_thinking",
                "qwen_temperature", "qwen_top_p", "qwen_top_k",
            )
        }
        # 摘要不需要工具，也不該讀專案記憶（那會混進不屬於這段對話的東西）
        options["qwen"].update({"qwen_tools": False, "qwen_project_memory": False,
                                "qwen_max_tokens": 2048, "qwen_system_prompt": ""})

    if mode_for(cfg) != "legacy":
        if backend == "qwen":
            if mode_for(cfg) == "enforce":
                # Summary has no tool/action phase: explicitly disable thinking.
                options["qwen"]["qwen_enable_thinking"] = False
            bound, profile = bind_dispatch(options["qwen"], backend, purpose="summary")
            options["qwen"] = bound
        else:
            profile_cfg = {"model_capabilities_mode":mode_for(cfg),
                           "model_capability_metadata":cfg.get("model_capability_metadata")}
            _, profile = bind_dispatch(profile_cfg, backend, model or None, purpose="summary")
        options["_model_profile"] = profile
        options["_model_purpose"] = "summary"
    instance = BACKEND_CLASSES[backend]()
    if stopped is not None and stopped():
        return "", "已由使用者停止"
    result = instance.run(prompt, model or None, None, project.root,
                          options, lambda *_: None)
    text = (result.get("text") or "").strip()
    if not result.get("ok") and not text:
        return "", result.get("error") or "摘要失敗"
    if not text:
        return "", "摘要器沒有回傳任何內容"
    return text, ""


def archive(conv) -> Path | None:
    """壓縮前先整份備份，讓使用者反悔時救得回來。回傳備份路徑。"""
    try:
        directory = conv.chat_dir / "archive"
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{conv.id}-{int(time.time())}.json"
        path.write_text(json.dumps(conv.to_dict(), ensure_ascii=False, indent=1),
                        encoding="utf-8")
        return path
    except OSError:
        return None


class BackupFailed(Exception):
    """備份寫不出去。壓縮是破壞性動作，備份失敗就必須中止。"""


def compact(conv, summary: str, keep_recent: int = KEEP_RECENT_DEFAULT
            ) -> tuple[int, Path]:
    """用摘要取代較早的訊息。回傳 (被摘要掉幾則, 備份路徑)。

    備份失敗會丟 BackupFailed 並**完全不動對話**——壓縮會蓋掉原始訊息，
    沒有備份就等於永久刪除，這種情況寧可什麼都不做。
    """
    keep_recent = max(0, int(keep_recent))
    cut = len(conv.messages) - keep_recent
    if cut <= 0:
        return 0, None

    backup = archive(conv)
    if backup is None:
        raise BackupFailed(
            f"無法把原對話備份到 {conv.chat_dir / 'archive'}；"
            f"為了不弄丟訊息，這次不進行壓縮。請檢查磁碟空間與目錄權限。")
    node = {"role": "summary", "text": summary, "covers": cut, "ts": time.time()}
    conv.messages = [node] + conv.messages[cut:]

    # 水位線是訊息索引，壓縮後整串往前位移，必須跟著修正，
    # 否則下一次交接會把不該重送的內容再送一次（或漏送）。
    for state in conv.backends.values():
        seen = state.get("seen", 0) or 0
        state["seen"] = (0 if seen <= 0
                         else min(len(conv.messages), max(0, seen - cut + 1)))
    conv.save()
    return cut, backup


def context_tokens(conv, ratio: float | None = None,
                   config: dict | None = None) -> int:
    """Stored-conversation tokens; exact with Qwen tokenizer, labelled fallback."""
    return context_stats(conv, config=config, ratio=ratio)["tokens"]


def auto_compact_state(project, conv, *, blocking: bool = True) -> dict:
    """自動壓縮的判斷依據，同時給狀態列顯示用。"""
    cfg = project.config
    try:
        window = max(1000, int(cfg.get("context_window_tokens") or 120000))
    except (TypeError, ValueError):
        window = 120000
    try:
        at = min(0.99, max(0.1, float(cfg.get("auto_compact_at") or 0.75)))
    except (TypeError, ValueError):
        at = 0.75
    stats = context_stats(conv, config=cfg, blocking=blocking)
    used = stats["tokens"]
    image_aware = bool(stats.get("includes_images"))
    # 含圖請求的伺服器觀測值把視覺 prefill 算進去了；純文字重算一定系統性偏低，
    # 拿它做壓縮判斷等於用一個已知錯誤的數字。有觀測值就改用
    # 「觀測值 ＋ 之後新增訊息的文字」。
    ui = conv.ui or {}
    observed = ui.get("last_qwen_request_tokens")
    if observed and ui.get("last_qwen_request_had_images"):
        try:
            base = int(observed)
        except (TypeError, ValueError):
            base = 0
        if base > 0:
            mark = ui.get("last_qwen_request_upto")
            newer = []
            if isinstance(mark, int) and 0 < mark <= len(conv.messages):
                newer = conv.messages[mark:]
            elif not isinstance(mark, int):
                newer = []
            added = 0
            if newer:
                from .tokens import count_conversation
                added = count_conversation(cfg, newer, blocking=blocking).tokens
            used = base + added
            image_aware = True
    return {"used": used, "window": window, "at": at,
            "image_count": stats.get("image_count", 0),
            "includes_images": image_aware,
            "percent": int(used * 100 / window) if window else 0,
            "enabled": bool(cfg.get("auto_compact", True)),
            "due": bool(cfg.get("auto_compact", True)) and used >= window * at,
            "exact": stats["token_exact"],
            "source": stats["token_source"],
            "scope": stats["token_scope"],
            "error": stats["token_error"]}


def maybe_auto_compact(project, conv, note) -> bool:
    """需要的話就自動壓一次。回傳有沒有真的壓。note(文字) 用來回報進度。

    壓縮會呼叫一次模型，是有感的延遲——所以一定要講出來，
    不然使用者會以為送個訊息怎麼卡住了。
    """
    state = auto_compact_state(project, conv)
    if not state["due"]:
        return False
    keep = int(project.config.get("compact_keep_recent", KEEP_RECENT_DEFAULT))
    if len(conv.messages) <= keep:
        return False
    backend, _ = resolve_backend(project, project.config.get("compact_backend"))
    note(f"上下文已達 {state['percent']}%（"
         f"{'精確' if state.get('exact') else '估算'} {state['used']:,} tokens），"
         f"自動壓縮中…（{backend}）")
    summary, error = summarize(project, conv.messages, backend=backend,
                               model=str(project.config.get("compact_model") or ""),
                               checkpoint=conv.qwen_checkpoint)
    if error:
        note(f"自動壓縮失敗（{error}）——這回合先照原樣送出")
        return False
    try:
        covered, backup = compact(conv, summary, keep)
    except BackupFailed as exc:
        note(f"自動壓縮已中止：{exc}")
        return False
    if covered:
        after = auto_compact_state(project, conv)
        note(f"已自動壓縮 {covered} 則訊息（{state['percent']}% → {after['percent']}%）"
             + (f"，原對話備份在 {backup.name}" if backup else ""))
    return bool(covered)


def context_stats(conv, config: dict | None = None,
                  ratio: float | None = None, *, blocking: bool = True) -> dict:
    """`/context` data with exact Qwen tokenization and an honest fallback."""
    from .tokens import (DEFAULT_CHARS_PER_TOKEN, count_conversation,
                         estimate_tokens)
    per_role = {"user": 0, "assistant": 0, "summary": 0}
    chars = 0
    for msg in conv.messages:
        size = len(msg.get("text") or "")
        chars += size
        per_role[msg["role"] if msg["role"] in per_role else "assistant"] += size
    if ratio is None:
        ratio = (conv.ui or {}).get("chars_per_token", DEFAULT_CHARS_PER_TOKEN)
    approximate = estimate_tokens(chars, ratio)
    count = count_conversation(config or {}, conv.messages, ratio=ratio,
                               blocking=blocking)
    return {
        "messages": len(conv.messages),
        "chars": chars,
        "user_chars": per_role["user"],
        "assistant_chars": per_role["assistant"],
        "summary_chars": per_role["summary"],
        # Keep this compatibility field for API/tests, but never present it as exact.
        "approx_tokens": approximate,
        "tokens": count.tokens,
        "token_exact": count.exact,
        "token_scope": count.scope,
        "token_source": count.source,
        "token_error": count.error,
        # 純文字計數看不到視覺 prefill。張數帶出去，介面才說得出少算了什麼。
        "image_count": count.image_count,
        "includes_images": count.includes_images,
    }
