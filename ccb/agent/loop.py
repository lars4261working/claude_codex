"""Agentic 迴圈（harness）：模型 → 工具 → 模型 → …直到它給出最終回答。

Agent = Model + Harness。Harness 要負責的事在這裡全部到齊：

    約束(Constrain)  最大輪數、牆鐘逾時、工具輸出總預算、每輪最多幾個呼叫
    驗證(Verify)     參數轉型、沙箱檢查、重複呼叫偵測
    糾正(Correct)    工具錯誤原樣回饋給模型讓它自己修；連續失敗才熔斷
    收斂(Converge)   代理狀態列 + 最後一輪強制關閉工具，逼出最終答案

刻意不做的事：不自動重試整個回合、不做多代理、不做動態工具發現。
本機 27B 模型的失敗模式主要是「停不下來」而不是「想不出來」，
所以 harness 的重點放在收斂，不在擴張。
"""

from __future__ import annotations

import json
import time
import dataclasses
from dataclasses import dataclass, field
from pathlib import Path

from .. import imagegen, imagejobs
from . import checkpoint as checkpoint_mod, completion, limits, prompt as prompt_mod
from .limits import claims_action
from .client import (ClientError, MlxClient, StreamResult, ToolCall,
                     content_text)
from .sandbox import Workspace
from .tools import (ToolContext, ToolSpec, available_tools, execute,
                    openai_schema, render_todos, WRITABLE_WORKER_TOOLS)

# 一輪裡最多接受幾個工具呼叫（Qwen3 偶爾會一口氣噴一串，全跑完會失控）
MAX_CALLS_PER_ITERATION = 4


def estimate_chars(messages: list[dict]) -> int:
    # 看圖的訊息 content 是陣列，len() 會回元素個數——一定要先轉成文字
    return sum(len(content_text(m.get("content"))) for m in messages)


def _latest_message_images(messages: list[dict]) -> list[Path]:
    """取最近一則真正附給模型的本機圖片；追問時也能拿到 carry 的圖。"""
    for message in reversed(messages):
        if message.get("role") != "user" or not isinstance(message.get("content"), list):
            continue
        found: list[Path] = []
        for part in message["content"]:
            if not isinstance(part, dict) or part.get("type") != "image_url":
                continue
            value = part.get("image_url")
            url = value.get("url") if isinstance(value, dict) else value
            if not isinstance(url, str) or url.startswith(("data:", "http://", "https://")):
                continue
            try:
                path = Path(url).expanduser().resolve()
            except (OSError, ValueError):
                continue
            if path.is_file():
                found.append(path)
        if found:
            return found
    return []


def _clear_oldest(messages: list[dict], budget: int, keep_recent: int,
                  summarize=None) -> int:
    """把較早的工具結果換成短標記；有 summarize 就先濃縮成筆記再換。

    筆記寫進**第一則**被清掉的位置（時序不變），其餘寫短標記。上一輪留下的筆記
    本身也會被當成素材再餵一次——所以筆記會自己越滾越濃，不會一份一份疊上去。
    """
    total = estimate_chars(messages)
    if total <= budget:
        return 0
    indexes = [i for i, m in enumerate(messages) if m.get("role") == "tool"]
    if keep_recent > 0:
        indexes = indexes[:-keep_recent]
    victims = []
    for index in indexes:
        content = messages[index].get("content") or ""
        if content.startswith(limits.CLEARED_TOOL_RESULT):
            continue
        victims.append(index)
        total += len(limits.CLEARED_TOOL_RESULT) - len(content)
        if total <= budget:
            break
    if not victims:
        return 0
    note = ""
    if summarize is not None:
        # 摘要失敗（連線斷、模型只吐工具語法）就回空字串，退回原本的直接清掉——
        # 保留材料是加分項，不能因為它失敗就讓整個回合掛掉。
        note = summarize([messages[i].get("content") or "" for i in victims])
    for order, index in enumerate(victims):
        messages[index]["content"] = (
            limits.NOTE_PREFIX + note if (order == 0 and note)
            else limits.CLEARED_TOOL_RESULT)
    return len(victims)


def microcompact(messages: list[dict], budget: int,
                 keep_recent: int = limits.KEEP_RECENT_TOOL_RESULTS,
                 summarize=None) -> int:
    """把較早的工具結果內容清掉，直到總量回到預算內。回傳清了幾則。

    只動 `role="tool"` 的內容——使用者的問題與模型的說明是推理的骨架，
    清掉會讓它忘記自己在做什麼；工具結果則多半是已經看過、結論已經寫進
    對話裡的原始資料。這跟 claurst 規格裡的 microcompact 是同一個做法。

    **分兩階段**：先保護最近幾則，清更早的；如果清完還是超標
    （例如只跑了三輪但每次都讀了一個大檔），就退讓到只保護最後一則。
    只保護「最後一則」是底線——模型正在用它推理，清掉它等於白跑那一輪。
    """
    cleared = _clear_oldest(messages, budget, keep_recent, summarize)
    if estimate_chars(messages) > budget and keep_recent > 1:
        cleared += _clear_oldest(messages, budget, 1, summarize)
    return cleared


@dataclass
class LoopConfig:
    max_iterations: int = limits.DEFAULT_MAX_ITERATIONS
    turn_timeout: float = limits.DEFAULT_TURN_TIMEOUT
    tool_budget_chars: int = limits.TURN_TOOL_BUDGET_CHARS
    result_max_chars: int = limits.TOOL_RESULT_MAX_CHARS
    bash_timeout: int = limits.BASH_DEFAULT_TIMEOUT
    sampling: dict = field(default_factory=dict)
    show_thinking: bool = True
    context_budget_chars: int = limits.CONTEXT_BUDGET_CHARS
    final_max_tokens: int = limits.FINAL_MAX_TOKENS
    compact_notes: bool = True
    # 子代理自己一定要是 False，不然它會再派一個子代理，無限往下（R-H22）
    allow_explore: bool = True
    explore_iterations: int = limits.EXPLORE_MAX_ITERATIONS
    # 本機生圖的設定；空字典 = 這個回合不能生圖（子代理永遠是空的）
    image_config: dict = field(default_factory=dict)
    # 問使用者的入口（由前端提供）；None = 這個回合問不了。子代理永遠是 None
    ask: object = None
    ask_timeout: float = limits.DEFAULT_ASK_TIMEOUT
    # 算圖前先放掉 LLM 權重的入口（可逆，見 run_image）；None = 不放
    free_memory: object = None
    # backend 已挑好的靜態工具包名稱，供 benchmark/完成指標直接讀取。
    tool_pack: str = "full"
    # Conversation 提供的原子 checkpoint callback 與本回合明確要求恢復的資料。
    checkpoint: object = None
    resume_checkpoint: dict | None = None
    # Parent-only adapters supplied after the backend has established the MLX
    # endpoint and worker lifecycle registry.  launcher(args) returns
    # (opaque_bundle, bounded_summary); merger(bundle) returns only after atomic
    # publication in the parent worktree.
    worker_launcher: object = None
    worker_merger: object = None
    # Nested writable workers receive a fresh context and reduced hard allowlist;
    # they must not inherit parent callbacks, checkpoint state or recursive tools.
    worker_mode: bool = False
    # Worker orchestration supplies an explicit mutation-only contract.  Its
    # isolated run_tests evidence is useful diagnostics but never a prerequisite
    # (or substitute) for the later parent-side verification.
    contract_override: completion.CompletionContract | None = None


