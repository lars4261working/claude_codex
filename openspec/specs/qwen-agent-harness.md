# 規格：Agentic 迴圈與收斂（`ccb/agent/loop.py`、`client.py`）

`Agent = Model + Harness`。這份規格描述 Harness 的四件事：約束、驗證、糾正、收斂。

本機 27B 模型的主要失敗模式是**停不下來**，不是想不出來。所以以下規則的重心全在收斂。

---

## R-H1 · 一個回合 = 一個有界的迴圈

`run_agent_loop()` 每一輪：呼叫模型 → 若無 tool_calls 則結束 → 否則執行工具 → 回填 → 下一輪。

四道硬界線，任一觸發即收尾：

| 界線 | 預設 | config |
|---|---|---|
| 最大輪數 | 12 | `qwen_max_iterations`（上限 40） |
| 牆鐘逾時 | 900 秒 | `qwen_turn_timeout` |
| 工具輸出總預算 | 120,000 字元 | `qwen_tool_budget_chars` |
| 單輪最多執行幾個呼叫 | 4（`MAX_CALLS_PER_ITERATION`） | 不可調 |

## R-H2 · 最後一輪必須關掉工具

`iteration >= max_iterations` 時，`client.stream()` 不帶 `tools` 欄位。

**理由**：與其在上限時回「已達上限」把使用者晾著，不如讓模型在沒有工具可選的情況下，
用手上的資訊給出最終答案。這是「強制收斂」而不是「強制中止」。

這一次呼叫的取樣參數與工具輪不同，見 **R-H18**。

## R-H3 · 重複呼叫要擋

`(工具名, 參數)` 序列化後計數，超過 `MAX_REPEATED_CALLS`（3）就不執行，
回一則說明「已用相同參數呼叫 N 次，結果不會改變，請換個做法或直接回答」的錯誤給模型。

## R-H4 · 連續失敗要熔斷

某一輪的工具**全部**失敗 → `consecutive_errors += 1`；有任何一個成功 → 歸零。
達到 `MAX_CONSECUTIVE_TOOL_ERRORS`（3）時：停止工具層，補一則 system 性質的工具訊息說明情況，
再呼叫模型一次（不帶工具）取得最終回答。

**理由**：3 這個閾值來自 Claude Code 的實務值（見 claurst 規格 `AUTOCOMPACT` 附近的
`MAX_CONSECUTIVE_FAILURES`）。

## R-H5 · 回填格式（不可更動）

```python
# assistant：arguments 必須是 JSON 「字串」（OpenAI 標準），不是 dict
{"role": "assistant", "content": "…",
 "tool_calls": [{"type": "function", "id": "…",
                 "function": {"name": "…", "arguments": "{\"path\": \"a.txt\"}"}}]}
# 工具結果：role 必須是 "tool"
{"role": "tool", "name": "…", "tool_call_id": "…", "content": "…"}
```

**理由 A（arguments 必須是 JSON 字串）**：這裡有兩層，各要不同型別，很容易搞混：

```
HTTP 請求  ──字串──▶  mlx_lm server.py:146-150 自己 json.loads()
                             │
                             └──dict──▶  Qwen3 chat template 的
                                         `tool_call.arguments|items`
```

模板確實需要 dict，但**轉換是 mlx_lm 負責的**。直接送 dict 會讓它的 `json.loads(dict)`
拋 TypeError，server 回 HTTP 404 帶
`{"error": "the JSON object must be str, bytes or bytearray, not dict"}`。

> **這個坑實際踩過一次。** 當時用 `tokenizer.apply_chat_template()` 驗協定，
> 驗的是**轉換之後**那一層，所以驗過了也沒發現；直到用真權重跑端到端才炸出來。
> 教訓：驗協定要驗**進入點**（HTTP body），不是驗中間層。
> 為了讓它不再只有真模型才測得出來，`tests/test_agent_loop.py` 的假 server
> 也複製了 mlx_lm 這層 `json.loads()`，並把送上線的原始 body 記在 `raw_requests`、
> 轉換後的記在 `requests`，兩層型別各自被測試鎖住。

