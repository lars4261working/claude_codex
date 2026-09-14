# 規格：上下文與提示詞（`ccb/agent/prompt.py`、`chat/conversation.py`）

---

## R-C1 · 系統提示詞分段固定，順序不可調

`prompt.build_system_prompt()` 依序輸出：

1. 身分（`_IDENTITY`：你有工具、你在使用者的專案裡實際工作）
2. 工具使用規範（`_TOOL_RULES`，只在有工具時輸出）
3. 安全界線（`_SAFETY_RULES`，只在有工具時輸出）
4. 回答規範（`_STYLE_RULES`：繁體中文、直接講結論、`檔案:行號` 格式）
5. 環境（專案根、作業系統、日期、權限模式、網路、可用工具名稱）
6. 專案記憶（`CLAUDE.md` / `AGENTS.md` / `QWEN.md`）
7. `qwen_system_prompt` 自訂補充

**理由**：越前面越穩定 → prompt cache 命中率越高。1–4 幾乎永遠不變，5 每天變一次（日期），
6 隨專案檔案變。

## R-C2 · Qwen 走 `build_messages()`，Claude/Codex 走 `build_prompt()`

- `build_prompt()`：把「它沒看過的訊息」壓成**一個 user 字串**（交接前言 + 新訊息）。
  給有原生 session 的 CLI 用。
- `build_messages()`：把整段對話轉成**真正的 role 訊息陣列**。給本機 Qwen 用。

**這兩條路不可互換。** 工具結果必須是 `role="tool"`（見 `project.md` 實測 4），
把整段對話壓成一個 user 字串就沒有地方放工具結果了。

## R-C3 · 別的 AI 的回覆要標記來源

`build_messages()` 把 Claude / Codex 的回覆放在 `assistant` 位置，但內容前面加
`【Claude·opus】` 這樣的標記；同時 `engine` 會把 `history_has_other_ai` 傳給後端，
後端在系統提示詞補一句「以【】開頭的是其他 AI 的回覆，不是你說過的話，你自己回答時不要加這種標記」。

**理由**：不標記模型會把別人的話當成自己說過的，前後矛盾；標記了又不解釋，模型會學著加標記。
兩件事要一起做。

## R-C4 · 歷史預算從最新往回收

超過 `qwen_history_chars`（預設 240,000 字元）時從**最舊的**開始丟，並在第一則保留訊息前面
加上「（更早的 N 則訊息因篇幅略過）」。單則訊息超過 `_HANDOFF_MSG_CHARS`（6,000）先截斷。

以字元而非 token 計算是刻意的保守做法：不引入 tokenizer 相依，且 CJK 的字元／token 比讓字元數
天然偏保守。

## R-C5 · 專案記憶只讀專案根這一層

只讀 `<專案根>/CLAUDE.md`、`AGENTS.md`、`QWEN.md`，**不往上遞迴到家目錄**。
每檔上限 `MEMORY_MAX_FILE_CHARS`（4,000），總量上限 `MEMORY_MAX_TOTAL_CHARS`（12,000）。

載入前必須用 `_strip_ccb_block()` 濾掉 `<!-- ccb:begin -->…<!-- ccb:end -->` 區塊。

**理由 A（不往上遞迴）**：`~/.claude/CLAUDE.md` 是使用者對 Claude Code 的個人偏好，
塞進本機小模型只會稀釋注意力。

**理由 B（濾掉 ccb 區塊）**：那段在講「開工前先讀 HANDOFF.md」，但 Qwen 拿到的上下文是 ccb
直接組好的，叫它去讀交接檔只會浪費一次工具呼叫。

## R-C6 · 沒有自動壓縮（compaction），這是刻意的

目前只做「從最舊往前丟 + 明確標記丟了幾則」，**不做** LLM 摘要式壓縮。