@dataclass
class LoopResult:
    text: str = ""
    ok: bool = True
    error: str | None = None
    activities: list[str] = field(default_factory=list)
    usage: dict = field(default_factory=dict)
    iterations: int = 0
    tool_calls: int = 0
    continuations: int = 0
    finish_reason: str | None = None
    messages: list[dict] = field(default_factory=list)
    phase: str = completion.TaskPhase.FINAL.value
    completion: dict = field(default_factory=dict)
    todos: list[dict] = field(default_factory=list)
    todos_complete: bool = True
    # A copy of this loop's ordered trusted journal.  Worker coordinators convert
    # it to structured WorkerEvidence; they must never infer evidence from prose
    # or append a nested journal to the parent ToolContext.
    events: list[completion.ToolEvent] = field(default_factory=list)


def _args_key(call: ToolCall) -> str:
    try:
        return call.name + "|" + json.dumps(call.arguments, sort_keys=True,
                                            ensure_ascii=False)
    except (TypeError, ValueError):
        return call.name + "|" + repr(call.arguments)


def _assistant_message(text: str, calls: list[ToolCall]) -> dict:
    """組回填給模型的 assistant 訊息。

    `arguments` 必須是 **JSON 字串**（OpenAI 標準格式），不是 dict。
    很容易搞混的地方是「兩層各要什麼」：

        HTTP 請求  ──字串──▶  mlx_lm server.py:146-150 自己 json.loads()
                                     │
                                     └──dict──▶  Qwen3 chat template 的
                                                 `tool_call.arguments|items`

    模板確實需要 dict，但**轉換是 mlx_lm 負責的**。直接送 dict 會讓它的
    `json.loads(dict)` 拋 TypeError，server 回 404
    「the JSON object must be str, bytes or bytearray, not dict」。
    這個坑只有真的打 server 才測得出來——用 tokenizer 直接驗模板會驗錯層。
    """
    message: dict = {"role": "assistant", "content": text or ""}
    if calls:
        message["tool_calls"] = [
            {"type": "function", "id": call.id,
             "function": {"name": call.name,
                          "arguments": json.dumps(call.arguments,
                                                  ensure_ascii=False)}}
            for call in calls
        ]
    return message