**理由 B（role 必須是 tool）**：見 `project.md` 實測 4。標成 `user` 會清掉模型先前的思考內容。

## R-H6 · 代理狀態列附在最後一則工具結果尾巴

每輪工具執行完，把 `prompt.build_status_bar()` 的輸出 append 到**最後一則 tool 訊息**的 content。
內容含：第幾/共幾輪、已呼叫幾次工具、工具輸出用量百分比、連續錯誤次數，以及一句對應當下狀態的提醒。

**理由 A**：教材 ch2 實測「Agent 狀態列」對小模型 CP 值最高——把「還剩多少額度」這種隱式狀態
變成模型看得見的文字，可以顯著降低「無視約束繼續呼叫」的行為，思考量也大幅下降。

**理由 B（為什麼不另開一則 user 訊息）**：同 R-H5 理由 B。插一則假 user 訊息會被 Qwen3 的
`multi_step_tool` 判定為新的使用者輪次，切斷多步推理。

**理由 C（為什麼是 append 而不是改寫）**：只往最新的訊息尾巴加，前綴不變，prompt cache 才不會失效。

## R-H7 · tool_call 有兩條解析路徑，兩條都要維護

1. **原生**：請求帶 `tools`，讀 `choices[0].delta.tool_calls`（mlx_lm 已解析好，完整物件）
2. **保底**：原生路徑沒東西時，用 `client.parse_tool_calls_from_text()` 自己從文字撈，
   同時支援 XML（`<function=名><parameter=名>值</parameter></function>`）與
   JSON（`{"name":…,"arguments":{…}}`）兩種寫法；撈到後要把 `<tool_call>` 標記從
   回給使用者的文字裡清掉。

**理由**：mlx_lm 解析失敗會靜默丟掉 tool call。保底路徑也讓「換一個推論後端／換一個模型」
不會整組壞掉。

## R-H8 · 被丟掉的 tool_call 給一次重試機會

`finish_reason == "tool_calls"` 但兩條路徑都沒撈到呼叫 → 判定為模型格式寫壞被推論層丟棄，
**整個回合只重試一次**（`retried_dropped` 旗標），並發一則 activity 讓使用者看得到。

## R-H9 · 停止要能在任何時點生效

`QwenBackend.stop()` → `MlxClient.close()` 關掉進行中的 HTTP 串流連線；
迴圈每輪開頭也檢查 `is_stopped()`。**不關閉 mlx_lm server 本身**——模型權重要留著給下一回合，
不然每次停止都要重新載入 52 GB。

## R-H10 · 過程要即時透明

工具呼叫、被擋下的重複呼叫、額度用盡、熔斷、格式重試，全部透過 `emit("activity", …)`
送給前端（網頁與終端都已支援 `activity` 事件，顯示成 `⚙ …`）。
使用者必須看得到模型在動什麼檔案。


## R-H11 · 讓使用者看得到模型在想什麼

連跑十幾個工具卻一個字都不說，對使用者來說跟當機沒兩樣（實際回報：
「這是還有在跑嗎」）。兩條互補的路徑：

**A. 呼叫工具前的一句話（永遠有效，成本近零）**
系統提示詞明確要求：呼叫工具前先用一句話說明要找什麼、為什麼。
這段文字走一般的 `delta` 事件，本來就會即時串到畫面上。

**B. 思考模式（要打開才有）**
Qwen3.8 的 tokenizer `has_thinking=True`，模板用 `<think>…</think>` 包住，
mlx_lm 的產生器有獨立的 `reasoning` 狀態，會把它放進 `choices[0].delta.reasoning`。
`client.py` 一直有接（`on_reasoning`），只是 `loop.py` 以前沒把它傳出去。

現在 `loop` 會把 reasoning 以 `activity` 事件送出，前綴 `💭`。
**逐 token 送會洗版**，所以緩衝到換行或約 100 字才吐一段，
每次模型呼叫結束再強制清空緩衝（最後一段沒有換行也要吐出來）。

設定：
| key | 預設 | 說明 |
|---|---|---|
| `qwen_enable_thinking` | `false` | 開了才會有思考內容 |
| `qwen_reasoning_effort` | `"low"` | 模板支援 low/medium/xhigh，預設 xhigh 對本機太重 |
| `qwen_show_thinking` | `true` | 有思考內容時要不要顯示 |

