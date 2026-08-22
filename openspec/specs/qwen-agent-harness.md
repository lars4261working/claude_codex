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

`reasoning_effort` **只在思考開啟時才送**——模板對不認得的值會 `raise_exception`，
關閉思考時送它也沒有意義。

實測（真權重、模型已載入）：`reasoning_effort: low` 的簡單問題約 8.9 秒、
45 段 reasoning，實用性沒問題。注意**思考內容可能是簡體中文**（模型的內部語言），
最終回答仍受系統提示詞約束用繁體。