def run_agent_loop(client: MlxClient, workspace: Workspace,
                   messages: list[dict], specs: list[ToolSpec],
                   config: LoopConfig, emit, is_stopped) -> LoopResult:
    """跑完一個回合。

    ``activity`` 是會保存的工具時間線；``status`` 只是畫面上單行覆寫的
    進度。長時間圖片工作不可把每次心跳冒充成永久 activity。
    """
    if config.worker_mode:
        # Defense in depth: a worker caller cannot widen its schema or smuggle
        # mutable parent state through a permissive LoopConfig.
        specs = [spec for spec in specs if spec.name in WRITABLE_WORKER_TOOLS]
        config = dataclasses.replace(
            config,
            allow_explore=False,
            image_config={},
            ask=None,
            free_memory=None,
            checkpoint=None,
            resume_checkpoint=None,
            worker_launcher=None,
            worker_merger=None,
        )
    # 有工具卻只給一輪 = 第一輪就是「最後一輪」，工具全程關閉、模型一次都碰不到。
    # 這幾乎一定是設定被夾壞了（舊版 ccb 的 `_cfg_int` 下限是 1，會把「0 = 不限」
    # 夾成 1），而症狀非常糟：模型**宣稱自己做了事，其實什麼都沒做**。
    # 寧可吵一句，也不要安靜地跑出一個假的成功。
    clamped = bool(specs) and config.max_iterations == 1
    if clamped:
        config = dataclasses.replace(config, max_iterations=2)
    turn_started = time.time()
    result = LoopResult(messages=[dict(message) for message in messages])
    # 濃縮筆記要知道這回合在問什麼——同一批工具輸出，為了不同的問題該留的重點不一樣
    current_question = next((content_text(m.get("content")) for m in reversed(messages)
                             if m.get("role") == "user"), "")
    restored = checkpoint_mod.restore_checkpoint(config.resume_checkpoint)
    question = restored.question if restored else current_question
    source_images = _latest_message_images(messages)
    contract = (restored.contract if restored else config.contract_override
                or completion.infer_contract(
                    question, (spec.name for spec in specs),
                    has_images=bool(source_images)))
    if restored and result.messages:
        # checkpoint 是 harness 自己驗過的 trusted state，放進 system 而不是偽造
        # user/tool 訊息；也不修改呼叫端傳入的原始 messages dict。
        first = dict(result.messages[0])
        first["content"] = (content_text(first.get("content")) + "\n\n"
                            + checkpoint_mod.summary(restored))
        result.messages[0] = first
    schema = openai_schema(specs) if specs else None
    ctx = ToolContext(workspace=workspace, bash_timeout=config.bash_timeout,
                      result_max_chars=config.result_max_chars,
                      should_stop=is_stopped,
                      todos=[dict(item) for item in restored.todos] if restored else [],
                      events=list(restored.events) if restored else [],
                      allowed_tools=frozenset(spec.name for spec in specs),
                      worker_launcher=(config.worker_launcher
                                       if callable(config.worker_launcher) else None),
                      worker_merger=(config.worker_merger
                                     if callable(config.worker_merger) else None),
                      worker_mode=bool(config.worker_mode))
    deadline = time.time() + config.turn_timeout
    explore_calls = 0
    ask_calls = 0
    used_chars = 0
    consecutive_errors = 0
    repeat_counter: dict[str, int] = {}
    total_in = total_out = 0
    retried_dropped = False
    # tail：最後一次模型呼叫吐出來的文字（還沒回填進 messages 的那一段）；
    # truncated：那一次是不是被 max_tokens 砍斷的。續寫要靠這兩個。
    tail = ""
    truncated = False
    forced_finish = False        # 已經逼過一次收尾了嗎（見牆鐘那段）
    corrected = False            # 「宣稱做過卻沒動手」只糾正一次（R-H26）
    completion_corrections = 0
    test_repair_attempts = restored.repair_attempts if restored else 0
    false_success_detected = False
    checkpoint_state = (dict(config.resume_checkpoint)
                        if isinstance(config.resume_checkpoint, dict) else None)
    checkpoint_error_noted = False

    def note(text: str) -> None:
        result.activities.append(text)
        try:
            emit("activity", text)
        except Exception:                       # noqa: BLE001 —— UI 出事不該拖垮回合
            pass

    def live_status(text: str) -> None:
        """暫態進度：前端覆寫同一行，不進 result.activities。"""
        try:
            emit("status", text)
        except Exception:                       # noqa: BLE001 —— UI 觀察不影響任務
            pass

    def publish_checkpoint(*, clear: bool = False) -> None:
        """Persist only trusted compact state; a UI/storage error cannot kill the turn."""
        nonlocal checkpoint_state, checkpoint_error_noted
        if config.checkpoint is None or not contract.is_action:
            return
        payload = None if clear else checkpoint_mod.build_checkpoint(
            question, contract, ctx.events, ctx.todos,
            repair_attempts=test_repair_attempts, previous=checkpoint_state)
        try:
            config.checkpoint(payload)
            checkpoint_state = payload
        except Exception as exc:  # noqa: BLE001
            if not checkpoint_error_noted:
                checkpoint_error_noted = True
                note(f"checkpoint 寫入失敗，這回合仍會繼續：{type(exc).__name__}：{exc}")

    if restored:
        note("已恢復上次未完成的 Qwen 任務："
             + "；".join(completion.missing_labels(
                 completion.missing_effects(contract, ctx.events))))
    elif config.resume_checkpoint is not None:
        note("收到的 checkpoint 格式無效，已忽略並當成新回合")
    publish_checkpoint()

    def mark_incomplete(unmet: tuple[str, ...], candidate: str = "") -> None:
        """所有收尾支線共用的最後防線；不讓熔斷或救援呼叫繞過契約。"""
        nonlocal false_success_detected
        labels = completion.missing_labels(unmet)
        if claims_action(candidate or result.text):
            false_success_detected = True
        # 這是 harness 的證據判定，不是另一個背景任務。把「驗證」和結果
        # 直接寫出來，避免 UI 上一行裸露的「Qwen 任務未完成」讓人不知道
        # 它在講模型、工具，還是算圖工作。
        reason = "完成驗證未通過（本回合不算成功）：" + "；".join(labels)
        result.ok = False
        if not result.error:
            result.error = reason
        elif reason not in result.error:
            result.error += "；" + reason
        result.text = ("我尚未完成這項任務：" + "；".join(labels)
                       + "。我沒有把未完成的工作標成成功。")

    # 全域 Thinking 可以留給規劃、說明與審查；需要實際效果的回合則直接進工具。
    # 這個策略讓舊專案即使把 qwen_enable_thinking 留在 true，也不會重現「分析
    # 286 秒但一次都沒動手」。收尾本來就依 R-H18 強制關閉。
    turn_sampling = dict(config.sampling)
    turn_kwargs = dict(turn_sampling.get("chat_template_kwargs") or {})
    action_thinking_overridden = contract.is_action and bool(
        turn_kwargs.get("enable_thinking"))
    if contract.is_action:
        turn_kwargs.pop("reasoning_effort", None)
        turn_kwargs["enable_thinking"] = False
        turn_sampling["chat_template_kwargs"] = turn_kwargs
    if action_thinking_overridden:
        note("偵測到需要實際執行的任務，這個回合已自動關閉持續 Thinking，"
             "改用工具效果與驗證結果推進")

    # 思考內容逐字送出去會洗版，所以緩衝到換行或約 100 字才吐一段。
    # 使用者要的是「看得到它在想什麼」，不是逐 token 的煙火。
    think_buffer: list[str] = []

    def flush_thinking(force: bool = False) -> None:
        text = "".join(think_buffer).strip()
        if not text:
            think_buffer.clear()
            return
        if force or "\n" in "".join(think_buffer) or len(text) >= 100:
            think_buffer.clear()
            for line in text.splitlines():
                line = line.strip()
                if line:
                    emit("activity", f"💭 {line}")

    def on_reasoning(piece: str) -> None:
        think_buffer.append(piece)
        flush_thinking()

    def final_sampling(continuation: bool = False) -> dict:
        """收尾呼叫的取樣參數：獨立的較大預算 + 強制關閉思考（R-H18）。

        工具輪只要吐一個 tool call，2048 綽綽有餘；收尾這一次要寫整篇結論，
        用同一個預算就會被腰斬。思考也一定要關——它跟答案共用同一個
        `max_tokens`，到了收尾階段該知道的都知道了，再想下去就是拿答案的
        額度去想事情。
        """
        sampling = dict(turn_sampling)
        sampling["max_tokens"] = max(int(config.final_max_tokens),
                                     int(sampling.get("max_tokens") or 0))
        kwargs = dict(sampling.get("chat_template_kwargs") or {})
        # reasoning_effort 只在思考開啟時才可以送，模板不認得就 raise_exception
        kwargs.pop("reasoning_effort", None)
        kwargs["enable_thinking"] = False
        sampling["chat_template_kwargs"] = kwargs
        if continuation:
            # 會走到續寫本來就代表模型沒能好好收尾，輕輕推開「逐字重複」很合理。
            # 只在續寫加：工具輪的 `<parameter=` 這種標記本來就重複出現，
            # 懲罰它等於破壞工具呼叫。
            sampling["repetition_penalty"] = limits.CONTINUATION_REPETITION_PENALTY
            sampling["repetition_context_size"] = limits.CONTINUATION_REPETITION_CONTEXT
        return sampling

    def call_model(with_tools: bool, sampling: dict | None = None) -> StreamResult:
        return client.stream(
            result.messages,
            tools=schema if (with_tools and schema) else None,
            sampling=turn_sampling if sampling is None else sampling,
            on_delta=lambda piece: emit("delta", piece),
            on_reasoning=on_reasoning if config.show_thinking else None,
        )

    def settle() -> None:
        """尾巴在鬼打牆就剪掉，並且不要再續寫。

        本機模型接不下去的時候會開始複製貼上同一句話（實際發生過：同一個片語
        連續重複七十幾次，整個畫面被灌滿）。**這種狀態下再叫它「接著寫」只會
        接出更多同一句**——所以偵測到就當作已經寫完了，這比多接兩次有用。
        """
        nonlocal truncated
        cleaned, repeats = limits.squash_repetition(result.text)
        if repeats > 1:
            note(f"回答結尾一直重複同一段話（{repeats} 次），已截掉重複的部分並停止接續")
            result.text = cleaned
            truncated = False

    def run_explore(task: str, focus: str) -> str:
        """派一個唯讀子代理去查一件事，只把它的筆記帶回來（R-H22）。

        重點在「只有筆記回來」：子代理讀了幾萬字，主迴圈的上下文只多一段。
        角色與工具集取自 claw-code 的 `allowed_tools_for_subagent("Explore")`
        （read_file / glob / grep），權限一律降到 read-only、網路一律關掉——
        子代理是上層模型自己叫出來的，不該比叫它的人有更大的權力。
        """
        nonlocal explore_calls, total_in, total_out
        if explore_calls >= limits.EXPLORE_MAX_CALLS:
            return (f"錯誤：這個回合已經派過 {explore_calls} 次探索子代理，"
                    f"請用手上的筆記回答，或用 read_file / search_text 自己查。")
        explore_calls += 1
        sub_workspace = Workspace(workspace.root, permission="read-only",
                                  allow_network=False,
                                  extra_roots=list(workspace.extra_roots))
        sub_specs = available_tools(sub_workspace, list(limits.EXPLORE_TOOLS))
        try:
            system = prompt_mod.build_system_prompt(
                sub_workspace.root, permission=sub_workspace.permission,
                allow_network=False,
                tool_names=[spec.name for spec in sub_specs],
                extra=prompt_mod.EXPLORE_ROLE,
                # 子代理只負責找事實，專案記憶對它多半是雜訊，卻要佔掉上下文
                include_memory=False,
                extra_roots=sub_workspace.extra_roots)
        except OSError as exc:
            return f"錯誤：無法啟動探索子代理（{exc}）。請自己用 search_text 查。"
        question = task + (f"\n\n（從這裡開始找：{focus}）" if focus else "")
        sub_config = LoopConfig(
            max_iterations=config.explore_iterations,
            # 子代理不可以活得比上層久，但至少給它一點時間別一開始就逾時
            turn_timeout=max(10.0, deadline - time.time()),
            tool_budget_chars=limits.EXPLORE_TOOL_BUDGET_CHARS,
            result_max_chars=config.result_max_chars,
            bash_timeout=config.bash_timeout,
            sampling=dict(config.sampling),
            # 子代理的思考不轉發：它一輪就幾十段，會把主回覆整個淹掉
            show_thinking=False,
            context_budget_chars=limits.EXPLORE_CONTEXT_BUDGET_CHARS,
            final_max_tokens=config.final_max_tokens,
            compact_notes=config.compact_notes,
            allow_explore=False,
            explore_iterations=config.explore_iterations,
            # 子代理不問使用者：它是模型自己叫出來的，不該替使用者製造打斷
            ask=None,
        )

        def sub_emit(kind: str, payload) -> None:
            # 只轉發活動，**不轉發 delta**——子代理的草稿不是給使用者看的答案，
            # 混進去會變成主回覆裡憑空多出一段別人的話。
            if kind == "activity":
                emit("activity", f"探索：{payload}")

        outcome = run_agent_loop(
            client, sub_workspace,
            [{"role": "system", "content": system},
             {"role": "user", "content": question}],
            sub_specs, sub_config, sub_emit, is_stopped)
        total_in += int(outcome.usage.get("input", 0) or 0)
        total_out += int(outcome.usage.get("output", 0) or 0)
        if not outcome.ok:
            return (f"探索子代理沒有完成：{outcome.error}。"
                    f"請改用 read_file / search_text 自己查。")
        text = outcome.text.strip()
        if not text:
            return ("探索子代理沒有查到可以回報的東西。"
                    "請換一個更具體的問題，或自己用 search_text 查。")
        return limits.clip(text, limits.EXPLORE_RESULT_MAX_CHARS)

    def run_ask(question: str, options: str) -> str:
        """問使用者並**擋住**直到有答案（R-H25）。

        沒有這條路的時候，模型缺一個只有使用者知道的資訊也只能先亂做一通、
        回合結束才在結論裡問——實際發生過：12 輪 PIL 實驗之後才問「要改成哪個字」。
        """
        nonlocal ask_calls
        if config.ask is None:
            return ("錯誤：這個回合沒辦法問使用者。請用現有資訊做判斷，"
                    "並在回答裡說明你假設了什麼。")
        if ask_calls >= limits.ASK_MAX_PER_TURN:
            return (f"錯誤：這個回合已經問過 {ask_calls} 次了。"
                    f"剩下的請自己判斷，並在回答裡說明你的假設。")
        ask_calls += 1
        picks = [o.strip() for o in (options or "").split("|") if o.strip()]
        # 問題本文由前端的提問卡片顯示，這裡只留一個「在等」的記號——
        # 整段問題貼進活動列會跟卡片重複，而且會被截斷成半句
        note("等你回答…")
        try:
            answer = config.ask(question, picks[:limits.ASK_MAX_OPTIONS],
                                config.ask_timeout)
        except Exception as exc:            # noqa: BLE001 —— 前端出事不該拖垮回合
            return f"錯誤：問不到使用者（{exc}）。請自己判斷並說明假設。"
        live_status("已收到使用者回答，繼續執行…")
        return f"使用者回答：{answer}"

    def run_image(prompt: str, text_mode: str, edit_source: str,
                  mask_image_index: str) -> str:
        """本機生圖／改圖。生完直接發 image 事件，UI 就會把圖顯示出來。

        **回合中途也會先放掉 LLM 的權重**（`config.free_memory`）。以前這裡不敢
        動，因為當時的做法是殺掉整個 server，回合當場就死。改用 mlx_vlm 的
        `/unload` 之後就安全了：server 還活著，下一次對話請求自己重載。

        仍要做的理由是兩顆 MLX 疊在一起會競爭記憶體頻寬；但後續乾淨重跑已更正
        根因：1328×1328 的 30-step 改圖本身就需 2063 秒，不是 swap 單獨造成。
        預設的 8-step Lightning 實測為 451 秒；放掉 LLM 可避免再疊加額外成本。
        """
        if not config.image_config:
            return ("錯誤：這個專案沒有設定本機生圖。請告訴使用者去設定 "
                    "image_root，或改用 /codex 的 imagegen。")
        mode = {"true": True, "false": False}.get(str(text_mode).strip().lower())
        raw_edit = str(edit_source).strip().lower()
        use_source = (raw_edit in ("true", "1", "yes", "y", "是", "on")
                      if raw_edit else bool(source_images))
        raw_mask_index = str(mask_image_index).strip()
        mask_path: Path | None = None
        fill_source: Path | None = None
        if raw_mask_index:
            if raw_edit in ("false", "0", "no", "n", "否", "off"):
                return "錯誤：mask_image_index 與 edit_source=false 互相矛盾。"
            try:
                selected = int(raw_mask_index)
            except ValueError:
                return "錯誤：mask_image_index 必須是從 1 開始的附圖編號。"
            if selected < 1 or selected > len(source_images):
                return (f"錯誤：mask_image_index={selected} 超出範圍；"
                        f"這回合共有 {len(source_images)} 張附圖。")
            remaining = [path for index, path in enumerate(source_images, 1)
                         if index != selected]
            if len(source_images) != 2 or len(remaining) != 1:
                return ("錯誤：遮罩重繪必須剛好附兩張圖：一張原圖、一張遮罩，"
                        "再用 mask_image_index 指定遮罩。")
            mask_path = source_images[selected - 1]
            fill_source = remaining[0]
            use_source = True
        if use_source and not source_images:
            return ("錯誤：要求改圖，但這個回合沒有附上可用原圖。"
                    "請告訴使用者把圖片拖進訊息後重試。")

        use_fill = mask_path is not None and fill_source is not None
        verb = "遮罩重繪" if use_fill else ("編輯" if use_source else "生成")
        last_notice: tuple | None = None
        last_preview_seq = 0

        def job_update(snapshot: imagejobs.ImageJobSnapshot) -> None:
            nonlocal last_notice, last_preview_seq
            # 結構化 progress 每約 15 秒會更新 elapsed。把時間桶納入簽章，
            # 即使同一步算很久，畫面也會持續顯示「行程仍在回報」。
            signature = (snapshot.state, snapshot.queue_position, snapshot.step,
                         snapshot.total, snapshot.preview_seq,
                         snapshot.cancel_requested, int(snapshot.elapsed // 5))
            if signature == last_notice:
                return
            last_notice = signature
            if snapshot.state == imagejobs.QUEUED:
                live_status(f"圖片工作 {snapshot.id} 已排隊（前方 "
                            f"{max(0, (snapshot.queue_position or 1) - 1)} 個）")
            elif snapshot.state == imagejobs.RUNNING:
                if snapshot.cancel_requested:
                    live_status(f"圖片工作 {snapshot.id} 正在停止並清理子行程…")
                elif snapshot.step is not None and snapshot.total:
                    live_status(f"圖片工作 {snapshot.id}："
                                f"{snapshot.step}/{snapshot.total} 步")
                elif snapshot.started_at:
                    live_status(f"圖片工作 {snapshot.id} 開始{verb}，"
                                "模型載入／第 1 步可能會比較久")
                if snapshot.preview_seq > last_preview_seq \
                        and snapshot.preview_step is not None:
                    last_preview_seq = snapshot.preview_seq
                    suffix = (f"/{snapshot.preview_total}"
                              if snapshot.preview_total else "")
                    live_status(f"圖片工作 {snapshot.id}：逐步預覽 "
                                f"{snapshot.preview_step}{suffix} 已更新")
                    if snapshot.preview_path:
                        emit("image_preview", {
                            "path": snapshot.preview_path,
                            "job_id": snapshot.id,
                            "seq": snapshot.preview_seq,
                            "step": snapshot.preview_step,
                            "total": snapshot.preview_total,
                        })

        def image_activity(text: str) -> None:
            value = str(text)
            # imagegen 的 15 秒心跳只是 liveness；開始模式、放掉 LLM
            # 與完成時間才是值得保留的永久事件。
            if value.startswith(("生圖中…", "改圖中…", "遮罩改圖中…")):
                live_status(value)
            else:
                note(value)

        def runner(cancel_event, progress):
            stopped = lambda: is_stopped() or cancel_event.is_set()
            preview = getattr(progress, "preview", None)
            if use_fill:
                return imagegen.fill(
                    config.image_config, prompt, fill_source, mask_path,
                    on_activity=image_activity, on_progress=progress,
                    on_preview=preview, should_stop=stopped,
                    free_memory=config.free_memory)
            if use_source:
                return imagegen.edit(
                    config.image_config, prompt, source_images,
                    on_activity=image_activity, on_progress=progress,
                    on_preview=preview,
                    should_stop=stopped, free_memory=config.free_memory)
            return imagegen.generate(
                config.image_config, prompt, text_mode=mode,
                on_activity=image_activity, on_progress=progress, on_preview=preview,
                should_stop=stopped, free_memory=config.free_memory)

        manager = imagejobs.default_manager()
        note("本機遮罩改圖工作準備中——Qwen Image Edit 會在每個去噪步驟套用遮罩"
             if use_fill else
             ("本機改圖工作準備中——原圖會交給 Qwen-Image-Edit"
              if use_source else "本機生圖工作準備中——將由 serial FIFO 執行"))
        try:
            submitted = manager.submit(
                mode="fill" if use_fill else ("edit" if use_source else "generate"),
                prompt=prompt,
                source_count=1 if use_fill else (len(source_images) if use_source else 0),
                runner=runner, on_update=job_update)
        except Exception as exc:  # noqa: BLE001 — scheduler boundary
            return f"錯誤：無法建立圖片工作：{exc}"
        note(f"圖片工作編號：{submitted.id}")
        snapshot = submitted
        while snapshot.state not in imagejobs.TERMINAL_STATES:
            if is_stopped():
                manager.cancel(submitted.id)
            current = manager.wait(submitted.id, timeout=0.5)
            if current is None:
                return f"錯誤：圖片工作 {submitted.id} 已從管理器消失"
            snapshot = current

        if snapshot.state != imagejobs.SUCCEEDED or not snapshot.output:
            return f"錯誤：{snapshot.error or f'圖片工作 {snapshot.state}'}"
        path = Path(snapshot.output)
        try:
            exists = path.is_file()
        except OSError:
            exists = False
        if not exists:
            return f"錯誤：圖片後端回傳了路徑，但輸出檔不存在：{path}"
        ctx.set_event_details(artifact=str(path))
        emit("image", str(path))
        return (f"已{verb}並顯示給使用者：{path.name}。"
                f"**使用者已經看到這張圖了**，不要再用文字描述它畫了什麼，"
                f"直接問他要不要調整就好。")

    if config.allow_explore:
        ctx.explore = run_explore
    if config.image_config:
        ctx.image = run_image
    if config.ask is not None:
        ctx.ask = run_ask

    def summarise_cleared(chunks: list[str]) -> str:
        """把要被清掉的工具結果濃縮成一段筆記（R-H21）。

        只清不留的代價是「材料在半路消失」——回合尾巴要作答時它手上什麼都沒有，
        只好湊字數。做法取自 claurst 的 autoCompact：用一次**不帶工具**的呼叫
        把內容換成摘要，而不是直接丟掉。
        """
        material = limits.clip("\n\n---\n\n".join(c for c in chunks if c),
                               limits.SUMMARY_INPUT_MAX_CHARS)
        if not material.strip():
            return ""
        sampling = dict(config.sampling)
        sampling.update({"max_tokens": limits.SUMMARY_MAX_TOKENS,
                         "temperature": 0.3,
                         "chat_template_kwargs": {"enable_thinking": False}})
        try:
            out = client.stream(
                [{"role": "system", "content": prompt_mod.COMPACT_PREAMBLE},
                 {"role": "user", "content": prompt_mod.build_compact_request(
                     question, material, limits.NOTE_MAX_CHARS)}],
                tools=None, sampling=sampling)
        except ClientError:
            return ""
        return limits.clip(out.text.strip(), limits.NOTE_MAX_CHARS)

    if clamped:
        note("輪數上限被設成 1，模型連一次工具都用不了——已當成 2 處理。"
             "要不限輪數請設 0，並確認 ccb 是重開過的（舊版會把 0 夾成 1）")

    def compact_if_needed() -> None:
        dropped = microcompact(result.messages, config.context_budget_chars,
                               summarize=summarise_cleared if config.compact_notes
                               else None)
        if dropped:
            note(f"上下文超過 {config.context_budget_chars // 1000}K 字元，"
                 + (f"已把 {dropped} 則較早的工具結果濃縮成筆記"
                    if config.compact_notes else
                    f"已清除 {dropped} 則較早的工具結果內容"))

    iteration = 0
    while True:
        if is_stopped():
            result.ok, result.error = False, "已由使用者停止"
            break
        # 時間到了要**先給一次收尾機會**，給過了還在跑才硬停。
        # 沒有輪數上限之後（max_iterations = 0），牆鐘就是唯一會主動叫停的東西，
        # 它必須做原本「最後一輪」做的事，否則長回合只會拿到一行「提前結束」。
        overtime = time.time() > deadline
        if overtime and forced_finish:
            note(f"回合已達時間上限 {int(config.turn_timeout)} 秒，停止")
            result.text += _forced_note("時間上限")
            break

        # 送出前先看上下文有沒有超標。每輪都重送整串訊息，不清理的話
        # token 與記憶體都是 O(n²)——使用者實測跑到 171.5k input tokens。
        compact_if_needed()

        iteration += 1
        result.iterations = iteration
        # max_iterations <= 0 代表不限輪數（兩份參考實作的主迴圈都是這樣）。
        # 真正的煞車是牆鐘、工具額度與使用者的停止鍵，輪數只是最粗的那一道。
        capped = config.max_iterations > 0
        last_round = overtime or (capped and iteration >= config.max_iterations)
        if last_round:
            forced_finish = True
            note("已達時間上限，關閉工具要求給出結論" if overtime else
                 f"已達第 {config.max_iterations} 輪上限，關閉工具要求給出結論")

        try:
            # 最後一輪關掉工具：模型沒有工具可選，只能給出最終答案
            stream = call_model(with_tools=not last_round,
                                sampling=final_sampling() if last_round else None)
        except ClientError as exc:
            result.ok = False
            result.error = str(exc)
            break

        flush_thinking(force=True)
        total_in += int(stream.usage.get("input", 0) or 0)
        total_out += int(stream.usage.get("output", 0) or 0)
        result.finish_reason = stream.finish_reason

        if not stream.tool_calls:
            if stream.dropped_tool_calls and not retried_dropped and not last_round:
                # mlx 判定有 tool call 卻解析失敗（格式寫壞），給模型一次重來的機會
                retried_dropped = True
                note("模型的工具呼叫格式有誤（已被推論層丟棄），重試一次")
                iteration -= 1
                continue
            # 任務完成契約看的是「必要效果有沒有真的發生」，不是只看曾經叫過幾個
            # 工具。read_file 之後直接說修好了，現在也繞不過這一層。
            unmet = completion.missing_effects(contract, ctx.events)
            if unmet:
                labels = completion.missing_labels(unmet)
                if claims_action(stream.text):
                    false_success_detected = True
                only_tests = set(unmet) == {"tests"}
                mutation_seq = max((event.sequence for event in ctx.events
                                    if event.ok and event.tool in
                                    completion.MUTATION_TOOLS
                                    and event.changed is not False), default=0)
                failed_test = any(
                    event.tool in ("run_tests", "run_bash")
                    and event.sequence > mutation_seq
                    and (event.timed_out or event.returncode not in (None, 0))
                    for event in ctx.events)
                is_test_repair = only_tests and failed_test
                allowance = (limits.MAX_TEST_REPAIR_CORRECTIONS
                             if is_test_repair else 1)
                used = (test_repair_attempts if is_test_repair
                        else completion_corrections)
                if used < allowance and not last_round:
                    if is_test_repair:
                        test_repair_attempts += 1
                    else:
                        completion_corrections += 1
                    phase = completion.derive_phase(contract, ctx.events).value
                    note((f"測試驗證未通過，進入有限回修 "
                          f"{test_repair_attempts}/{allowance}："
                          if is_test_repair else
                          "任務尚未完成，阻止提前回答：") + "；".join(labels))
                    publish_checkpoint()
                    result.messages.append(_assistant_message(stream.text, []))
                    result.messages.append({
                        "role": "tool", "name": "system", "content": (
                            f"錯誤：你正要結束，但完成契約尚未滿足。"
                            f"目前階段是 {phase}；尚缺：{'；'.join(labels)}。\n"
                            "請立刻執行缺少的動作：修改請用 apply_patch/edit_file/"
                            "write_file；已建立 worker bundle 時要用 "
                            "merge_worker_patches 真正發布；測試優先用 "
                            "run_tests 並確認退出碼是 0；"
                            "圖片任務請真的呼叫 "
                            "generate_image；網頁研究要先 web_search 再用 "
                            "read_webpage 讀真實來源；下載要用 download_file 並確認"
                            "檔案存在。完成後再根據真實結果回答。"
                        )})
                    continue
                mark_incomplete(unmet, stream.text)
                break
            # 宣稱做過、卻一次工具都沒呼叫 → 那句話一定是編的（R-H26）。
            # 這不是語意判斷，是**事實查核**：工具呼叫次數是 0 就是 0。
            if (specs and result.tool_calls == 0 and not corrected
                    and not last_round and claims_action(stream.text)):
                corrected = True
                false_success_detected = True
                note("它說做完了，但這個回合一次工具都沒呼叫——要求它動手或說實話")
                result.messages.append(_assistant_message(stream.text, []))
                result.messages.append({"role": "tool", "name": "system", "content": (
                    "錯誤：你剛才說你做了那件事，但**這個回合你一次工具都沒有呼叫**，"
                    "所以實際上什麼都沒發生——檔案沒變、圖沒生、指令沒跑。\n"
                    "現在只有兩條路，選一條：\n"
                    "1. 真的做得到 → **立刻呼叫對應的工具**去做。\n"
                    "2. 做不到 → 老實說你沒有做到、為什麼、以及你需要什麼才做得到。\n"
                    "**不要再說一次「改好了」。**")})
                continue        # 這一段不收進 result.text，它是假的
            result.text += stream.text
            tail, truncated = stream.text, stream.finish_reason == "length"
            if last_round and stream.text:
                pass                            # 正常收尾
            break

        if last_round:
            # 已經沒給工具了它還在吐工具語法（前面十幾輪都在做這件事，慣性很強）。
            # 保底解析會把標記剝掉，剩下的往往是空字串——不能當成答案收下。
            result.text += stream.text
            tail, truncated = stream.text, stream.finish_reason == "length"
            note("最後一輪仍輸出工具語法，改為明確要求純文字回答")
            break

        calls = stream.tool_calls[:MAX_CALLS_PER_ITERATION]
        if len(stream.tool_calls) > MAX_CALLS_PER_ITERATION:
            note(f"這一輪收到 {len(stream.tool_calls)} 個工具呼叫，"
                 f"只執行前 {MAX_CALLS_PER_ITERATION} 個")
        if stream.text.strip():
            result.text += stream.text          # 呼叫工具前的說明文字也留給使用者

        result.messages.append(_assistant_message(stream.text, calls))

        round_errors = 0
        for call in calls:
            result.tool_calls += 1
            key = _args_key(call)
            repeat_counter[key] = repeat_counter.get(key, 0) + 1

            if used_chars >= config.tool_budget_chars:
                output, failed = (
                    "錯誤：本回合的工具輸出額度已用完，請直接根據目前已知的資訊回答使用者。",
                    True)
                note("工具輸出額度用盡，停止執行更多工具")
            elif repeat_counter[key] > limits.MAX_REPEATED_CALLS:
                output, failed = (
                    f"錯誤：{call.name} 已用完全相同的參數呼叫 "
                    f"{repeat_counter[key] - 1} 次，結果不會改變。"
                    f"請換個做法，或直接用已有的資訊回答。", True)
                note(f"擋下重複呼叫：{call.name}")
            else:
                spec_summary = _summarise(specs, call)
                note(spec_summary)
                output, failed = execute(ctx, call.name, call.arguments)
                used_chars += len(output)
                publish_checkpoint()

            round_errors += 1 if failed else 0
            result.messages.append({
                "role": "tool", "name": call.name,
                "tool_call_id": call.id, "content": output,
            })

        consecutive_errors = consecutive_errors + 1 if round_errors == len(calls) else 0
        if consecutive_errors >= limits.MAX_CONSECUTIVE_TOOL_ERRORS:
            note(f"連續 {consecutive_errors} 輪工具全部失敗，停止嘗試")
            result.messages.append({
                "role": "tool", "name": "system",
                "content": ("錯誤：連續多輪工具呼叫都失敗，工具層已停用。"
                            "請用目前已知的資訊回答使用者，並說明哪一步卡住了。"),
            })
            try:
                final = call_model(with_tools=False, sampling=final_sampling())
                result.text += final.text
                tail, truncated = final.text, final.finish_reason == "length"
                result.finish_reason = final.finish_reason
                total_in += int(final.usage.get("input", 0) or 0)
                total_out += int(final.usage.get("output", 0) or 0)
            except ClientError as exc:
                result.ok, result.error = False, str(exc)
            break

        # 代理狀態列：附在最後一則工具結果尾巴（不可另開 user 訊息，見 prompt.py）
        status = prompt_mod.build_status_bar(
            iteration=iteration, max_iterations=config.max_iterations,
            tool_calls=result.tool_calls, used_chars=used_chars,
            budget_chars=config.tool_budget_chars,
            consecutive_errors=consecutive_errors,
            todos=render_todos(ctx.todos),
            seconds_left=int(deadline - time.time()),
            phase=completion.derive_phase(contract, ctx.events).value,
            missing=completion.missing_labels(
                completion.missing_effects(contract, ctx.events)))
        result.messages[-1]["content"] += "\n\n" + status

    # 跑了一堆工具卻一個字都沒回——對使用者來說等同「什麼都沒發生」。
    # 給最後一次明確的機會：不給工具、直接叫它用手上的資訊作答。
    if (result.ok and not is_stopped() and not result.text.strip()
            and result.tool_calls):
        note("尚未產生回答，最後再要求一次純文字結論")
        result.messages.append({
            "role": "tool", "name": "system",
            "content": ("錯誤：工具階段已結束，但你還沒有回答使用者。"
                        "**現在只能輸出純文字**——不要再寫任何 <tool_call> 或 "
                        "<function=...> 語法。請用你目前已經讀到的資訊，"
                        "直接用繁體中文回答最初的問題。"),
        })
        try:
            rescue = call_model(with_tools=False, sampling=final_sampling())
            total_in += int(rescue.usage.get("input", 0) or 0)
            total_out += int(rescue.usage.get("output", 0) or 0)
            result.text = rescue.text
            tail, truncated = rescue.text, rescue.finish_reason == "length"
            result.finish_reason = rescue.finish_reason
        except ClientError as exc:
            result.ok, result.error = False, str(exc)

    # 續寫：finish_reason == "length" 是「被砍斷」不是「寫完了」。只印一行
    # 「已達上限」等於把半句話丟給使用者；而且工具結果不會留到下一回合
    # （history 只帶 user/assistant），叫使用者「再問一次」等於整批檔案重讀。
    # **刻意不看 `deadline`**：回合牆鐘是拿來停掉「探索停不下來」的，不是拿來
    # 放棄一段已經寫了一半的答案。而截斷本來就發生在跑很久的回合尾巴——用回合
    # 上限擋續寫，等於專挑最需要它的時候不做（實際發生過：23 次工具、11 輪之後
    # 被砍斷，續寫因為超過 900 秒而整個跳過，使用者只拿到半句話）。
    # 續寫的成本上限由 MAX_CONTINUATIONS 管，最多兩次呼叫，夠有界了。
    settle()
    while (truncated and result.ok and not is_stopped()
           and result.continuations < limits.MAX_CONTINUATIONS):
        result.continuations += 1
        note(f"回答被長度上限截斷，自動接續第 {result.continuations} 段")
        # 被砍斷的那一段還沒回填過，先補進去；接續指示走 role="tool"，
        # 理由同 R-H5 理由 B（假的 user 訊息會切斷 Qwen3 的多步推理）。
        result.messages.append({"role": "assistant", "content": tail})
        result.messages.append({
            "role": "tool", "name": "system",
            "content": ("錯誤：你上一段回答還沒寫完就達到長度上限被截斷了。"
                        "請**直接接著寫下去**——不要重新開頭、不要重複已經"
                        "寫過的內容、不要為此道歉，也不要再呼叫任何工具。"),
        })
        compact_if_needed()
        try:
            more = call_model(with_tools=False,
                              sampling=final_sampling(continuation=True))
        except ClientError as exc:
            result.ok, result.error = False, str(exc)
            break
        total_in += int(more.usage.get("input", 0) or 0)
        total_out += int(more.usage.get("output", 0) or 0)
        # 模型看到的是一則「已經結束」的 assistant 訊息，很容易從那句話的開頭
        # 再打一次；重疊的部分要切掉，不然接出來的東西會有一段是重複的。
        added = limits.strip_overlap(result.text, more.text)
        result.text += added
        tail, truncated = added, more.finish_reason == "length"
        result.finish_reason = more.finish_reason
        settle()

    result.events = list(ctx.events)
    result.todos = [dict(item) for item in ctx.todos]
    result.todos_complete = all(
        item.get("status") == "completed" for item in result.todos
    )
    if config.worker_mode and not result.todos_complete:
        false_success_detected = false_success_detected or claims_action(result.text)
        result.ok = False
        unfinished = sum(1 for item in result.todos
                         if item.get("status") != "completed")
        reason = f"worker 尚有 {unfinished} 個 todo 未完成"
        result.error = reason if not result.error else result.error + "；" + reason
        result.text = ("這個 worker 沒有完成指派工作："
                       f"尚有 {unfinished} 個 todo 未完成。")

    # 部分支線（連續工具錯誤熔斷、最後一輪仍吐工具語法、牆鐘硬停）會直接
    # 跳到純文字收尾；無論從哪條路離開，都必須再用同一份效果日誌查一次。
    final_unmet = completion.missing_effects(contract, ctx.events)
    if final_unmet:
        mark_incomplete(final_unmet, result.text)
    if contract.require_web_source or ctx.sources:
        # Qwen 常會回答完整卻漏掉連結。footer 只接受 handler 登記的已讀來源，
        # 不會把搜尋候選或模型自己編出的 URL 擢升成 citation；來源完全沒讀成
        # 時也會把正文裡的幻覺 HTTPS URL 拿掉。
        result.text = completion.append_source_footer(result.text, ctx.sources)

    if total_in or total_out:
        result.usage = {"input": total_in, "output": total_out, "cost": 0.0}
    result.phase = completion.derive_phase(contract, ctx.events).value
    result.completion = completion.build_metrics(
        contract, ctx.events, elapsed_seconds=time.time() - turn_started,
        model_rounds=result.iterations, tool_calls=result.tool_calls,
        input_tokens=total_in, output_tokens=total_out,
        false_success_detected=false_success_detected,
        outcome_ok=result.ok, tool_pack=config.tool_pack,
        repair_attempts=test_repair_attempts, resumed=bool(restored))
    if contract.is_action:
        publish_checkpoint(clear=bool(result.completion["task_completed"]))
    if result.tool_calls:
        note(f"本回合共呼叫工具 {result.tool_calls} 次、模型 {result.iterations} 輪")
    return result


def _forced_note(reason: str) -> str:
    return (f"\n\n（本回合因{reason}提前結束，上面是目前已完成的部分。"
            f"需要的話請再問一次，我會接著做。）")


def _summarise(specs: list[ToolSpec], call: ToolCall) -> str:
    for spec in specs:
        if spec.name == call.name:
            try:
                return spec.summary(call.arguments)
            except Exception:                   # noqa: BLE001
                break
    return call.name