**收尾呼叫一律不思考**，不受 `qwen_enable_thinking` 影響，見 R-H18。

`reasoning_effort` **只在思考開啟時才送**——模板對不認得的值會 `raise_exception`，
關閉思考時送它也沒有意義。

實測（真權重、模型已載入）：`reasoning_effort: low` 的簡單問題約 8.9 秒、
45 段 reasoning，實用性沒問題。注意**思考內容可能是簡體中文**（模型的內部語言），
最終回答仍受系統提示詞約束用繁體。


## R-H12 · 訊息要保留「時間序」，渲染時才交錯得出來

一則 AI 回覆裡，思考、工具呼叫、說明文字是**交替發生**的。原本訊息只存
`text`（全部文字接在一起）與 `activities`（全部活動一個清單），渲染時只能
「活動全部畫在上面、文字全部畫在下面」——使用者完全對不起來哪段思考對應哪句話
（實際回報：「我怎麼知道哪些思考對應哪些話」）。

因此訊息多帶一個 `parts`：

```python
"parts": [{"t": "act", "v": "💭 先列目錄"},
          {"t": "text", "v": "我先看一下專案結構。"},
          {"t": "act", "v": "list_dir ."},
          …]
```

- `t` 為 `text` / `act` / `img`，順序就是發生順序
- 連續的 `text` 片段要**併成一段**（否則每個 token 一個 part）
- `text` 與 `activities` 兩個舊欄位**必須繼續維護**——交接前言、`/copy`、
  `/export`、`build_messages` 都靠它們，那些地方要的是「分類收好」的版本
- **舊對話沒有 `parts`**，四個渲染層都要能退回舊畫法

由 `engine.run_turn` 的 `on_ev` 累積（它是唯一看得到完整事件順序的地方）；
`assistant_done` 事件也要帶上 `parts`，網頁定案時才畫得出交錯。
進行中的回覆由各前端自己累積（TUI 在 `controller._add_part`，網頁在
`pendingDelta`/`pendingActivity`——活動出現時把「目前的文字段落」設回 null，
下一段文字就會另起一塊）。

## R-H13 · 思考與工具在視覺上要分得開

思考活動以 `💭` 開頭，工具活動前面加 `⚙`。**思考不可以再加 `⚙`**——
會變成「⚙ 💭 …」，而且兩者是不同性質的東西：一個是模型在想，一個是它做了什麼。

TUI 用不同樣式（思考 `hint`、工具 `meta`），網頁用 `.activity.think`（斜體、更淡）。


## R-H14 · 回合內必須做 microcompact，否則 token 與記憶體是 O(n²)

每一輪都會把**整串 messages 重送一次**，所以第 N 輪要送前面 N−1 輪的所有工具結果。
不處理的話 token 與 KV cache 都是 O(n²)——使用者實測跑到 **171.5k input tokens**，
機器記憶體快撐不住。

`microcompact(messages, budget)` 在每輪送出前執行：把較早的 `role="tool"` 內容
換成 `（較早的工具結果已清除…）`。

**只動工具結果**：使用者的問題與模型的說明是推理的骨架，清掉會讓它忘記自己在做什麼；
工具結果多半是已經看過、結論已經寫進對話裡的原始資料。
（這跟 claurst 規格裡的 microcompact 是同一個做法；claw-code 則連 `should_compact()`
都沒有在主迴圈呼叫過。）

**分兩階段**：先保護最近 `KEEP_RECENT_TOOL_RESULTS`（3）則、清更早的；
清完仍超標就退讓到只保護**最後一則**。只跑三輪但每次都讀大檔時，
保護最近三則等於什麼都清不掉——這個 fallback 是必要的。
最後一則是底線，模型正在用它推理，清掉等於白跑那一輪。

預算由 `qwen_context_chars` 控制（預設 80,000 字元 ≈ 50k tokens）。
清理時要在活動列講一聲，使用者才知道上下文被動過。

