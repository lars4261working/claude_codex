# ccb — Claude-Codex Bridge

讓 **Claude Code**、**Codex** 與本機 **Qwen3.8-27B** 在同一個專案裡
**共享對話上下文**的本機橋接工具。Claude/Codex 沿用 Max Plan
登入；Qwen 則是一個**有工具的本機代理**——能讀檔、改檔、搜尋、
執行指令，以 MLX 在 Mac 上預設完全離線推理。只有你明確開啟受控 Web、
shell 網路或外部 MCP connector 後，資料或網路請求才可能離開這台機器。

切換工具或模型時，**不需要手動複製貼上任何內容**。提供兩種使用方式：

| 方式 | 指令 | 適合 |
|---|---|---|
| **統一對話介面 · 網頁**（推薦） | `ccb chat` | 一個網頁對話視窗，每則訊息自由選 Claude、Codex 或本機 Qwen，上下文自動交接 |
| **統一對話介面 · 終端** | `ccb tui` | 同上但留在命令列（全螢幕 curses），可用 `/qwen` 或 Ctrl+P 切換 |
| TUI 切換流 | `ccb claude` / `ccb codex` | 想用原生 claude/codex 介面時；啟動前後自動同步交接檔 |

## 統一對話介面（ccb chat）

```
┌──────────────────────────────────────────────┐
│  你的訊息A  →  Claude (opus)   回覆…         │
│  你的訊息B  →  Codex (gpt-5.6) 回覆…         │ ← Codex 自動看得到訊息A的脈絡
│  你的訊息C  →  Claude          回覆…         │ ← Claude 自動看得到訊息B的脈絡
│  [自動|Claude|Codex|Qwen本機] [模型▾] [送出]  │
└──────────────────────────────────────────────┘
```

- Claude/Codex 底層走 `claude -p --resume` 與 `codex exec resume`——
  **還是你的 Max Plan 登入，不用 API key**；兩者各有原生 session，
  介面只補「它沒看過的部分」。
- **Qwen 看得了圖**：把圖拖進終端機、路徑跟問題寫在同一則訊息就行
  （`這張圖在說什麼 /path/to/a.png`）。走 `mlx_vlm` 推論後端載完整權重
  （含 27 層 vision tower），實測 51.4 GB —— 比只載語言部分還小一點。
  `qwen_server` 可切回 `mlx_lm` 退成純文字。
- **Qwen 本機模式**：第一次使用時自動啟動 MLX server，載入
  `/Users/lars/Desktop/LLM類/LLM/Qwen3.8-27B`。模型在 ccb 開啟期間常駐，
  不會每句重新載入；預設關閉 thinking，單次模型呼叫上限 2048 tokens
  （工具層開啟後一回合會呼叫模型多次，這不是整回合輸出上限）。
  **寫最終答案的那幾次呼叫另有預算**（`qwen_final_max_tokens`，預設 8192，
  且一律不思考）；真的還是寫不完會自動接續，不會把半句話丟給你。
- **Qwen 工具層**：Qwen 不只是本機聊天，而是**有工具的本機代理**——20 個
  一般工具加 2 個 feature-gated parent worker 工具，涵蓋檔案、patch、Git、
  測試、shell、規劃、探索、圖片、PDF/Office 與 Web；其中
  3 個受控 Web 工具預設關閉。它依 chat / read / coding / image / web 任務只注入
  必要工具；意圖不明才保守使用目前獲准的完整集合。它能實際
  讀寫專案檔案、套用 patch、解析測試結果及生圖。要看很多檔案才答得出來的問題
  可以派 `explore` 唯讀子代理去查，回到上下文的只有一段筆記，主對話不會被
  檔案原文塞爆。
- **精確 token 與 connectors**：對話、system/history 和工具 schema 使用設定的
  Qwen tokenizer/chat template 計數；含圖片時再由 MLX-VLM input-token endpoint
  計入圖片前處理，失敗才明示估算。`read_document`/`edit_document` 可處理
  PDF、DOCX、XLSX、PPTX。MCP 本機 stdio connectors 預設關閉，啟用後仍需固定
  argv、per-server 工具 allowlist 與預設首次確認。完整設定與邊界見
  [專題手冊](docs/QWEN_TOKENS_DOCUMENTS_MCP.md)。
