# Qwen3.8 與 ccb 功能總覽

> 現況日期：2026-08-27
> 範圍：`main` 分支上已實作、已測試的功能。這份是現況清單，不是 roadmap。

ccb 是一個在同一專案中連接 Claude Code、Codex 與本機
Qwen3.8-27B 的工具。它處理跨後端上下文交接，也為 Qwen 補上檔案、
Git、測試、shell、Web、圖片、任務續跑與受控 worker 能力。

## 文件導覽

| 想解決的問題 | 請讀 |
|---|---|
| 第一次安裝並看到可用結果 | [README 快速開始](../README.md#快速開始) |
| 查目前已經會什麼、邊界在哪裡 | 本文件 |
| 追蹤遮罩繪製與自動分割的下一階段 | [詳細實作代辦](MASK_EDITOR_AUTO_SEGMENTATION_TODO.md) |
| 追蹤 Skills、ToolSearch、LSP、多 agent、hooks、進階 MCP 等下一階段 | [Agent 平台擴充待辦](QWEN_AGENT_PLATFORM_TODO.md) |
| 使用精確 token、Office 文件與 MCP connectors | [專題手冊](QWEN_TOKENS_DOCUMENTS_MCP.md) |
| 照步驟使用指令、設定與排錯 | [使用手冊](USAGE.md) |
| 理解資料流、安全邊界與設計取捨 | [架構說明](ARCHITECTURE.md) |
| 查自動化與真權重驗證證據 | [測試清單](測試清單.md) |
| 查 trajectory、outcome、稽核匯出、評估與 rollout | [Qwen Agent 控制面](QWEN_CONTROL_PLANE.md) |

## 一頁總覽

```text
使用者
  ├─ ccb chat（網頁）
  ├─ ccb tui（終端）
  └─ ccb claude / ccb codex（原生 CLI 切換流）
             │
             ▼
       對話、自動路由、交接水位線
             │
      ┌──────┼──────┐
      ▼      ▼      ▼
   Claude   Codex   Qwen3.8-27B
   CLI      CLI      MLX server
                     │
                     ├─ Agent harness + 20 個一般工具
                     ├─ 精確 tokenizer / chat-template context 計數
                     ├─ PDF / DOCX / XLSX / PPTX 結構化工具
                     ├─ opt-in MCP stdio 動態 connectors
                     ├─ 視覺理解（mlx_vlm）
                     ├─ Qwen-Image 生圖／改圖／遮罩改圖
                     ├─ 斷點續跑、完成契約、驗證器
                     └─ 最多 2 個隔離可寫 worker
```

| 能力區 | 目前狀態 | 主要入口 |
|---|---|---|
| 三後端共用對話 | 已實作，單則訊息交接 | `ccb chat`、`ccb tui` |
| Claude/Codex 原生 CLI 切換 | 已實作，使用 `HANDOFF.md` | `ccb claude`、`ccb codex` |
| Qwen 純聊天 | 已實作 | `/qwen`、網頁後端選單 |
| Qwen 看圖 | 已實作，預設 `mlx_vlm` | 訊息中附本機圖片路徑 |
| Qwen 讀寫程式碼 | 已實作，有完成與驗證契約 | Qwen 工具層 |
| 受控 Web 研究 | 已實作，預設關閉 | `qwen_web_access` |
| shell 網路 | 已實作，內建預設關閉 | `qwen_allow_network` |
| 本機生圖 | Qwen-Image-2512 | `/image`、`generate_image` |
| 整圖改圖 | Qwen-Image-Edit-2511 | 在 Qwen 訊息附原圖 |
| 遮罩局部改圖 | Qwen per-step latent mask，黑區終圖逐像素保留 | `/inpaint` |
| 圖片排隊與取消 | 單 worker FIFO，有 job id 與 step 進度 | `/jobs`、`/cancel` |
| 生圖／改圖逐步預覽 | 已實作，預設關閉 | `image_preview_enabled` |
| 未完成動作續跑 | 已實作，每對話一份最小化 checkpoint | `/continue` |
| 可寫 worker | 已實作，最多 2 個、乾淨 Git 才能用 | Qwen parent tools |
| Agent 控制面 | 已實作；journal shadow 預設開、enforcement 預設關 | `/status`、`/export`、`/continue` |
| 精確 token 計數 | 已實作；失敗才明示估算 | `/context`、`/status`、請求預檢 |
| 結構化文件 | PDF 讀取；DOCX/XLSX/PPTX 讀取與另存修改 | `read_document`、`edit_document` |
| MCP connectors | 本機 stdio、預設關閉、allowlist＋首次確認 | `qwen_mcp_enabled` |

## 本專案目前的有效設定

內建預設值來自 `ccb/config.py::DEFAULTS`；這個 repo 的
`.ai-shared/config.json` 另外覆寫了三個重要值：

| 設定 | 內建預設 | 本 repo 目前值 | 實際影響 |
|---|---:|---:|---|
| `qwen_allow_network` | `false` | `true` | Qwen 的 `run_bash` 可使用 `curl`、remote Git 與安裝指令；本 repo 不再具備完全離線保證 |
| `qwen_enable_thinking` | `false` | `true` | 規劃、說明、審查回合可用 `low` thinking；有修檔或其他動作契約時，harness 仍強制關閉 thinking |
| `qwen_max_tokens` | `2048` | `4096` | 工具輪的單次模型輸出上限加倍；最終回答仍用獨立的 `8192` |

其他關鍵有效值：`qwen_server=mlx_vlm`、
`qwen_permission=workspace-write`、`qwen_web_access=false`、
`qwen_dynamic_tools=true`、`qwen_writable_workers=true`、
`qwen_exact_tokens=true`、`qwen_mcp_enabled=false`、
`qwen_max_iterations=20`、`qwen_turn_timeout=900`、
`image_preview_enabled=false`、`route_bias=balanced`。

> 可隨時執行 `ccb status`、`ccb tools` 與 `ccb route show`重新查詢。
> 這一節是當前 repo 快照，其他專案會有各自的 `.ai-shared/config.json`。

## Qwen3.8-27B 推論層

### 模型與服務生命週期

| 項目 | 預設 |
|---|---|
| 顯示名稱 | `Qwen3.8-27B` |
| 權重路徑 | `~/Desktop/LLM類/LLM/Qwen3.8-27B` |
| 推論後端 | `mlx_vlm`（文字＋視覺） |
| 備用後端 | `mlx_lm`（只載入語言部分，不能看圖） |
| 本機端點 | `http://127.0.0.1:8766` |
| 實測記憶體 | `mlx_vlm` 約 51.4 GB；`mlx_lm` 約 54 GB |
| 啟動 | 第一次選用 Qwen 時自動啟動，最多等 600 秒 |
| 釋放 | 離開 ccb 時停止 ccb 自啟服務；`/unload` 可先釋放權重 |

模型權重本身有 27 層 vision tower。「看不了圖」是 `mlx_lm`
載入層丟掉視覺權重的結果，不是 Qwen3.8 模型本身沒有視覺能力。

### 看圖行為

- 一則訊息最多辨識 4 張實際存在的本機圖片。
- 終端可把圖片拖進輸入框，將路徑和問題放在同一則訊息。
- 對話內已產生的 `<對話 id>/<圖檔>.png` 相對路徑也能重新附加。
- 使用者只說「繼續」、「再改一下」時，harness 會自動帶回最近一則附圖，不會只留檔名讓模型猜。
- `qwen_server=mlx_lm` 時會明確告知無視覺能力，不會把圖片丟給文字模型後假裝看過。

### Thinking、輸出與上下文

| 設定 | 內建預設 | 說明 |
|---|---:|---|
| `qwen_enable_thinking` | `false` | 開啟後才會產生 `<think>` 內容 |
| `qwen_reasoning_effort` | `low` | 可選 `low` / `medium` / `xhigh`（Claude／Codex 的對應設定是 `claude_effort` / `codex_effort`，見 README「思考強度」） |
| `qwen_show_thinking` | `true` | 有產生時是否在 UI 顯示 |
| `qwen_max_tokens` | `2048` | 工具輪單次呼叫預設上限 |
| `qwen_final_max_tokens` | `8192` | 最終回答、熔斷與續寫呼叫；強制關閉 thinking |
| `qwen_image_max_edge` | `1536` | 送圖前的長邊上限；上限以內不處理，原檔永不更動 |
| `qwen_vision_digest` | `true` | 追問時用記錄的圖片描述代替重附原圖（每次都會公告） |
| `qwen_history_chars` | `240000` | 每回合重帶的近期對話上限（token 鍵沒設時生效） |
| `qwen_history_tokens` | `0` | > 0 則以真實 token 計價歷史；0 = 用字元上限 |
| `qwen_context_tokens` | `0` | > 0 則以真實 token 計價回合上下文；0 = 用字元上限 |
| `qwen_context_chars` | `80000` | Agent 輪內訊息上限；超過後濃縮或清除較早工具結果 |
| `qwen_exact_tokens` | `true` | 使用相同 Qwen tokenizer 與 chat template 計數；不可用時明示估算 |
| `qwen_tokenizer_timeout` | `5` | 常駐 tokenizer helper 單次等待秒數 |
| `context_window_tokens` | `120000` | UI 百分比的保守參考視窗；分子可精確計數，但這個值不是模型硬上限 |

有修檔、測試、下載或圖片輸出要求的回合是「動作任務」。
即使專案開啟 thinking，這類回合也會關閉 thinking，避免長推導擠壓工具與最終答案預算。
規劃、說明與審查任務才沿用開關。

純文字、system/history 與工具 schema 會套用模型自己的 chat template 精確計數；
含圖請求再由 MLX-VLM 的 input-token endpoint 計入圖片前處理。服務完成後的 usage
仍是最終觀測值。完整 scope 與 fallback 說明見[專題手冊](QWEN_TOKENS_DOCUMENTS_MCP.md#精確-token-計數)。

## Qwen Agent harness

### 執行階段與完成契約

```text
理解 understand → 規劃 plan → 執行 act → 驗證 verify → 回答 final
```

harness 從使用者最新的明確要求建立「完成契約」，分開追蹤：

- 檔案是否真正改變。
- 變更後是否有成功的測試。
- 圖片是否真正產生並送進對話圖庫。
- 明確 Web 研究是否至少讀到一個真實頁面。
- 下載檔是否完成原子寫入與選用的 SHA-256 驗證。

建立單獨的 Markdown、README 或靜態 HTML 仍要求真的寫入檔案，但不會憑空
要求一套不存在的程式測試；只有明確程式語境或使用者明說要測試時才建立測試義務。

只讀完檔案就聲稱「改好了」，或在最後一次改檔之前跑測試，都不會通過。
harness 會給有界的回修機會；仍沒完成時會回報缺少效果，而不保留虛假成功說法。

其他收尾邊界：

- 每一輪最多接受 4 個工具呼叫。
- 預設一回合最多 20 輪、900 秒、120,000 工具結果字元。
- 連續 3 次工具錯誤會熔斷。
- 同一個「工具＋參數」重複到第 3 次時拒絕繼續執行。
- 過長結果保留頭尾並明示省略量，不會靜默截斷。
- 最終回答仍被 token 上限截斷時，最多自動續寫 2 次。

### 工具目錄

一般 registry 有 20 個工具；另有 2 個只對 parent 開放的 worker 工具；MCP 工具
不進全域 registry，只存在於探索成功的當回合。

| 類型 | 工具 | 邊界 |
|---|---|---|
| 檔案與探索 | `read_file`、`list_dir`、`glob_files`、`search_text`、`explore` | 路徑通過 workspace 解析；超大或二進位檔拒讀 |
| 協調 | `ask_user`、`todo` | 問答有 300 秒預設逾時；待辦最多 12 項 |
| 寫入 | `write_file`、`edit_file`、`apply_patch` | 現有檔覆寫前必須先讀；patch 不允許 delete/rename |
| Git | `git_status`、`git_diff` | 只讀、不經一般 shell |
| 測試與指令 | `run_tests`、`run_bash` | 測試會返回 runner、退出碼、耗時與 pass/fail 數；shell 受 denylist 與網路開關限制 |
| 圖片 | `generate_image` | 需要寫入權限與完整圖片環境 |
| 結構化文件 | `read_document`、`edit_document` | PDF/DOCX/XLSX/PPTX 有界解析；Office 只另存新檔，PDF 不修改 |
| 受控 Web | `web_search`、`read_webpage`、`download_file` | 需 `qwen_web_access=true`；下載另需寫入權限 |
| MCP connectors | `mcp__<server>__<tool>` | opt-in 本機 stdio、固定 argv、per-server allowlist、預設首次確認 |
| Parent worker | `run_writable_workers`、`merge_worker_patches` | 功能開啟、backend 生命週期完整、乾淨 Git 才提供 |

`qwen_dynamic_tools=true` 時不會每輪都塞入全部 schema：

- `chat`：不給工具。
- `read`：檔案、探索、協調與唯讀 Git。
- `coding`：`read` 加寫入、patch、測試、shell 與可用的 parent worker。
- `image`：`generate_image` 與 `todo`；訊息沒有附圖時可另給 `read_file`。
- `web`：研究只給 search/read；只有明確下載意圖才加 `download_file`。
- `document-read` / `document-write`：只加入結構化文件、協調與必要寫入工具。
- MCP：只有 server/tool 名稱或描述和本回合有詞彙命中才附加；手動 allowlist 或
  `full` pack 才保留所有已授權的動態工具。
- 實作或網路意圖交疊時組合必要工具；無法可靠分類時保留目前權限允許的完整集合。

### 權限與安全邊界

| `qwen_permission` | 能力 |
|---|---|
| `read-only` | 只讀工具，不能寫檔、執行 shell 或產圖 |
| `workspace-write` | 預設。可在專案根內寫檔與執行指令 |
| `full-access` | 解除路徑邊界；等同把 shell 交給模型，只應在可信專案使用 |

受限模式會解析 symlink 後再比對根目錄。`/scope <目錄>` 與
`qwen_extra_roots` 只擴大唯讀範圍，不擴大寫入範圍。
如果目標在專案外，Qwen 必須改存到專案內，或如實要求使用者明確切換
`/qperm full-access`；不得宣稱 `/scope` 能把外部目錄改成可寫。

`run_bash` 的危險指令黑名單是「防誤操作」的軟邊界，不是對故意繞過的完整 OS 沙箱。
真正的硬邊界是路徑解析、工具 allowlist、權限等級與 worker 的 Seatbelt 規則。

### 上下文管理與任務續跑

- `explore` 是唯讀探索子代理，自己最多 6 輪，一回合最多派 3 次，回到 parent 的只有最多 6,000 字元筆記。
- 工具結果總量太大時，預設先濃縮成最多 2,000 字元筆記，再清掉較早原文。
- 動作任務在開始與每個工具結果後原子儲存 checkpoint。
- checkpoint 保留契約、已驗證效果、待辦、階段與尚缺事項；不保留 reasoning、原始 stdout/stderr、一般 shell 指令、Web query 或網頁內文。
- 完成契約全部滿足後才清除；停止、逾時、測試失敗都可後續 `/continue`。
- `/resume` 是切換對話；`/continue` 才是續跑 Qwen 未完成任務。

### 隔離可寫 worker

Qwen parent 可把 1 或 2 個互不相依、路徑不重疊的程式修改交給 worker。
這不是「任意多 agent」，有下列硬邊界：

1. workspace 必須是乾淨 Git top-level，有有效 `HEAD`，不能有 tracked、staged 或 untracked 變更。
2. 每個 assignment 有 repo-relative scope；重疊、包含、glob、`..`、symlink escape 與 Git control file 都拒絕。
3. 每個 worker 使用 fresh client 與 detached 暫存 worktree，不直接改 parent。
4. worker 沒有 generic shell、Web、圖片、問使用者、`explore` 或遲迴分工能力。
5. worker 只能在 macOS Seatbelt 內跑辨識出的 Python unittest/pytest；沒有可用沙箱時 fail closed。
6. parent 以 base、scope、manifest、hash 與 patch 結構雙階段驗證，再原子發布整包變更。
7. worker 測試只供診斷；合併後只有 parent `run_tests` 能滿足最終驗證契約。
8. bundle 只能用一次、只活在目前回合，不寫入 checkpoint。
9. 自啟且驗證原生 cap 的 MLX server 最多同時 2 個 request；外部 server 不能驗證時降為 1。

## ccb 功能

### 三種使用介面

| 介面 | 指令 | 特性 |
|---|---|---|
| 網頁統一對話 | `ccb chat [-p PORT] [--no-browser]` | HTTP + SSE，可多分頁同步，預設只綁 `127.0.0.1:8765` |
| 終端統一對話 | `ccb tui [--no-splash]` | curses 全螢幕，與 Web 共用同一個回合引擎 |
| 原生 CLI 切換 | `ccb claude`、`ccb codex` | 啟動前後自動 sync，保留各自原生 TUI 與 session |

Web 與 TUI 共用 `engine.run_turn`，所以自動路由、交接、後端串流、圖片、
完成證據與停止行為是同一份實作，不是兩個日後可能分岔的功能。

TUI 的忙碌狀態顯示在輸入框正上方的單一覆寫列，包含目前階段、整體耗時、
最後更新距今多久與 `/stop` 提示。圖片每 15 秒的 heartbeat 和 step 只更新
這一列，不會永久塞進聊天紀錄。模型回覆期間仍可輸入並預覽下一則草稿；
按 Enter 不會誤送，內容會保留到目前回合結束。`/scope` 等斜線指令仍能執行，
結果會短暫優先顯示在同一列。Qwen 用 `ask_user` 提問時，使用者答案會存成
真正的 user message，因此卡片關閉、畫面重繪或重開對話後仍看得到。

### 上下文交接與對話

- `ccb sync` 增量讀取 Claude Code 與 Codex 的本機 JSONL，把新訊息寫入 `.ai-shared/HANDOFF.md`。
- `state.json` 的水位線防止重複匯入；`HANDOFF.md` 超過 64 KB 時輪替，預設保留最近 32 KB。
- `ccb init` 可選，用於把讀取交接檔的受管指示注入 `CLAUDE.md` 與 `AGENTS.md`。
- Web/TUI 對話以 `.ai-shared/chat/<id>.json` 原子寫入保存，可建立、命名、切換、刪除與匯出多個對話。
- Claude/Codex 保留原生 session id，ccb 只補送各後端沒看過的訊息。
- Qwen HTTP 沒有 session，所以每回合重帶近期有 role 結構的完整歷史。
- `/again [後端]` 可用另一個 AI 重答上一題；`/rewind` 撤回上一輪並把問題放回輸入框。
- `/compact` 把舊訊息替換為摘要且先備份；`/recap` 只產生摘要、不改對話。
- `auto_compact=true` 時在參考視窗達 75% 後自動壓縮。

### 自動路由與提示詞設定檔

內建五個 route 類別：

| 類別 | 預設後端 | 用途 |
|---|---|---|
| `image` | Qwen | 生圖、改圖、海報、插圖、logo |
| `local` | Qwen | 明確要求本機、離線、隱私處理 |
| `find_files` | Claude Sonnet | 尋找檔案、搜尋程式碼位置 |
| `code` | Codex | 寫程式、重構、修 bug、寫測試 |
| `general` | Claude 預設 | 一般問答、討論、規劃 |

`router_backend` 可選 `claude`、`qwen`、`keyword`。Qwen 分類只在模型已載入時使用，
不會為分類一句話額外載入 52 GB。分類失敗或逾時時回退關鍵字。

`route_bias` 的效果：

- `balanced`：依 routes 表。
- `local`：所有類別都改送 Qwen，包括 image。
- `quality` / `fast`：後端不變，只替換 Claude/Codex 模型；Qwen 仍用 `qwen_model_path`。

提示詞設定檔位於 `.ai-shared/prompts/*.md`，單檔最大 20,000 字元。
Qwen 下一則訊息立即生效；Claude/Codex 要等新 session 重讀專案記憶檔。

### 頂層 CLI 指令

| 指令 | 功能 |
|---|---|
| `ccb init` | 建立 `.ai-shared/` 並注入交接說明 |
| `ccb chat [-p PORT] [--no-browser]` | 啟動網頁統一對話 |
| `ccb tui [--no-splash]` | 啟動終端統一對話 |
| `ccb claude [-m MODEL] [ARGS…]` | sync 後啟動 Claude Code，結束後再 sync |
| `ccb codex [-m MODEL] [ARGS…]` | sync 後啟動 Codex，結束後再 sync |
| `ccb sync [--recent [N]] [--quiet]` | 手動增量同步，或重匯最近 session |
| `ccb note "TEXT"` | 寫一則手動交接筆記 |
| `ccb status` | 顯示執行檔、模型與同步狀態 |
| `ccb tools` | 不載入模型就顯示 Qwen 工具、權限、Web 與網路開關 |
| `ccb prompt ...` | 列出、匯入、查看、啟用、停用、刪除提示詞設定檔 |
| `ccb route ...` | 顯示路由、設定 bias/classifier、重設路由表 |
| `ccb watch [-i SECONDS]` | 背景輪詢同步，預設 20 秒 |
| `ccb hook` | 安裝 Claude Code Stop hook |
| `ccb clear` | 歸檔並清空交接檔 |

### TUI 的 40 個斜線指令

| 分組 | 指令 |
|---|---|
| 做事 | `/auto` `/claude` `/codex` `/qwen` `/model` `/again` `/rewind` `/image` `/inpaint` `/jobs` `/cancel` `/stop` `/new` `/resume` `/continue` |
| 上下文 | `/compact` `/recap` `/context` |
| 輸出 | `/copy` `/export` `/search` `/title` |
| 設定 | `/perm` `/sandbox` `/qperm` `/effort` `/scope` `/tools` `/unload` `/settings` `/route` `/prompt` `/bias` `/think` `/mouse` |
| 其他 | `/cost` `/status` `/sync` `/note` `/help` `/quit` |

完整參數、別名、自動補全與快捷鍵見
[使用手冊的斜線指令表](USAGE.md#ccb-tui-的斜線指令)。

## 本機圖片能力

### 模型與參數

| 任務 | 模型 | 預設設定 | 輸入要求 |
|---|---|---|---|
| 文字生圖 | Qwen-Image-2512 8-bit | 8-step Lightning、guidance 1.0、1328×1328 | 具體 prompt |
| 文字／海報生圖 | Qwen-Image-2512 8-bit | 16 步、不掛 LoRA | prompt 有引號文字或海報／logo 語意 |
| 整圖改圖 | Qwen-Image-Edit-2511 8-bit | 8-step 2511 Lightning、guidance 1.0 | 原圖＋修改說明 |
| 整圖改圖 fallback | 同上 | 30 步、guidance 2.5、不掛 LoRA | 手動清空 `image_edit_lora` |
| 遮罩局部改圖 | 同一個 Qwen-Image-Edit-2511 | 8-step Lightning＋每步 latent mask＋final pixel fence | 原圖與同尺寸黑白 mask |

遮罩語意固定是「白色重繪、黑色保留」。原圖與 mask 先做 EXIF 方向正規化，
mask 以 128 為門檻轉二值，尺寸只向右與下補到 16 的倍數，完成後裁回原始大小。

`qwen_masked_edit_runner.py` 每個 scheduler step 都讓白區使用新的生成 proposal，
黑區回到同一 next sigma 的 source latent。VAE 會跨越邊界，所以終圖仍會用
pixel fence 保證黑區和原圖完全一致。bridge 目前固定驗證 mflux 0.19.x；
版本不相容時在載入大型權重前明確失敗，不會退回 FLUX 或假局部改圖。

### 作業排隊、預覽與交付

- 同一 ccb process 只有一個圖片推論 worker，任務依 FIFO 排隊。
- 每件 job 有 id、`queued/running/succeeded/failed/cancelled` 狀態、排隊位置、step/total 與 elapsed。
- TUI 只用輸入框上方的一列原位更新目前 step、總耗時與最後心跳時間；開始、
  記憶體釋放、完成等里程碑才進永久活動紀錄。
- `/cancel <id>` 只取消指定 job；`/stop` 取消目前回合擁有的 job。
- POSIX runner 使用獨立 process group，取消時 TERM 後必要時 KILL，子孫行程消失才啟動下一件。
- `image_preview_enabled=true` 時會發佈單調遞增的完整 PNG。預覽不進對話附件，也不能代替最終成品證據。
- 推論輸出只有成功複製到 `.ai-shared/chat/images/<conversation>/` 後才能聲稱「已顯示」。
- job 狀態只存在目前 process；重啟不續跑 denoising，已成功圖檔仍保留。

### 實測數據

以 M 系列 Mac、128 GB 記憶體的當次環境為準；尺寸、頁快取、其他 MLX 權重與
swap 都會影響耗時，不是 SLA。

| 項目 | 實測 |
|---|---:|
| Qwen-Image-2512，1328×1328、8-step Lightning | 約 127 秒，峰值約 39.3 GB |
| Qwen-Image-2512，768×768、8-step，權重已在頁快取 | 36 秒 |
| Qwen-Image-Edit-2511，1328×1328、30-step base | 2063 秒 |
| Qwen-Image-Edit-2511，1328×1328、8-step Lightning | 451 秒，約 4.57× 加速 |
| Qwen 遮罩改圖，449×446 補邊到 464×448、8-step | 26 秒 |
| 同一遮罩改圖開啟 stepwise preview | 30 秒 |

遮罩實測黑區 158,514 pixels 的 `max_abs_diff=0`；白區 41,736/41,740 pixels
改變。如果 mask 剛好貼住舊物件的抗鋸齒邊緣，那些黑區會依契約原樣保留；
實作遮罩應稍微超出要移除物件的外緣。

## 受控 Web 與網路

### 兩個獨立開關

| 開關 | 開啟的能力 | 不會連帶開啟 |
|---|---|---|
| `qwen_web_access` | `web_search`、`read_webpage`、`download_file` | `curl`、remote Git、套件安裝 |
| `qwen_allow_network` | `run_bash` 的 shell 網路指令 | 受控來源 registry、引用清洗與下載驗證 |

受控 Web 只允許 public HTTPS/443 GET，每次 DNS 與 redirect 都重新驗證，
拒絕 loopback、private、link-local、reserved IP、proxy、cookie、credential、
過大 body 與不支援 MIME。預設搜尋 provider 是無金鑰的 DuckDuckGo HTML，
可能限流或因版面改動失敗。

搜尋摘要只是候選，不是來源證據。使用者要求搜尋、最新資訊或來源時，
至少要成功 `read_webpage` 一個頁面；最終只保留真正讀過的 HTTPS URL。
`download_file` 只在 workspace 原子建立新檔，不覆寫、解壓、開啟或執行，
並可選擇驗證 SHA-256。

## 結構化文件與 MCP

PDF、DOCX、XLSX、PPTX 的格式矩陣、操作 JSON、archive limits，以及 MCP server
設定、protocol lifecycle、approval 與 non-goals，集中在
[精確 token、結構化文件與 MCP](QWEN_TOKENS_DOCUMENTS_MCP.md)。

## 目前還沒有的能力

以下是產品邊界，不是介面被藏起來：

- 沒有 JavaScript browser、網頁點擊、登入、cookie、表單、上傳或 Cloudflare 繞過。
- 沒有 macOS GUI / Computer Use。
- MCP 目前只有 user-configured 本機 stdio；沒有遠端 Streamable HTTP/SSE、OAuth、
  resources/prompts、server sampling/elicitation 或 connector marketplace。
- 文件工具不支援舊版 `.doc/.xls/.ppt`、OCR、PDF 修改、macro、comments、追蹤修訂、
  圖表語意編輯或 pixel-perfect Office rendering。
- 沒有音訊與影片生成；Qwen3.8 視覺入口目前只接圖片。
- 沒有內建 Web canvas 遮罩繪製器；`/inpaint` 目前仍要提供已準備好的同尺寸黑白 mask。
- 沒有人物／衣物自動分割或自動產生初始 mask；這兩項的實作邊界、工作分解與驗收條件見[詳細代辦](MASK_EDITOR_AUTO_SEGMENTATION_TODO.md)。
- 圖片 job 與 writable worker bundle 不能跨 ccb 重啟續跑。Qwen 一般動作 checkpoint 可續跑，但不重播舊 shell 或 worker bundle。
- 可寫 worker 不是通用多 agent 平台；只有最多 2 個明確、獨立、不重疊的程式修改。
- 沒有 Qwen-native Skills／ToolSearch、workspace LSP、agent lifecycle hooks、session branching、
  rich diff／plan approval、NotebookEdit、本機 plugin runtime 或 reviewed durable memory。
  這些能力的依賴、分期與驗收條件見 [Agent 平台擴充待辦](QWEN_AGENT_PLATFORM_TODO.md)。
- 本機 27B 在高歧義、大範圍重構或需要大量工具選擇時，仍不等同於雲端前沿模型。完成契約與動態工具包能降低失敗，不能消除模型能力差異。
- TUI 的 token 分子已用 Qwen tokenizer 精確計數；`context_window_tokens` 仍是可調的
  保守參考視窗，不宣稱等於模型硬上限。helper 不可用時畫面會明確標示估算。

## 驗證狀態

### 自動化測試

- 2026-08-27 最新完整回歸：`1030 tests`，`OK (skipped=4)`，140.787 秒。
- 控制平面另通過 4/4 個觀察對話前綴 replay、16 個評估框架測試，以及 digest 為
  `91c4da79489c79da3091744f49b9128dce0ef3f1a74ba847fe80b12853ccfeb5`
  的 prompt/tool-schema snapshot 比對；真實 Qwen／強模型交叉矩陣尚未執行。
- 自動測試使用 fake Claude/Codex CLI、fake MLX SSE server 與暫存目錄，不載入真權重、不碰使用者資料。
- 圖片環境另直接跑 4 個 Pillow/MLX mask 測試，包括 `(1, 6, 64)` Qwen packed-mask layout。

### 真模型與真圖片

| 驗證 | 結果 |
|---|---|
| Qwen 檔案工具 | `read_file` 問答與離線 shell 拒絕案例均通過 |
| Qwen vision | 純文字、thinking、tool call、tool result 回填、本機路徑圖片、data URI 共 7 類入口驗過 |
| Qwen writable workers | 自啟 MLX cap=2 時實測 peak HTTP streams=2；兩份 patch 原子合併、parent test 通過、replay 拒絕 |
| Qwen token helper | 本機設定的 Qwen tokenizer parity smoke 通過；工具 schema 與 fallback/cache 有自動測試 |
| 結構化文件 | synthetic PDF/DOCX/XLSX/PPTX 的讀取、修改、preservation 與 hostile package 測試通過 |
| MCP | fake stdio server 的 negotiation、pagination、allowlist、approval、call、timeout、result cap、cleanup 測試通過 |
| Qwen 生圖 | 768×768 快取熱身後 36 秒，內容與 prompt 一致 |
| Qwen 整圖改圖 | 1328×1328 的 8-step Lightning 改手勢成功，未指定元素目視保留 |
| Qwen 遮罩改圖 | 裙子改寬褲成功，黑區像素差異為 0，preview 1–8 順序發布 |

### 可重現指令

```bash
python3 -m unittest discover -s tests
PYTHONDONTWRITEBYTECODE=1 \
  ~/Desktop/qwen_2512/.venv/bin/python -m unittest tests.test_image_mask -v
openspec validate add-image-masking-and-previews --strict
openspec validate add-exact-tokens-office-mcp --strict
```

真模型耗時、輸出路徑與每次當場更正的原因見 [測試清單](測試清單.md)。

## 維護對應表

| 功能 | 程式碼真實來源 |
|---|---|
| 預設值與專案覆寫 | `ccb/config.py` |
| 頂層 CLI | `ccb/cli.py` |
| TUI 斜線指令 | `ccb/chat/commands.py` |
| TUI 狀態與畫面 | `ccb/chat/controller.py`、`ccb/chat/tui.py` |
| Web 對話畫面 | `ccb/chat/server.py`、`ccb/chat/static/index.html` |
| Web/TUI 共用回合 | `ccb/chat/engine.py` |
| 自動路由 | `ccb/chat/router.py` |
| 對話與水位線 | `ccb/chat/conversation.py` |
| Qwen 服務生命週期 | `ccb/chat/backends.py` |
| 精確 token 與 image-aware 預檢 | `ccb/chat/tokens.py`、`ccb/chat/token_worker.py`、`ccb/agent/client.py` |
| Agent 主迴圈 | `ccb/agent/loop.py` |
| 完成契約 | `ccb/agent/completion.py` |
| 工具與動態工具包 | `ccb/agent/tools.py` |
| PDF／Office 結構化讀寫 | `ccb/agent/documents.py` |
| MCP stdio discovery/runtime | `ccb/agent/mcp.py` |
| 路徑、權限與 shell 邊界 | `ccb/agent/sandbox.py` |
| 任務 checkpoint | `ccb/agent/checkpoint.py` |
| trajectory/status/outcome/evidence | `ccb/agent/trajectory.py`、`status.py`、`outcome.py`、`evidence.py`、`verifier.py` |
| path ownership/read version | `ccb/agent/ownership.py`、`ccb/agent/read_versions.py` |
| 控制面評估與 snapshot | `ccb/agent/evaluation.py`、`scripts/evaluate_qwen_control_plane.py` |
| Markdown 稽核匯出 | `ccb/chat/export.py` |
| 可寫 worker | `ccb/agent/workers.py`、`ccb/agent/worker_runtime.py` |
| 受控 Web | `ccb/agent/web.py` |
| 圖片 runner | `ccb/imagegen.py`、`ccb/qwen_masked_edit_runner.py` |
| 遮罩正規化與 pixel fence | `ccb/image_mask.py` |
| 圖片 job 生命週期 | `ccb/imagejobs.py` |

變更功能時，應先修改上表對應的程式碼與測試，再更新本文件。
不要把規劃中、已拒絕或只在另一個環境實驗過的功能寫成現況。