**清掉之前先濃縮成筆記，見 R-H21**——只清不留會讓材料在半路消失。

## R-H15 · 思考預設收合

Qwen 開了思考模式會吐幾十上百行。全部攤開會把前面的對話整個推出畫面
（實際回報：「介面壞了，跑掉了，看不到之前的」）。

- **連續**的思考合併成一個區塊
- TUI 收合成一行摘要，回覆進行中時額外顯示最新那一行，讓人看得出它還在動
- 網頁用原生 `<details>`，點一下展開——不必自己寫展開邏輯

**TUI 的摘要行要能點**（見 `tui-commands.md` R-U18）。`/think` 是整場對話的
總開關，但使用者想看的往往只是眼前這一段——為了讀一段思考把幾十則回覆的思考
全部攤開，等於把前面的對話再推出畫面一次，正是 R-H15 一開始要解決的問題。

## R-H16 · 關閉服務不可以被 Ctrl+C 打斷

`_QwenServerManager.shutdown()` 由 `atexit` 呼叫。使用者在關閉過程中再按一次
Ctrl+C 會打斷 `proc.wait()`，留下一個吃著 **52 GB** 的孤兒行程。

因此 `shutdown()` 必須捕捉 `KeyboardInterrupt`（直接 SIGKILL 收尾）與所有其他例外
——在 atexit 裡拋例外只會印一堆 traceback，而模型行程照樣活著。


## R-H17 · 要能只卸載模型、不必關掉整個 ccb

Qwen3.8-27B 一旦載入就常駐 **50 GB**，閒著也佔著。使用者的實際流程是
「用 ccb 想生圖 prompt → 用 Qwen-Image 生圖」——那是**接力不是並行**，
想完 prompt 之後那 50 GB 就純粹在搶記憶體頻寬。

`/unload`（別名 `/free`）關掉 mlx_lm 服務並釋放記憶體；下次用到 Qwen 時
`_QwenServerManager.ensure()` 會自動重新載入（代價是再等一次載入時間）。

**只卸載本行程自己啟動的服務**（`self._owned`）。別的 ccb 行程或使用者手動
起的 server 不屬於我們，不該去關。

`/status` 也要顯示目前佔用（`ps -o rss`），使用者才知道有沒有東西可卸。

> **為什麼是「加速」而不是「必要」**：兩顆 MLX 模型同時載入是
> 50.4 + 39.3 + 系統 ≈ 111 GB / 128 GB，**塞得下、不會失敗**。
> 變慢的機制是記憶體頻寬受限——20B 擴散每步要把 34 GB 權重讀一遍，
> mlx_lm 同時在搬它的 50 GB，兩邊搶同一條匯流排（實測 14.54 → 23.38 s/step，
> 慢 61%，接近「頻寬被分掉一半」）。
> **但這只影響什麼時候算完，不影響算出什麼**——同 seed 同參數的輸出是
> bit-identical（使用者以 176 萬像素逐一比對驗證過，最大單通道差 0）。


## R-H18 · 「收尾」呼叫要有自己的 token 預算，而且強制不思考

四種呼叫算「收尾」——共同點是**不帶 `tools`，唯一任務是寫出給使用者看的答案**：

1. 最後一輪關掉工具逼出結論（R-H2）
2. 連續失敗熔斷後的那一次（R-H4）
3. 跑了工具卻一個字都沒回的補救那一次
4. 被長度上限砍斷後的續寫（R-H19）

這四種一律走 `loop.final_sampling()`：

| 參數 | 收尾時的值 |
|---|---|
| `max_tokens` | `max(qwen_final_max_tokens, qwen_max_tokens)`（預設 8192） |
| `chat_template_kwargs.enable_thinking` | 強制 `false` |
| `chat_template_kwargs.reasoning_effort` | 移除（模板只在思考開啟時認得它） |

**理由 A（為什麼預算要分開）**：工具輪只要吐一個 tool call，2048 綽綽有餘；
收尾這一次要寫的是整篇結論。共用同一個小預算，省不到工具輪的錢，卻會把答案腰斬。
`qwen_max_tokens` 存在的目的是「防止工具輪長時間停不下來」，那個目的跟收尾無關。