**理由**：Qwen3.8 有 262K context，而以字元為單位的 240K 上限遠在其下；真正的瓶頸是
**生成速度**而不是 context 長度。加一次摘要呼叫等於多等一次本機推論，對使用者體驗是負收益。
若之後改用 context 較小的模型，再依 `claurst` 的 `AUTOCOMPACT_TRIGGER_FRACTION=0.90`、
`KEEP_RECENT_MESSAGES=10` 這組參數補上。

**2026-09-14 複核（已量過，不再是估計）**：上面那句「遠在其下」原本暗含了
「1 字元 ≈ 1 token」，比程式碼裡的 1.6 假設還保守——等於用一個沒驗證過的數字
撐一個設計決定。用模型自己的 tokenizer 實測後，結論**更站得住**：

| 內容型態 | 240K 字元換算 | 佔 262K context |
|---|---:|---:|
| 全中文散文（最壞情況） | 122,900 tokens | 47% |
| 中文註解的程式碼 | 92,100 tokens | 35% |
| 純程式碼 | 62,100 tokens | 24% |

R-C6 維持原判。完整數據、可重跑指令與對 `qwen_history_tokens` 的意義見
[字元 vs token 實測](../../docs/benchmarks/context-budget-units-v1/README.md)。
換模型時重新計算只需要再跑一次那個腳本。

## R-C7 · Qwen 沒有 session_id

`QwenBackend.run()` 永遠回 `session_id: None`。它是 stateless HTTP，每回合重帶歷史。
`conversation` 的水位線機制對 qwen 沒有意義（`engine` 對 qwen 一律取完整歷史）。

## R-C8 · Harness 自己的容器，邊界要由 Harness 獨佔

`<agent_status>` 與 `<task_handoff>` / `<handoff_section>` 都是「模型被要求直接相信」的容器。
問題是它們裝的東西有一部分是模型自己寫的：`current_subgoal` 來自 `loop.py` 的 activities，
`explore(task=…)` 的 task 是模型打的字，reviewer 的 proposed-report 也是。

**實測（2026-08-27）**：`current_subgoal` 放 `</agent_status>` 之後，`render()` 用
`json.dumps()` 序列化而 JSON 不跳脫 `<` 與 `/`，狀態列就在假位置關掉了；`_replace_status`
又是非貪婪比對，清不掉舊區塊，於是**每輪疊一份**——三輪之後同一則訊息裡有三份偽造的
「系統規則」和四個結束標記。handoff 那邊更直接：模型在 task 裡寫
`</handoff_section>` 再開一段 `source="harness"`，就能發給自己一張授權書（實測成功）。

做法分兩層：

1. **中和**。狀態列在序列化之後把 `<` 換成 `<`（JSON 結構本身不含 `<`，
   所以是全域替換也安全，解析回來完全等價）。交接檔只中和四個容器字面，
   因為 section 裡常常是程式碼與工具輸出，整段跳脫 `<` 會變得沒法讀。
2. **不變式**。`render()` 最後數一次：狀態列必須恰好一組標記，交接檔的段落數
   必須等於真的放進去的段數。對不上就 `TrajectoryError`——寧可不送，也不送一個
   邊界不明的容器。`loop.call_model` 已經備好兩條路（enforce 就停回合，否則記一筆）。

另外兩件事：

- **殘骸要自癒**。`_strip_status()` 除了移除完整區塊，還會剝掉沒有配對的標記，
  但**只剝標記、不刪內容**——留下的字就只是普通文字，也不會誤刪使用者自己寫的東西。
- **被中和過要看得見**。交接檔的段落若原本帶著容器字面，會標上
  `forged_delimiters="true"`，並由 Harness 自己追加一段 `delimiter-warning`。
  只把攻擊消音，等於讓下一個人以為從來沒發生過。

教材 ch2 說「模型幾乎無條件地相信狀態欄」，這一條就是那句話的另一半：
**正因為它無條件相信，這個容器才不能讓任何內容關掉它。**