- **Qwen 可寫 worker**：乾淨且有有效 `HEAD` 的 Git 專案，可把一或兩項
  **確定互不相依、路徑不重疊**的修改交給隔離 worker。每個 worker 在同一 base
  的 detached 暫存 worktree 內工作，只交回有界文字 patch；主代理檢查 base、
  scope、hash 與 patch 結構後，才以一次 parent merge 發布，並在主 worktree
  重新跑測試。bundle 只活在當回合、不可續跑或重播；`/stop` 會一併關閉所有
  worker client。最多兩個請求不代表保證兩倍快，外部 MLX 服務若無法驗證原生
  併發限制會保守降成一次一個。worker 的搜尋是 literal-only；測試只在 macOS
  上以 Seatbelt 執行辨識出的 Python unittest／pytest，其他平台或 sandbox
  不可用時 fail closed。
- **Qwen 任務續跑**：需要改檔、測試或改圖的回合會在起始與每個工具邊界保存
  最小化 checkpoint；按 `/stop`、逾時或服務中斷後可用 `/continue` 接著完成。
  checkpoint 只保留完成契約、順序化效果與待辦，不保存思考、原始工具輸出或
  一般 shell 指令；只有修改與驗證都完成才會清除。
- **本機生圖**：`/image <描述>` 用 mflux + MLX 跑 Qwen-Image-2512，1328×1328
  一張約兩分鐘，中文字渲染精準。圖片工作有 id、serial FIFO 與 step/elapsed 進度，
  可用 `/jobs` 查詢、`/cancel` 精準取消；TUI、Web 與 Qwen 工具共用同一個
  process-local manager；取消會清除整個 runner process group，才輪到下一件。
  `/inpaint <原圖> <遮罩> -- <描述>` 沿用 Qwen-Image-Edit-2511 與 8-step
  Lightning，repo 內建 bridge 在每個 denoising step 套用 latent mask：
  **白色重繪、黑色逐像素保留**，一般非 16 倍數照片會先補邊、完成後裁回原尺寸。
  最後還會加一層 pixel fence，確保黑區和原圖完全一致；不會自動下載或
  切換到另一套大型模型。
  `image_preview_enabled` 可選擇開啟逐步 PNG 預覽；mflux 0.19 每一步都會額外做
  全尺寸 VAE decode 並重建 composite，所以在完成真機效能基準前預設關閉。
  自動路由判定「要生圖」時也走本機——
  **畫圖也不必離開這台電腦**。環境在 `image_root`（預設 `~/Desktop/qwen_2512`）。預設權限 `workspace-write`（限制在專案目錄內，破壞性與網路
  指令一律擋下）、預設離線（連網指令一律擋下，維持「對話不離開這台 Mac」
  的承諾）、一個回合最多來回 20 輪「模型→工具→模型」。不開對話也能查
  目前設定：`ccb tools`。完整設定見下方表格，設計細節見
  [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)。
- **自動模式**（預設）：便宜模型判斷意圖後自動路由——找檔案→Claude Sonnet、
  生圖→本機 Qwen、寫程式→Codex，不必每則手動選。
- **Codex 生圖仍可用**：預設 image route 已改走本機 Qwen-Image；
  想用 Codex 內建 imagegen（Max plan、免 API 金鑰）時先手動切到 `/codex`。
- 網頁只綁 `127.0.0.1`，瀏覽器或 VSCode 的 Simple Browser 都能開。
  Host 與 Origin 會驗證精確 loopback hostname、HTTP scheme 與監聽埠；
  `localhost.evil.example`、userinfo 或錯誤埠不會因 localhost 前綴而被放行。