**理由 B（為什麼收尾一定要關思考）**：思考與答案**共用同一個 `max_tokens`**。
到了收尾階段模型該知道的都已經知道了，再想下去就是拿答案的額度去想事情。

> **這個坑實際踩過一次。** 使用者開了 `qwen_enable_thinking`、`qwen_max_tokens` 留在
> 2048，跑了 18 次工具、9 輪之後模型終於要作答，**130 段思考先把 2048 吃光**，
> 畫面上只剩半句話加一行「單次回覆已達安全上限 2048 tokens，自動停止」。

**取下限而不是直接取 `qwen_final_max_tokens`**：使用者把 `qwen_max_tokens` 調到比
收尾預算還大時，收尾不可以反而變小。

## R-H19 · 被長度上限砍斷的回答要自動續寫

`finish_reason == "length"` 且該次呼叫沒有 tool_calls → 這段回答是**被砍斷的**，
不是寫完的。迴圈跑完後自動接續，最多 `MAX_CONTINUATIONS`（2）次：

```python
messages.append({"role": "assistant", "content": 被砍斷的那一段})
messages.append({"role": "tool", "name": "system",
                 "content": "錯誤：你上一段回答還沒寫完就達到長度上限被截斷了。"
                            "請直接接著寫下去——不要重新開頭、不要重複…"})
```
接著用 R-H18 的收尾取樣再呼叫一次，把回傳文字**直接接在**既有 `text` 後面。

**理由 A（為什麼不能只印一行提示）**：使用者拿到的是半句話。而且工具結果
**不會留到下一回合**（`backends.py` 只把 `role` 為 user/assistant 的訊息放進 history，
`LoopResult.messages` 用完就丟），所以「再問一次」等於叫模型把那 18 次工具重跑一遍。

**理由 B（為什麼要先補一則 assistant）**：被砍斷的那一段是在終止分支裡累加到
`result.text` 的，從來沒有回填進 `messages`。不補，模型看不到自己寫到哪裡。
只補**最後一次呼叫**吐出來的那一段（`tail`）——更早幾輪呼叫工具前的說明文字
已經由 `_assistant_message()` 回填過了，再補一次會重複。

**理由 C（為什麼接續指示是 `role="tool"`）**：同 R-H5 理由 B。插一則假的 user
訊息會被 Qwen3 的 `multi_step_tool` 判定為新的使用者輪次，切斷多步推理。

**理由 D（為什麼有次數上限）**：每次續寫都要把整串 messages 重送一遍，很貴。
接完還沒寫完就照實講，並指名該調的是 `qwen_final_max_tokens` ——
使用者實際會去調的旋鈕必須是對的那一顆。

**理由 E（為什麼續寫不看回合牆鐘）**：`qwen_turn_timeout` 是拿來停掉
「探索停不下來」的，不是拿來放棄一段已經寫了一半的答案。而截斷本來就發生在
跑很久的回合尾巴——用回合上限擋續寫，等於**專挑最需要它的時候不做**。

> **這個坑也踩過。** 第一版把 `time.time() < deadline` 寫進續寫的條件裡。
> 使用者跑了 23 次工具、11 輪、172 段思考之後被砍斷，回合早就超過 900 秒，
> 續寫整段被跳過，畫面上還是只有半句話加一行「已達安全上限」。
> 成本由 `MAX_CONTINUATIONS` 管就夠了——最多兩次呼叫，本來就有界。

**不適用的情況**：使用者按停止、連線錯誤，不續寫
（`truncated` 只在四個終止分支裡由當次的 `finish_reason` 決定，不會殘留）。
**結尾在鬼打牆時也不續寫**——見 R-H20，那是續寫最容易把事情弄得更糟的情況。


## R-H20 · 退化的重複要剪掉，而且要當成「寫完了」

本機 27B 接不下去的時候不會停，會開始**複製貼上同一句話**。

> **實際發生過。** 續寫接出「`codex_source` 的 session 掃描、」連續七十幾次，
> 把整個畫面灌滿。而且是 R-H19 的續寫把它接出來的——原本只是半句話，
> 續寫之後變成半句話加七十幾句廢話，**比不接還糟**。

三道處理，順序不能顛倒：

1. **`limits.strip_overlap(previous, addition)`**：續寫回來的文字如果重打了
   前一段的結尾，把重疊切掉。模型看到的是一則**已經結束**的 assistant 訊息
   （mlx_lm 一律 `add_generation_prompt=True`，沒有 `continue_final_message`），
   所以它很自然會從那句話的開頭再寫一次。取最長重疊，短於 12 字不算。
2. **`limits.squash_repetition(text)`**：找結尾最短的重複單位，連續 ≥3 次且
   總長 ≥40 字就剪成一份。**只看結尾**——退化一旦開始就不會停，中間出現的
   重複多半是真內容（表格、清單）。
3. **剪到東西就把 `truncated` 設回 False**，不要再續寫。這一條才是重點：
   鬼打牆的模型再接兩次只會更長，不會更好。偵測到重複等於「它已經沒東西可寫了」。

每一次續寫之後都要再跑一遍（1→2→3），不是只在最後跑一次。

**續寫那一次加一點 `repetition_penalty`（1.05 / context 256）。**
會走到續寫本來就代表模型沒能好好收尾，而那一次是純文字，輕輕推開逐字重複很安全。
**工具輪絕對不能加**——`<parameter=` 這種標記本來就會重複出現，懲罰它等於破壞
工具呼叫格式（R-T3 已經有一次「格式壞掉就被靜默丟棄」的教訓了）。


## R-H21 · 清掉工具結果之前先濃縮成筆記

R-H14 的 microcompact 只做「清掉」。代價是**材料在半路消失**：

> **實際發生過。** 使用者問「讀完 codex 相關的所有東西然後找 bug」，跑了 23 次工具、
> 11 輪，中間被清掉 5 則、2 則、2 則，工具輸出額度也用完了。等它要作答時手上
> 已經沒有材料，於是開始湊字數——R-H20 那次鬼打牆就是這樣來的。

**參考來源**：claurst 把這件事拆成兩個服務
（`spec/06_services_context_state.md`）：

| | 做什麼 | ccb 原本 |
|---|---|---|
| `microCompact.ts` | 清掉工具結果內容，不摘要 | ✅ 有（R-H14） |
| `autoCompact.ts` | 超過門檻時**叫模型把內容濃縮成摘要** | ❌ 沒有 |

ccb 只抄到前者。R-H21 補上後者，但放在**回合之內**（ccb 的 `/compact` 是對話層級的，
管不到一個回合裡跑了 23 次工具這件事）。

做法：`microcompact(messages, budget, summarize=…)`

1. 先選出要清掉的那幾則（原本的邏輯不變）
2. 把它們的內容送去**一次不帶工具的呼叫**，濃縮成 `NOTE_MAX_CHARS`（2000 字）以內的筆記
3. 筆記寫進**第一則**被清掉的位置（時序不變），其餘寫短標記

**上一輪的筆記本身也會被當成素材再餵一次**——所以筆記會自己越滾越濃，
不會一份一份疊上去佔掉預算。

**摘要那一次一定要明講「不要呼叫工具」。** 這一次沒有帶 `tools`，但模型還是可能吐
`<tool_call>` 文字，而 `client.py` 的保底解析（R-H7）會把標記剝掉——剝完常常只剩
空字串，筆記變成空的，材料照樣消失。這條取自 claurst 的 `NO_TOOLS_PREAMBLE`
（規格原文：*critical instruction preventing the compaction model from calling tools*）。

**摘要要看得到原始問題**：同一批工具輸出，為了不同的問題該留的重點不一樣。

**失敗要能退回去**：連線斷、或模型只吐工具語法導致筆記是空的，就退回原本的
「直接清掉」。保留材料是加分項，不能因為它失敗就讓整個回合掛掉。

設定 `qwen_compact_notes`（預設 `true`）。關掉會快一點，但回合尾巴很可能
手上已經沒有材料了。


## R-H22 · 要看很多檔案的問題交給唯讀子代理