- 對話與生成圖存在 `.ai-shared/chat/`，重開伺服器不會遺失；可多個對話並存。
- **⚙ 設定 面板**：左側欄「＋ 新對話」正下方有一顆「⚙ 設定」按鈕，點開可
  視覺化調整 AI 取向、自動路由、Qwen 工具層與 Claude/Codex 預設權限，改了
  立刻套用，不必切到終端機打指令；細節見
  [docs/USAGE.md](docs/USAGE.md#網頁版的設定面板)。

## TUI 切換流解決的問題

```
沒有 ccb：
  Codex 討論到一半 → 想換 Claude Code → 手動把重點複製貼上 → 麻煩、漏東漏西

有 ccb：
  ccb codex   ← 跟 Codex 工作
  ccb claude  ← 直接切換，Claude 自動接續 Codex 的脈絡
```

## 運作原理

兩個 CLI 本來就會把完整對話記錄在本機：

- Claude Code → `~/.claude/projects/<專案>/​*.jsonl`
- Codex → `~/.codex/sessions/<日期>/​*.jsonl`

ccb 做三件事：

```
┌──────────────┐  讀取新訊息   ┌─────────────────────────┐
│ ~/.claude/…  │ ───────────► │                         │
└──────────────┘   (增量)      │  .ai-shared/HANDOFF.md  │  ← 專案內的共享交接檔
┌──────────────┐  讀取新訊息   │                         │
│ ~/.codex/…   │ ───────────► └───────────┬─────────────┘
└──────────────┘                          │ 開場自動閱讀
                                          ▼
                          CLAUDE.md ──► Claude Code
                          AGENTS.md ──► Codex
```

1. **收割**：`ccb sync` 增量擷取兩個 CLI 的新對話（去掉工具呼叫、系統注入等雜訊），寫進 `.ai-shared/HANDOFF.md`。水位線機制保證同一句話不會匯入兩次。
2. **注入**：`ccb init` 在專案的 `CLAUDE.md` / `AGENTS.md`（兩個 AI 開場自動讀的記憶檔）加入指示：「開工前先讀 HANDOFF.md」。
3. **啟動**：`ccb claude` / `ccb codex` 啟動前先同步、結束後再同步，切換永遠無縫。

> 不需要任何雲端 API key。Claude/Codex 使用已登入的 CLI；Qwen 只透過
> `127.0.0.1` 上的 MLX HTTP 介面傳送文字，不會將對話送離這台 Mac。

## 需求

- Linux / macOS、Python 3.9+（僅標準函式庫，零相依套件）
- 已登入的 Claude Code CLI
- 已登入的 Codex（CLI 或 VSCode 擴充套件皆可；ccb 會自動找到擴充套件內附的執行檔）
- 選用的 Qwen 後端：Apple Silicon、`mlx-lm`、已下載的 MLX 相容權重

## 安裝

```bash
git clone <本倉庫> && cd claude_codex
bash install.sh          # symlink ccb（與 codex）到 ~/.local/bin
```

## 快速開始

跟 `claude` / `codex` 一樣——`cd` 進資料夾直接用，**不必先 init**（首次會自動
在該資料夾建立 `.ai-shared/` 儲存區，只作用於這個資料夾）：

```bash
cd 你的專案
ccb chat                 # 統一對話介面（網頁，自動開瀏覽器）— 大多數情況用這個就夠
ccb tui                  # 或：同樣的統一對話，但留在終端機（全螢幕）
```

在網頁點「**Qwen 本機**」就可開始；終端版輸入 `/qwen`，或按
`Ctrl+P` 選「Qwen · Qwen3.8-27B」。第一句需載入約 54 GB 權重，
所以會比之後的回覆慢，也會讓機器短時變熱；關閉 ccb 後會釋放。

想用原生 TUI 切換流：

```bash
ccb claude               # 用 Claude Code 工作…
ccb codex                # …切到 Codex，它自動知道你剛跟 Claude 講了什麼
ccb claude -m opus       # 切回 Claude 並指定 Opus 模型
```

`ccb init` 現在是**選用**的——只有想讓原生 `ccb claude` / `ccb codex` TUI
**開場自動接續交接**時才需要（它會注入 CLAUDE.md / AGENTS.md 指示 AI 先讀交接檔）；
`ccb chat` 自成一體，不需要。搭配 `ccb hook` 可讓 Claude 每輪對話後自動同步。

想把 init 之前「剛剛講到一半」的對話帶進來：

```bash
ccb sync --recent        # 重新匯入最近一個 session
```

## 指令一覽

| 指令 | 說明 |
|---|---|
| `ccb init` | 初始化專案（冪等，可重複執行） |
| `ccb chat [-p 埠] [--no-browser]` | 統一對話介面（網頁，預設埠 8765） |
| `ccb tui [--no-splash]` | 統一對話介面（終端全螢幕，同 chat 核心；啟動先顯示環境摘要與選單的啟動畫面，`--no-splash` 可略過） |
| `ccb claude [-m 模型] [參數…]` | 同步 → 啟動 Claude Code → 結束後回收對話 |
| `ccb codex [-m 模型] [參數…]` | 同步 → 啟動 Codex → 結束後回收對話 |
| `ccb sync [--recent [N]]` | 手動同步；`--recent` 重匯最近 N 個 session |
| `ccb note "文字"` | 手動寫一則交接筆記 |
| `ccb status` | 顯示執行檔、模型、同步狀態 |
| `ccb tools` | 顯示本機 Qwen 目前開放的工具、權限與網路設定（免開對話、免載入模型） |
| `ccb prompt …` | 管理提示詞設定檔（改變 AI 的取向；`ccb prompt` 看完整用法） |
| `ccb route …` | 檢視或調整「自動」模式的路由取向（`ccb route` 看完整用法） |
| `ccb watch [-i 秒]` | 背景輪詢自動同步（VSCode 工作流） |
| `ccb hook` | 安裝 Claude Code Stop hook（每輪自動同步） |
| `ccb clear` | 歸檔並清空交接檔 |

### ccb tui 的斜線指令

`ccb tui` 內建 40 個以 `/` 開頭的斜線指令，依用途分「做事 / 上下文 / 輸出 /
設定 / 其他」五組；輸入時提示列會列出候選，`Tab` 補全，打錯字會提示
「你是不是要打…」。常用的幾個：

| 指令 | 說明 |
|---|---|
| `/auto` `/claude` `/codex` `/qwen` | 切換後端 |
| `/again` | 換一個 AI 重答上一題 |
| `/model [名稱]` | 設定模型 |
| `/compact` | 壓縮對話（舊訊息換成摘要，會先備份） |
| `/artifact` | 匯入本機已落地的 Claude Artifact（只讀本機檔案，不連網路） |
| `/recap` | 只看摘要、不修改對話 |
| `/copy` | 複製回覆到剪貼簿 |
| `/scope [目錄\|clear]` | 把專案外的目錄加進 Qwen 唯讀範圍 |
| `/unload` | 卸載本機模型釋放記憶體（下次用會自動重載） |
| `/image` | 本機生圖（Qwen-Image，約兩分鐘；別名 `/img`） |
| `/inpaint` | 真正遮罩局部重繪（`<原圖> <遮罩> -- <描述>`） |
| `/jobs` | 查看本機圖片工作佇列、步數與耗時 |
| `/cancel [job-id\|latest]` | 取消指定或最近的圖片工作 |
| `/mouse` | 切換滑鼠（預設開啟：滾輪、拖曳選取即複製、點一下展開思考） |
| `/route` | 檢查自動模式的路由表 |
| `/help` | 顯示完整指令說明 |

完整 40 個指令、參數與別名的表格見
[docs/USAGE.md](docs/USAGE.md#ccb-tui-的斜線指令)。

## 在 VSCode 使用

**方式一（推薦）**：終端機跑 `ccb chat --no-browser`，然後
`Ctrl+Shift+P → Simple Browser: Show → http://127.0.0.1:8765`，
統一介面直接內嵌在 VSCode 裡。

**方式二**：用兩個擴充套件面板，它們讀的是**同一套記憶檔與紀錄**：

1. 開一個終端機跑 `ccb watch`（或安裝 `ccb hook`）。
2. 在 Claude Code 面板與 Codex 面板之間隨意切換。
3. 新開對話會自動讀交接檔；已開著的對話輸入「**讀取交接**」即可補上最新脈絡。

詳見 [docs/USAGE.md](docs/USAGE.md)。

## 模型切換

三個層級，優先序由高到低：

1. **單次**：`ccb claude -m opus`、`ccb codex -m gpt-5-codex`
2. **專案預設**：編輯 `.ai-shared/config.json` 的 `claude_model` / `codex_model`；
   Qwen 使用 `qwen_model_path`
3. **對話中**：CLI 內建指令照常可用（Claude 的 `/model`、Codex 的 `/model`）

## 思考強度（effort）

三個後端各自有「想多深」的旋鈕，`ccb tui` 的 `/effort`、設定浮層（`/settings`）
與網頁設定面板都調得到，改的是同一組設定：

| 後端 | 設定名（預設值） | 可填 | 實際會送出什麼 |
|---|---|---|---|
| Claude | `claude_effort`（`""`） | `low` / `medium` / `high` / `xhigh` / `max` | `claude --effort <值>`；留空＝不帶 `--effort`，用 `claude` 自己的預設 |
| Codex | `codex_effort`（`""`） | `minimal` / `low` / `medium` / `high` / `xhigh` | `-c model_reasoning_effort="<值>"`；留空＝不帶 `-c`，沿用 `~/.codex/config.toml`。模型不支援那一檔會回 400 |
| Qwen | `qwen_reasoning_effort`（`"low"`） | `low` / `medium` / `xhigh` | chat template 的 `reasoning_effort=<值>`；**只有 `qwen_enable_thinking` 開著才會送**，關著時介面會標「未開思考」 |

`ccb claude` / `ccb codex` 這條原生切換流也讀同一份設定，所以「這個專案要想多深」
設一次就到處一致。

**怎麼看目前是多少**：`ccb tui` 底部狀態列的 🧠（auto 模式會一次列出三個後端、
Qwen 沒開思考模式會標「未開思考」）、啟動畫面的 🤖 AI 那行、`/status`；
`ccb chat` 則是輸入列的 🧠 下拉。

**怎麼改**：`/effort` 開一頁清單（每個後端寫出目前值、會送出什麼、可填什麼）、
`/effort high` 改目前這個後端、`/effort codex minimal` 指定後端、
`/effort default` 回到不指定；也可以在 `/settings` 設定浮層或網頁設定面板調。

## Qwen 工具層設定

本機 Qwen 的代理層（`ccb/agent/`）由 `.ai-shared/config.json` 的 `qwen_*`
設定控制，全部可在專案內覆寫：

| 設定名 | 預設值 | 說明 |
|---|---|---|
| `qwen_tools` | `true` | 關閉後退回純聊天模式，Qwen 不會讀檔、改檔、跑指令 |
| `qwen_dynamic_tools` | `true` | 依 chat / read / coding / image 任務只注入必要工具；意圖不明時使用完整集合 |
| `qwen_exact_tokens` | `true` | 用設定模型的 tokenizer/chat template 精確計數；失敗時才明示字元估算 |
| `qwen_tokenizer_timeout` | `5` | tokenizer helper 單次等待秒數 |
| `qwen_permission` | `"workspace-write"` | 權限等級：`read-only`（只讀）/ `workspace-write`（可在專案內寫檔與執行指令，預設）/ `full-access`（解除路徑邊界與危險指令攔截，等同把 shell 交給模型） |
| `qwen_extra_roots` | `[]` | 額外的**唯讀**根目錄，允許在專案外讀取（寫入仍只能在專案內）；也可在對話中用 `/scope <目錄>` 臨時加，差別是 `/scope` 只在本次工作階段生效 |
| `qwen_allow_network` | `false` | 預設離線；開啟後 `curl` / `git clone` / `pip install` 等網路指令才會放行 |
| `qwen_web_access` | `false` | 獨立開啟受控的公開 HTTPS 搜尋、讀頁與下載；不會放行 shell 網路。搜尋 provider 為 best-effort DuckDuckGo HTML |
| `qwen_tool_names` | `[]` | 只開放清單內的工具；空清單＝權限與 capability 允許的工具（20 個一般工具；另有 2 個 feature-gated parent worker 工具） |
| `qwen_mcp_enabled` | `false` | 啟用 user-configured 本機 MCP stdio servers；外部行程可能自行連網 |
| `qwen_mcp_discovery_timeout` | `10` | 每個 MCP initialize/tools-list discovery 的秒數上限 |
| `qwen_mcp_servers` | `{}` | 固定 argv、cwd/env、原始工具 allowlist、approval、timeout/result cap；格式見專題手冊 |
| `qwen_bash_denylist` | `[]` | 專案自訂的指令黑名單（正規表示式），疊加在內建規則之上 |
| `qwen_project_memory` | `true` | 是否把專案根的 `CLAUDE.md` / `AGENTS.md` / `QWEN.md` 載入系統提示詞 |
| `qwen_max_iterations` | `20` | 一個回合最多幾輪「模型→工具→模型」；最後一輪會關閉工具，逼模型給出最終回答 |
| `qwen_turn_timeout` | `900` | 一個回合的牆鐘時間上限（秒） |
| `qwen_tool_output_chars` | `20000` | 單次工具結果回給模型的字元上限（超過取頭尾） |
| `qwen_tool_budget_chars` | `120000` | 一個回合所有工具結果加總的字元預算，用完就強制收尾 |
| `qwen_bash_timeout` | `120` | `run_bash` 的預設逾時秒數（模型可在參數裡調低，上限 600） |
| `qwen_writable_workers` | `true` | 是否開放 parent-only 的隔離可寫 worker；不符合乾淨 Git／獨立 scope 條件時仍會拒絕 |
| `qwen_worker_max_workers` | `2` | 一個 bundle 最多幾個 assignment；程式硬上限永遠是 2 |
| `qwen_worker_patch_chars` | `200000` | 每個 canonical worker patch 的 UTF-8 byte 硬上限（沿用既有 `*_chars` 設定命名）；超過直接失敗，不截斷 |
| `qwen_worker_result_chars` | `300000` | 結構化 worker result 的 UTF-8 byte 硬上限；超過直接失敗 |
| `qwen_worker_timeout` | `900` | 每個 worker 的牆鐘上限（秒） |
| `qwen_worker_request_concurrency` | `2` | worker model request 上限，會夾在 1–2；外部服務未驗證時有效值降為 1 |
| `qwen_worker_stop_join_timeout` | `5` | `/stop` 等待每個 worker thread 結束的上限（秒）；逾時後仍會關閉 client 並清理已記錄 worktree |

> 這些設定只影響 Qwen；Claude/Codex 的權限另由 `claude_permission` /
> `codex_sandbox` 控制（見上方指令一覽）。設計理由（為什麼是硬邊界/軟邊界、
> 為什麼採用靜態 registry 與動態工具包）見 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)。

## 對話壓縮與 TUI 設定

`/compact` / `/recap` 的摘要器，以及 `ccb tui` 的滑鼠行為，由
`.ai-shared/config.json` 的以下設定控制：

| 設定名 | 預設值 | 說明 |
|---|---|---|
| `compact_backend` | `"auto"` | `/compact` `/recap` 用哪個後端跑摘要：`auto` / `claude` / `codex` / `qwen`；`auto`＝本機 Qwen 服務已經載入好就用它（免費、離線、不動 Max 額度），沒載入就不為了摘要另外載入 52 GB 權重，退回 Claude haiku |
| `artifact_import_chars` | `40000` | `/artifact` 單次匯入的字元上限；匯入的文字要跟對話歷史搶 `qwen_history_chars` 的預算，超過就截斷並在訊息裡註明省略了多少 |
| `artifact_roots` | `[]` | `/artifact` 額外的搜尋根目錄；空＝互動式 Claude Code 的專案目錄 |
| `compact_model` | `"haiku"` | 摘要用的模型；空字串＝該後端預設 |
| `compact_keep_recent` | `6` | 壓縮後保留最近幾則原文，其餘進摘要 |
| `tui_mouse` | `true` | `ccb tui` 的滑鼠：滾輪捲動、拖曳選取即複製、點一下展開思考。框選由 ccb 自己做（終端機原生框選會被關掉）；`/mouse` 可關回原生行為 |
| `tui_startup` | `true` | `ccb tui` 啟動時是否先顯示環境摘要與「繼續／開新對話／切換 AI」的啟動畫面；設 `false`（或 `ccb tui --no-splash`）沿用舊行為，直接載入最近的對話 |

> 摘要不需要推理能力，需要的是忠實地不漏掉重點，所以預設優先用已經常駐的本機
> Qwen，其次是便宜快的 Claude Haiku，不必花 Opus/Sonnet 額度。壓縮的資料流、`role="summary"` 在各介面的
> 渲染方式，以及斜線指令的補全/建議機制，見
> [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md#斜線指令與對話壓縮)。

## 提示詞設定檔與自動路由設定

改變 AI 取向（`ccb prompt`）與自動模式的路由（`ccb route`）都由
`.ai-shared/config.json` 控制：

| 設定名 | 預設值 | 說明 |
|---|---|---|
| `prompt_profile` | `""` | 目前套用的提示詞設定檔名稱（空字串＝不套用）。Qwen 下一則就生效；Claude/Codex 要等下一個新 session |
| `router_backend` | `"claude"` | 自動模式的意圖分類器：`claude`（準，每則都打一次雲端）/ `qwen`（離線，僅本機服務已載入時用，否則退回關鍵字）/ `keyword`（不呼叫模型，最快最省、完全離線） |
| `router_model` | `"haiku"` | `router_backend` 為 `claude` 時使用的分類模型 |
| `route_bias` | `"balanced"` | 套在路由結果之上的整體取向：`balanced`（照 routes 表）/ `local`（所有類別盡量用 Qwen，包括生圖）/ `quality`（維持後端但換最強模型）/ `fast`（維持後端但換最省模型） |
| `routes` | 5 個預設類別 | 意圖類別 → `{backend, model, description, keywords}`；`description` 給分類器看（改它就改變分類取向），`keywords` 是分類器不可用時的 fallback；新增類別只要加一個 key |
| `bias_models` | `{quality:{…}, fast:{…}}` | `route_bias` 為 `quality`/`fast` 時，Claude/Codex 各自要換成哪個模型（Qwen 無此設定，取向不影響它用的模型） |

> 完整指令、內建範例與情境範例（例如「所有 AI 回答都簡短一點」「盡量用
> 本機模型省 Max 額度」）見
> [docs/USAGE.md](docs/USAGE.md#自訂-ai-取向提示詞設定檔)；`build_prompt()`
> 怎麼從 `description` 組出分類提示詞、`apply_bias()` 怎麼套用
> `route_bias`，以及提示詞設定檔在三個後端各走哪條路徑，見
> [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)。

## 專案結構

```
claude_codex/
├── bin/ccb                  # 執行檔入口
├── ccb/                     # Python 套件（模組化，每檔一個職責）
│   ├── config.py            #   路徑與設定
│   ├── prompts.py           #   提示詞設定檔（.ai-shared/prompts/*.md）存取層
│   ├── util.py              #   終端輸出小工具
│   ├── markers.py           #   chat 交接前言標記（同步時濾除）
│   ├── agent/               #   本機 Qwen 的代理層（工具、沙箱、迴圈）
│   │   ├── sandbox.py       #     工作區邊界、權限等級、危險指令攔截
│   │   ├── limits.py        #     所有輸出上限與截斷（單一定義處）
│   │   ├── tools.py         #     靜態工具 registry、動態工具包與實作
│   │   ├── documents.py     #     PDF/Office Open XML 有界讀取與安全另存
│   │   ├── mcp.py           #     opt-in MCP stdio discovery 與 per-turn runtime
│   │   ├── web.py           #     受控 HTTPS、SSRF 防護、正文抽取與搜尋 adapter
│   │   ├── checkpoint.py    #     未完成 Qwen 任務的最小化斷點與恢復
│   │   ├── prompt.py        #     系統提示詞、專案記憶、代理狀態列
│   │   ├── client.py        #     mlx_lm server 串流客戶端 + tool_call 解析
│   │   └── loop.py          #     agentic 迴圈（約束 / 驗證 / 糾正 / 收斂）
│   ├── imagegen.py          #   Qwen-Image / Edit / 遮罩改圖同步 runner
│   ├── image_mask.py        #   遮罩正規化、16 倍數補邊與黑區保留合成
│   ├── qwen_masked_edit_runner.py # Qwen per-step latent mask bridge
│   ├── imagejobs.py         #   process-local serial FIFO、進度、取消與 bounded history
│   ├── chat/                #   統一對話介面（網頁 + 終端共用核心）
│   │   ├── conversation.py  #     對話狀態、水位線、交接前言、持久化
│   │   ├── compact.py       #     對話摘要與壓縮（/compact、/recap）
│   │   ├── tokens.py        #     Qwen tokenizer/chat-template 精確計數與 fallback
│   │   ├── token_worker.py  #     在 MLX venv 常駐的 tokenizer helper
│   │   ├── backends.py      #     Claude / Codex CLI 與本機 Qwen MLX adapter
│   │   ├── router.py        #     自動模式意圖分類（設定驅動：routes/router_backend/route_bias）
│   │   ├── engine.py        #     回合引擎（chat/tui 共用：路由→交接→串流→生圖）
│   │   ├── server.py        #     網頁前端：HTTP + SSE + 圖片服務
│   │   ├── controller.py    #     終端前端核心（可測試，無 curses）
│   │   ├── commands.py      #     斜線指令註冊表（說明/補全/錯字建議同一份真相）
│   │   ├── inputbuffer.py   #     多行輸入 + 游標（CJK-aware，可測試）
│   │   ├── skills.py        #     列舉各後端內建 skill
│   │   ├── tuiview.py       #     終端渲染輔助（CJK 寬字元換行）
│   │   ├── tui.py           #     終端前端：curses 檢視層 + 彈出選單
│   │   └── static/          #     網頁前端單檔
│   ├── context.py           #   HANDOFF.md 管理（追加 / 輪替 / 歸檔）
│   ├── claude_source.py     #   Claude Code 紀錄擷取
│   ├── codex_source.py      #   Codex 紀錄擷取
│   ├── sync.py              #   增量同步與水位線
│   ├── launcher.py          #   CLI 啟動器
│   ├── initproj.py          #   專案初始化
│   ├── hooks.py             #   Claude Stop hook 安裝
│   └── cli.py               #   指令分派
├── tests/                   # 測試套件（unittest，零模型呼叫）
├── templates/               # 注入 CLAUDE.md / AGENTS.md 的模板
│   └── prompts/             #   內建提示詞設定檔範例（簡潔／教學／嚴謹／離線優先）
├── docs/
│   ├── ARCHITECTURE.md      # 架構與設計決策
│   └── USAGE.md             # 詳細使用手冊與 FAQ
└── install.sh               # 安裝腳本
```

## 測試

```bash
python3 tests/run_all.py
```

目前自動探索共 930 個測試，最新完整回歸 `OK (skipped=4)`。
自動測試**完全不呼叫真實模型、不碰你的真實資料**：
後端用假 CLI / 假 MLX SSE server（可模擬慢速串流、大量 stderr、非零退出、
resume 失敗、暫時性連線錯誤、SIGTERM 忽略等），來源目錄一律指向暫存目錄。
涵蓋交接水位線、HTTP/SSE、busy 單工、輪替、損壞檔容錯、指令組裝、停止與
SIGKILL 升級、自動路由、生圖儲存與服務、路徑穿越防護、終端 controller
狀態機、多行輸入游標、skill 列舉、CJK 換行、TUI 啟動/退出、本機 Qwen 的
工具層（沙箱路徑邊界、危險/網路指令攔截、agentic 迴圈收斂）等。

## 文件

- [docs/QWEN38_CCB_FEATURES.md](docs/QWEN38_CCB_FEATURES.md) — Qwen3.8 與 ccb 現況能力、設定、邊界與驗證總覽
- [docs/QWEN_TOKENS_DOCUMENTS_MCP.md](docs/QWEN_TOKENS_DOCUMENTS_MCP.md) — 精確 token、結構化文件與 MCP 的設定、安全邊界與範例
- [docs/MASK_EDITOR_AUTO_SEGMENTATION_TODO.md](docs/MASK_EDITOR_AUTO_SEGMENTATION_TODO.md) — TUI／Web 遮罩繪製、自動人物／衣物分割的詳細實作代辦與驗收條件
- [docs/QWEN_AGENT_PLATFORM_TODO.md](docs/QWEN_AGENT_PLATFORM_TODO.md) — 參考 Claurst／Claw Code 盤點後整理的 Agent 平台分期待辦、依賴、安全邊界與驗收條件
- [docs/USAGE.md](docs/USAGE.md) — 詳細使用手冊：工作流、情境範例、FAQ、疑難排解
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — 架構說明：資料流、檔案格式、設計決策