R-H21 的筆記是**止血**：材料至少不會憑空消失。但一個回合讀八個檔案，本來就會把
上下文塞爆，只是塞爆之後被濃縮而已。真正的解法是**那些原文一開始就不要進主迴圈**。

**參考來源**：兩份參考實作都有子代理。
claw-code 的 `rust/crates/tools/src/lib.rs:1665` `allowed_tools_for_subagent()`
有現成的角色預設，`Explore` 那組是 `read_file` / `glob_search` / `grep_search`；
claurst 是 `AgentTool`（別名 `Task`，`spec/03_tools.md` §7.1），子代理有自己的
context 與 token 預算，回來的只有一個結果字串。

ccb 取 `Explore` 這一組，因為它跟現有的唯讀工具幾乎一對一。

`explore(task, focus?)` 工具：

| | 子代理 | 為什麼 |
|---|---|---|
| 工具 | `EXPLORE_TOOLS`（read_file / list_dir / glob_files / search_text） | 它只負責找事實 |
| 權限 | **一律降到 `read-only`**，網路一律關 | 子代理是模型自己叫出來的，不該比叫它的人權力大 |
| 輪數 | `qwen_explore_iterations`（6） | 比主迴圈短，它只查一件事 |
| 上下文 | 自己的 40K 字元預算 | 燒自己的，不燒主迴圈的 |
| 回傳 | 只有最終文字，clip 到 6000 字 | **這就是重點** |
| 派遣次數 | 一個回合最多 `EXPLORE_MAX_CALLS`（3） | 派太多就失去省上下文的意義 |

**三道防遞迴**（少一道都會無限往下派）：

1. 子代理的工具清單裡沒有 `explore`
2. `LoopConfig.allow_explore=False` → 子代理的 `ctx.explore` 是 `None`
3. `_do_explore` 看到 `ctx.explore is None` 就回一個**有建議的錯誤**
   （「請直接用 read_file / search_text 自己查」），不是硬失敗

第 2 道是真正的門：`execute()` 只檢查權限，不檢查「這個工具在不在這次的清單裡」，
所以模型亂猜一個工具名還是叫得到。

**只轉發 activity，不轉發 delta。** 子代理的草稿不是給使用者看的答案，
混進去會讓主回覆裡憑空多出一段別人的話。活動加 `探索：` 前綴，使用者才分得出
是誰在動檔案。子代理的思考直接關掉（`show_thinking=False`）——它一輪就幾十段，
會把主回覆整個淹掉。

**子代理不可以活得比上層久**：`turn_timeout` 取「上層 deadline 還剩多少」。

**它回報的對象是另一個 AI，不是人。** 所以 `EXPLORE_ROLE` 要明講：條列、帶路徑
與行號、沒查到就寫沒查到、**不要猜**。人可以忍受「我大概看了一下，應該是…」，
上層代理不行——它會把猜測當事實接著推下去，錯誤會傳染成整個回答都錯。

設定 `qwen_explore`（預設 `true`）、`qwen_explore_iterations`（預設 6）。


## R-H23 · 半截的工具語法不可以變成「回答」

`client.parse_tool_calls_from_text()` 只認完整的 `<tool_call>…</tool_call>`。
生成被 `max_tokens` 砍在半路時結尾標記不會出現，於是那段 XML **既沒被解析成工具
呼叫、也沒被清掉**，原封不動變成畫面上的回答——使用者看到的是半段
`<parameter=command>` 加一截 Python 程式碼（實際回報：「又壞掉了」）。

兩個地方都要擋：

1. **最終文字**：`strip_unfinished_tool_syntax()` 從第一個 `<tool_call>` /
   `<function=` 標記整段切掉。
2. **串流當下**：清乾淨最終文字是不夠的，畫面早就一個字一個字把 XML 印出去了。
   `client.stream()` 看到開頭標記就停止往前端送 delta；尾巴那個還沒長全的 `<`
   也要先扣住（可能正是標記的開頭）。

那是機器語法，不是答案。


## R-H24 · 待辦清單：讓「原地打轉」變成看得見的東西

> **為什麼要有這東西。** 使用者叫它把圖上的字改掉，它跑了 **12 輪、11 次
> `run_bash`**，每次都在用 PIL 讀像素找文字塊，撞上輪數上限才說「我做不到」。
> 每次的指令都差一點點，所以 R-H3 的重複偵測（比對完全相同的參數）一次都沒擋到。
> 它自己也看不出來在打轉——幾輪前寫過什麼，它得回頭翻上下文才知道。

`todo` 工具：整份清單一次替換，一行一項，`[ ]` 未開始 / `[~]` 進行中 / `[x]` 完成。

**清單每一輪都重貼在代理狀態列裡**（R-H6）。這才是重點——不是拿來管理進度，
是讓「這一項我已經試過三次了」變成**當下看得見**的一行字，而不是要模型回頭翻歷史。

**參考來源**：claurst `spec/03_tools.md` §8.3 `TodoWriteTool`、
claw-code `rust/crates/tools/src/lib.rs:357` `TodoWrite`。

**但 schema 不能照抄。** 兩邊都是 `todos: TodoItem[]`——array of object，
正好是 R-T3 明文禁止的型別。照抄下去 `qwen3_coder` parser 會**靜默丟掉整個
tool call**，畫面上看起來就是「它不用這個工具」，連錯誤訊息都沒有。

所以改成一個 `string`，一行一項。**這對小模型還更好**：要 27B 在 XML 參數裡
寫出一串合法的巢狀 JSON，錯字機率遠高於寫三行 `[ ] 做什麼`。

解析要寬鬆：認 `-` / `*` 開頭、認沒有標記的行（當成未開始）、只有標記沒有內容的
行當空行丟掉。上限 12 項——再多就不是計畫，是流水帳。

系統提示詞同時補兩句：三步以上先寫計畫；**做不到的事要早點講**
（花十輪證明做不到，不如第二輪就說清楚缺什麼）。


## R-H25 · 缺資訊時要能停下來問，不是先亂做一通

> **為什麼要有這東西。** 模型缺一個只有使用者知道的資訊（要改成哪個字）時，
> ccb 的 harness 裡**沒有「問」這個動作**——它唯一能講話的時機是回合結束。
> 所以它先跑了 12 輪 PIL 實驗，撞上輪數上限，才在結論裡問「你要我把 Casino
> 改成哪個字？」。那 12 輪是架構逼出來的，不是模型笨。

`ask_user(question, options?)` 會**擋住**回合，直到使用者回答、按停止、或逾時。

**參考來源**：claurst `spec/03_tools.md` §15.2 `AskUserQuestionTool`
（`requiresUserInteraction: true`）。

**schema 不能照抄**：它是 `questions: Question[]`，array of object，
正是 R-T3 禁止的型別。改成兩個 string——`question` 一句話，`options` 用 `|`
分隔（最多 4 個，留空就是自由回答）。

### 三條「不可以掛住」的規則

1. **一定要逾時**（`qwen_ask_timeout`，預設 300 秒）。逾時回傳的不是錯誤，是
   「沒人回答，請用現有資訊繼續，並在最後說明你做了什麼假設」——
   **把回合永遠掛在那裡比猜錯還糟**。
2. **停止要能叫醒它**。`controller.stop()` 除了設旗標，還要 `set()` 那個 event，
   不然 `/stop` 之後還要卡到逾時才停得掉。
3. **問不了就不要把工具端出去**。前端沒提供入口（例如網頁還沒接）時，
   從工具清單裡拿掉 `ask_user`；真的被叫到也回一個**有建議的**錯誤
   （「請自己判斷並說明假設」），不是硬失敗。

### 互動

浮層只是**選項的快捷方式**。等答案的時候，使用者打的**任何一行都是答案**
（`handle_input()` 先檢查有沒有人在等）——包括看起來像斜線指令的那一行。
不然使用者會以為指令壞了，或是得先想辦法關掉浮層才能自由回答。

### 節制

一個回合最多問 `ASK_MAX_PER_TURN`（3）次，之後回「請自己判斷」。
工具描述裡明講：**不要為了確認你已經知道的事而問**，自己查得到的（檔案內容、
目錄結構）就去查。子代理**永遠問不了**——它是模型自己叫出來的，
不該替使用者製造打斷。
