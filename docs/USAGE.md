# 使用手冊

> 想先掌握目前已實作的範圍，請看
> [Qwen3.8 與 ccb 功能總覽](QWEN38_CCB_FEATURES.md)。本文聚焦實際操作方法。

## 目錄

- [安裝與初始化](#安裝與初始化)
- [統一對話介面 ccb chat](#統一對話介面-ccb-chat)
- [自訂 AI 取向（提示詞設定檔）](#自訂-ai-取向提示詞設定檔)
- [調整自動路由](#調整自動路由)
- [三種工作流](#三種工作流)
- [模型切換](#模型切換)
- [情境範例](#情境範例)
- [指令參考](#指令參考)
- [FAQ 與疑難排解](#faq-與疑難排解)
- [已知限制](#已知限制)

---

## 安裝與初始化

```bash
cd claude_codex          # 本倉庫
bash install.sh
```

`install.sh` 做的事：

- symlink `bin/ccb` → `~/.local/bin/ccb`
- 若 `codex` 不在 PATH：自動找 VSCode Codex 擴充套件內附的執行檔並 symlink
  （所以就算你只裝了 VSCode 擴充套件、沒裝過 CLI，終端機也能直接打 `codex`）

之後在**每個要用的專案**做一次：

```bash
cd 你的專案
ccb init
```

`ccb init` 做的事（冪等，重複執行只會更新）：

| 動作 | 說明 |
|---|---|
| 建立 `.ai-shared/HANDOFF.md` | 共享交接檔 |
| 建立 `.ai-shared/config.json` | 專案設定（預設模型、大小上限） |
| 建立 `.ai-shared/.gitignore` | `state.json` 與 `archive/` 不進版控 |
| 注入 `CLAUDE.md` | 加一段 `<!-- ccb:begin/end -->` 區塊，指示 Claude 開場讀交接檔 |
| 注入 `AGENTS.md` | 同上，給 Codex |
| 基準線化既有紀錄 | 舊歷史不匯入，之後只收新對話 |

> `HANDOFF.md` 要不要進版控由你決定：個人專案建議 ignore，
> 團隊共用交接則可以 commit。

---

## 統一對話介面 ccb chat

**大多數情況下用這個就好**——它把「切換工具」變成「切換一個按鈕」：

```bash
cd 你的專案
ccb chat            # 啟動並自動開瀏覽器（http://127.0.0.1:8765）
ccb chat -p 9000    # 換埠
ccb chat --no-browser
```

### 介面說明

- **後端切換**：輸入框上方的 `Claude / Codex / Qwen 本機` 按鈕，
  每則訊息都可以換。
- **模型**：旁邊的輸入框（有建議清單，也可自己打）；留空 = 該 CLI 的預設模型。
  每個後端會記住你上次選的模型。
- **權限**（選 Claude 時）：唯讀 / 可編輯檔案 / 全自動——對應 `--permission-mode`。
- **沙箱**（選 Codex 時）：唯讀沙箱 / 可寫入工作區 / 完全存取——對應 `-s`。
- **停止**：回覆進行中可隨時中止。
- **側欄**：多個對話並存、切換、刪除；對話存在 `.ai-shared/chat/`，重啟不遺失。

### 終端版的設定面板

`ccb tui` 沒有滑鼠可點的按鈕，設定的入口有兩個：

- **啟動畫面**最後一項 `⚙ 調整設定…`
- 對話中隨時輸入 `/settings`（也可用 `/set` 或 `/config`）

打開後是一份清單，`↑↓` 選、**Enter 直接切到下一個值**，Esc 關閉。
不會每改一項就關閉——調設定通常要連調好幾項。

```
設定（↑↓ 選，Enter 切換下一個值，Esc 關閉）
改動立刻套用並寫進 .ai-shared/config.json，只影響這個資料夾
────────────────────────────────────────────────────
▶ AI 取向　（無）
  自動路由取向　balanced（照路由表）
  意圖分類器　claude（準，每則打雲端）
  Qwen 工具　啟用（可讀檔改檔跑指令）
  Qwen 權限　workspace-write
  Qwen 網路　禁止（對話不出本機）
  Qwen 專案記憶　載入（讀 CLAUDE.md / AGENTS.md）
  Claude 權限　acceptEdits
  Codex 沙箱　workspace-write
  滑鼠　　　開：滾輪＋拖曳複製＋點開思考
```

其中「Claude 權限」「Codex 沙箱」「滑鼠滾輪」除了寫進設定檔，也會**立刻套用到
目前這個工作階段**（例如切換滑鼠滾輪會馬上改終端機的回報模式）。

單獨調某一項也可以用專屬指令：`/prompt`、`/bias`、`/qperm`、`/perm`、`/sandbox`、`/mouse`。

### 網頁版的設定面板

左側欄「＋ 新對話」**正下方**有一顆「⚙ 設定」按鈕——找不到設定入口的話
看這裡。點開是一個浮層面板，由上到下共四區：

- **AI 取向**：下拉選提示詞設定檔（內建範例會標「（內建）」）；下方的說明
  文字會依有沒有選取而變，選了取向後會提醒「Qwen 下一則訊息就生效；
  Claude／Codex 是寫進 CLAUDE.md／AGENTS.md，要等它們開新 session 才讀得
  到」——跟下一節提到的時間差是同一件事。
- **自動路由**（「自動」模式才會用到）：整體取向（`balanced` / `local` /
  `quality` / `fast`，各自附一句說明）、意圖分類器（`claude` / `qwen` /
  `keyword`）、以及一張唯讀的路由表（類別｜後端·模型｜描述）。沒有任何
  類別會路由到 Qwen 時，表格下方會跳出紅字警告。
- **本機 Qwen 的工具層**：工具開關、權限（`read-only` / `workspace-write` /
  `full-access`）、網路（禁止／允許）、專案記憶（是否載入 CLAUDE.md／AGENTS.md／QWEN.md）、每回合上限（1–40 輪）。選
  `full-access` 或允許網路時，同樣會跳出紅字警告，講清楚各自解除了哪個
  安全邊界。
- **Claude / Codex 的預設權限**：這裡改的是**預設值**；輸入框上方的
  權限／沙箱選單仍可就單次對話覆寫，不會被這裡蓋掉。

行為上幾點：

- **沒有「儲存」按鈕**——每個欄位一改就直接送出、立刻套用，少一個容易忘記
  按的步驟；成功或失敗訊息顯示在面板最下面。
- 全部寫進 `.ai-shared/config.json`，只影響目前這個資料夾/專案。
- 多分頁同時開著 `ccb chat` 時，其中一頁改了設定，其他頁**如果正開著這個
  面板**會自動重新讀取、同步顯示；沒開面板的分頁不受影響。
- 關閉方式三種：面板右下角「關閉」、點浮層外的暗色背景、或按 `Esc`。

CLI／TUI 那條路（`ccb prompt`、`ccb route`、`/prompt`、`/bias`）完全沒被
取代，兩邊改的是同一份 `config.json`，用哪邊看當下手邊有沒有開瀏覽器。

### 自動模式（免自己選後端）

輸入框上方選「**自動**」(預設),就不必每則手動選後端+模型。系統會先判斷
你這句話的意圖(預設用 Claude Haiku 分類,花極少額度),再自動路由:

| 意圖 | 路由到 | 例子 |
|---|---|---|
| 找檔案/搜尋 | **Claude Sonnet** | 「server.py 在哪」「列出所有測試檔」 |
| 生圖/海報 | **Qwen（本機）** | 「畫一張貓咪海報」「生成一個 logo」 |
| 寫程式/重構 | **Codex** | 「重構這個函式」「修這個 bug」 |
| 本機/離線/隱私 | **Qwen（本機）** | 「這份不要外傳,用本機模型看」「離線處理就好」 |
| 其他問答 | Claude 預設 | 「解釋一下這個專案」 |

每則訊息上方會顯示 `🧭 自動路由 → Qwen（模型分類 → image）`,讓你知道它判斷成什麼。
分類器若逾時/不可用,會退回關鍵字判斷,絕不卡住。

想新增/調整分類、換分類器、或整體偏好用本機模型,見下一節
[調整自動路由](#調整自動路由)。

### AI 生圖（預設走本機 Qwen）

自動模式的 `image` 類別預設路由到 Qwen，交由本機 Qwen-Image
進行文字生圖或圖片編輯。也可以直接用 `/image <描述>` 提交圖片工作；
用 `/inpaint <原圖> <遮罩> -- <描述>` 做真正遮罩局部重繪。產出圖會複製到
`.ai-shared/chat/images/`，重開瀏覽器仍看得到。

Codex 的 imagegen 仍然可用：先手動切到 `/codex`，再請它生圖，就會使用
Codex 內建的 imagegen 技能（Max plan、不需要 API 金鑰）。這是手動選擇，
不是目前自動路由的預設。

### 本機 Qwen3.8-27B（MLX）

這台 Mac 的預設路徑已設好：

```text
模型  /Users/lars/Desktop/LLM類/LLM/Qwen3.8-27B
Python /Users/lars/Desktop/LLM類/mlx-lm/bin/python
```

網頁點「Qwen 本機」後直接送出，終端版則用 `/qwen` 或 Ctrl+P。
首次訊息會自動啟動只綁定 `127.0.0.1:8766` 的 `mlx_lm server`，
權重載入後會在這個 ccb 行程內常駐；因此第一句會慢，之後不必每次重載。
關閉 ccb 後，它自動停止所啟動的 MLX 服務。

Qwen 現在不只是離線聊天，而是**有工具的本機代理**——預設會自己讀檔、
改檔、搜尋、跑指令，細節見下一節「Qwen 工具層怎麼用」。

為避免長時間停不下來，預設為：

- `qwen_enable_thinking: false`：不輸出長篇思考。
- `qwen_max_tokens: 2048`：**單次模型呼叫**最多生成的 tokens 數。工具層
  開啟後一個回合會呼叫模型多次（模型→工具→模型…），所以這不是整回合的
  輸出上限。
- `qwen_final_max_tokens: 8192`：**寫最終答案**的那幾次呼叫的獨立上限
  （關工具逼結論、熔斷、補救、續寫）。工具輪只要吐一個工具呼叫，2048 綽綽
  有餘；收尾這一次要寫整篇結論，跟工具輪共用小預算就會被腰斬。這幾次也
  **一律關閉思考**——思考跟答案共用同一個上限。被砍斷時迴圈會自動接續
  最多 2 次。
- `qwen_max_iterations: 20`：一個回合最多來回 20 輪「模型→工具→模型」，
  最後一輪會強制關閉工具、逼模型直接給出最終回答。
- `qwen_image_max_edge: 1536`：送給本機 Qwen 看的圖，長邊超過就先縮一份**副本**
  再送（原檔絕不更動）。手機照片 4032×3024 的視覺 prefill 約 11,844 個 token，
  壓到 1536 只剩 1,728（**-85.4%**），而截圖上的字仍讀得到；上限以內的圖完全
  不碰。想看原圖時在訊息裡講「原圖」「原始解析度」「不要縮」，**這一則**就不縮。
  活動列一定會寫出實際送出去的尺寸，縮不動時也會明講是以原尺寸送出。
- `qwen_vision_digest: true`：第一次看完一張圖之後會記下一段有界描述；之後的
  追問若不需要真圖，就改附那段描述而不重送原圖（一張手機照片重送一次就是
  約 11,844 個視覺 token）。**每次這樣做都會在活動列講出來**；問到細節、
  位置、顏色、圖上文字，或說「再看一次」，就會自動改回附真圖。設成 false
  完全恢復「每次追問都重附原圖」。
- `qwen_history_chars: 240000`：每回合重帶近期完整對話，但設保守字元上限。
- `qwen_history_tokens: 0`、`qwen_context_tokens: 0`：設成大於 0 就改用
  **模型自己的 tokenizer** 計價，對應的字元上限退居沒有 tokenizer 時的
  fallback。字元其實一律高估 token 數（程式碼對話高估到 142%），實測見
  [字元 vs token](benchmarks/context-budget-units-v1/README.md)。
- 回覆中仍可點「停止」或用 `/stop`；只中斷這一回合，已載入模型保留。

### Qwen 工具層怎麼用

工具層預設開啟（`qwen_tools: true`），不需要額外設定就能用。實際情境：

| 你說 | Qwen 會做的事 |
|---|---|
| 「幫我看看 ccb/cli.py 有哪些指令」 | 自己呼叫 `read_file` 讀該檔，直接回答，不用你貼程式碼 |
| 「ccb 專案裡哪裡有處理 session_id 的程式碼」 | 呼叫 `search_text` / `glob_files` 找，回報檔案與行號 |
| 「跑一下測試」 | 優先呼叫 `run_tests` 自動辨識 runner，回報結構化通過／失敗數 |
| 「幫我把這個函式的錯誤訊息改成中文」 | 先 `read_file` 確認實際內容，再用 `apply_patch` 或 `edit_file` 修改 |
| 「把互不相依的 parser 與 renderer 修正分給兩個 worker」 | 先檢查乾淨 Git 與不重疊 scope，在隔離 worktree 產生兩份 patch，經 parent 明確 merge 後再於主 worktree 測試 |
| 「搜尋官方網站目前的最新版本並附來源」 | 能力開啟時先 `web_search`，再 `read_webpage` 讀真實來源；沒讀到就不能宣稱已查證 |

回合進行中，畫面上會即時顯示一行行的活動列，例如：

```
⚙ read_file ccb/cli.py
⚙ search_text build_system_prompt
⚙ run_tests python3 tests/run_all.py
```

`⚙` 後面是工具名稱與參數摘要（路徑、搜尋樣式、指令內容的前幾十字），
讓你不必等回合結束就知道它正在做什麼。

一般靜態 registry 共 20 個工具：`read_file`、`write_file`、`edit_file`、
`apply_patch`、`list_dir`、`glob_files`、`search_text`、`git_status`、
`git_diff`、`run_tests`、`run_bash`、`todo`、`ask_user`、`explore`、
`generate_image`、`read_document`、`edit_document`、`web_search`、
`read_webpage`、`download_file`。另有
2 個只在功能啟用且 backend 具備生命週期控制時才提供給 parent 的工具：
`run_writable_workers`、`merge_worker_patches`。三個 Web 工具另受
`qwen_web_access` 控制且預設關閉。預設開啟 `qwen_dynamic_tools`，每回合依
chat / read / coding / document / image / web 意圖只把必要 schema 送給模型；
意圖不明才退回目前 capability 允許的完整集合。啟用 MCP 時，通過固定設定、
schema 驗證與 allowlist 的 namespaced 工具才會依意圖附加；完整文件與 connector
用法見 [Qwen 精確 token、結構化文件與 MCP](QWEN_TOKENS_DOCUMENTS_MCP.md)。
預設權限是 `workspace-write`
（只能在專案目錄內讀寫、執行指令；破壞性指令如 `rm -rf` / `sudo` /
關機，以及網路指令如 `curl` / `git push` / `pip install` 一律被安全規則
擋下）。同一輪最多執行 4 個工具呼叫、整個回合最多來回
`qwen_max_iterations`（預設 20）輪；單次工具輸出與整回合工具輸出都有
字元上限，超過會自動截斷並提示「已省略」，避免把本機模型的注意力灌爆。

#### 隔離可寫 worker 的使用邊界

`run_writable_workers` 只接受一或兩個明確 assignment、每項的 repo-relative
檔案／目錄 scope，以及 parent 對「彼此獨立」的明確確認。專案必須是乾淨 Git
worktree 且有有效 `HEAD`，而且 workspace 必須就是 Git top-level；untracked、staged 或 tracked 修改都會在建立 worker
以前被拒絕。相同、包含、glob、`..`、symlink escape、`.git`、`.gitattributes`、
`.gitignore` 與 `.ai-shared` scope 也會拒絕；Git control files 必須由 parent
串行處理。共用介面決策、migration 順序、generated file 或 test fixture
的工作即使路徑不同仍應由 parent 串行完成。

worker 一律在 ccb 建立的 detached 暫存 worktree 內執行，沒有額外讀取根目錄、
網路、generic shell、生圖、問使用者、`explore` 或遞迴 delegation 權限；
`search_text` 把 pattern 當成 literal，不執行模型提供的正規表示式。`run_tests`
只在 macOS 且 `/usr/bin/sandbox-exec` 可用時接受 Python unittest／pytest，會在
Seatbelt 中禁止網路、fork／額外 exec、checkout 寫入、Git metadata 與環境秘密，
並持續排空但只保留有界輸出；其他平台、runner 或 sandbox 不可用時直接拒絕。
worker 測試結果只供診斷；只有 `merge_worker_patches`
成功改到主 worktree 後，parent 再跑出的成功測試才算完成證據。worker 回傳的
patch 會獨立拒絕 deletion、rename/copy、binary、mode、symlink/submodule、越界
或未宣告路徑，全部通過後才整包一次發布；任何一步失敗都不發布部分成果。

bundle 是不可猜、single-use、只存在目前回合記憶體裡的 id，不寫進 checkpoint；
ccb 重啟、換回合或嘗試 merge 一次後就不能重播。合併在發布到 main 前仍可因
`/stop` 終止；一旦開始原子 apply，就會完成驗證或 rollback，再回報取消。
`/stop` 會關閉 parent 與全部 worker client、有限時間等待 thread，並只清理由
ccb 記錄的暫存 worktree。若本回合仍在首次載入模型，stop event 也會喚醒啟動
輪詢並終止本次尚未就緒的 ccb-owned server；既有健康或外部服務不會被誤殺。
自啟 `mlx_lm`／`mlx_vlm` 服務的 request cap 固定不超過 2；外部 server 無法
驗證時保守 serial。兩個 worker 會回報實測耗時，但不保證線性加速。

不想開對話、也不想等模型載入，直接在終端機執行 `ccb tools` 就能看到目前
專案的工具層設定：啟用狀態、權限模式、受控 Web／shell 網路是否放行、每回合上限，以及
每個工具目前是 ✓ 可用還是 ✗ 被擋（附原因，例如「權限不足」）。

#### 受控 Web 與 shell 網路不是同一個開關

`qwen_web_access: true` 只提供三個原生工具：搜尋、讀公開 HTTPS 靜態頁、下載一個
有大小上限的新檔。它只允許 HTTPS/443，會逐次驗證 DNS 與 redirect、拒絕 localhost／
私網、環境 proxy、cookie、認證、壓縮 body 與過大回應；網頁文字會標成不受信任資料。
搜尋結果只是候選，真正的 citation 必須來自成功的 `read_webpage`。預設搜尋 adapter
是 DuckDuckGo HTML，沒有 SLA，遇到 CAPTCHA、限流或版面改動會乾淨失敗。
「搜尋／查一下」與 `search for` / `look up`，或明確要求來源／連結／
references，都會建立已讀來源義務；但「搜尋 app.py」、「查工作區 config」、
`List references in README.md` 這種明確本機目標仍走檔案工具。同一句另有
「網路／官方／最新」、online/current/official 或 HTTPS URL 才升為 Web。
若要求「下載後摘要／說明」，完成條件會同時要求檔案落地與成功讀頁；
純 binary 下載則不會被強迫當成可讀網頁。

模型在串流階段打出的 URL 先保持不可點；只有終態驗證後、在已讀
source registry 裡的 HTTPS 來源才會變連結。程式碼區塊或行內程式碼裡的
Markdown URL 始終只是 literal code，不會被 UI 重新變成可點引用。

`qwen_allow_network: true` 則會放行 `curl`、remote Git、套件安裝等 shell 網路，權力
大得多。只想查文件時開前者即可，不必開後者。受控 Web 不含 JavaScript browser、
登入/cookie、Cloudflare 繞過、表單、上傳或 PDF/Office 解析。
取消在 request 前與 body chunk 間生效；若當下正卡在系統的 DNS、connect、
TLS 或 read call，最壞要等該 socket timeout，不是硬即時搶佔。

完整的設定項與設計理由見 [README.md](../README.md#qwen-工具層設定) 與
[docs/ARCHITECTURE.md](ARCHITECTURE.md#本機-qwen-的代理層)。

### 終端版：ccb tui

不想開瀏覽器（例如 SSH 進遠端機、或純鍵盤工作流），用 `ccb tui` 得到**同一套**
統一對話，但在終端機全螢幕跑：

```bash
ccb tui
```

它跟 `ccb chat` 共用同一個回合引擎，所以自動路由、跨後端交接、生圖行為完全一致。

### 啟動畫面

`ccb tui` 開啟時（進到對話畫面前）預設會先顯示一個浮層，讓你動手之前
先看清楚「現在在哪個資料夾、用哪個 AI、要接哪個對話」：

```
ccb tui（↑↓ 選，Enter 確定，Esc 直接開始）
──────────────────────────────────────────────────
📁 專案    /Users/lars/Desktop/LLM類/claude_codex
🤖 AI      自動路由（find_files→Claude·sonnet、image→Qwen、
           code→Codex、general→Claude）
💬 對話    12 個，最近：「Qwen 工具層設計」（8 則 · 5 分鐘前）
👁 唯讀範圍  /Users/lars/Desktop/筆記
💾 交接檔  3.2 KB · 1 小時前
──────────────────────────────────────────────────
▶ 繼續上次對話：「Qwen 工具層設計」（8 則 · 5 分鐘前）
  開一個新對話
  選擇其他對話…（還有 11 個）
  切換 AI…（目前：自動）
```

上半部是環境摘要，內容依目前模式連動、不會把所有東西都塞給你看：

- **📁 專案**：目前作用在哪個資料夾。
- **🤖 AI**：目前用哪個後端與模型。auto 模式會列出目前的路由表（哪一類
  問題送去哪個後端／模型），路由表裡完全沒有 Qwen 時會多一行 ⚠ 提醒；
  手動模式則顯示該後端目前的細節——Claude 顯示權限模式、Codex 顯示
  沙箱模式、Qwen 顯示工具權限／是否可連網／工具數。
- **💬 對話**：一共幾個對話、最近一個是哪個（含則數與「幾分鐘前」）；
  還沒有任何對話時顯示「（還沒有任何對話）」。
- **👁 唯讀範圍**：只在有設定時才出現，列出目前生效的 `/scope` 額外
  唯讀目錄（`.ai-shared/config.json` 的 `qwen_extra_roots` 加上本次
  工作階段用 `/scope` 臨時加的）。
- **💾 交接檔**：`.ai-shared/HANDOFF.md` 的檔案大小與上次更新時間；
  檔案還不存在時不顯示這一行。

下半部是可選的動作，永遠是「最省事的排最前面」：

1. **繼續上次對話** — 目前對話已經有內容時，Enter 直接接續它；如果
   目前剛好是一個空白對話（例如上次選了「開新對話」就離開了），這一項
   會變成**「繼續最近的對話」**，改指向最近一個真正有內容的對話。
2. **開一個新對話** — 開一個全新的空對話；如果目前本來就是空白對話，
   這一項會變成**「使用目前的空白對話」**，不會平白多開一個。
3. **選擇其他對話…** — 只在還有其他對話時出現，選了會直接打開對話
   清單浮層（跟 `Ctrl+L` 一樣）。
4. **切換 AI…** — 打開後端／模型選單（跟 `Ctrl+P` 一樣）。

**操作**：`↑↓` 選、`Enter` 確定；**`Esc` 直接開始**——不做任何選擇，
沿用目前已載入的對話與後端，等同這個畫面沒出現過。

**關掉它**：把 `.ai-shared/config.json` 的 `tui_startup` 設成 `false`，
或啟動時加 `ccb tui --no-splash`，兩者都會回到舊行為：直接載入最近的
對話，不顯示這個畫面。

**彈出選單（快捷鍵）**

| 快捷鍵 | 功能 |
|---|---|
| `Ctrl+P` | **模型選單**：↑↓ 選「自動 / Claude / Codex / Qwen3.8-27B」，Enter 確定 |
| `Ctrl+K` | **skill 選單**：列出目前後端的內建 skill（Claude 模式列 Claude 的、Codex 模式列 Codex 的），選了就把「請使用 X skill」帶進輸入框 |
| `Ctrl+L` | **對話清單**：↑↓ 切換舊對話、`d` 刪除、選「＋ 新對話」 |
| `Ctrl+O` | 用系統看圖程式開最新生成圖 |

**輸入與編輯**

| 操作 | 按鍵 |
|---|---|
| 送出 | `Enter` |
| 換行（多行訊息） | `Ctrl+J` |
| 游標移動 | ←→ 、`Ctrl+A`/`Ctrl+E`（行首/行尾）、↑↓（多行間） |
| 刪除 | `Backspace` / `Delete`；`Ctrl+U` 清空 |
| 捲動歷史 | `PgUp` / `PgDn`（暫停自動貼底，回到底自動恢復）；滑鼠滾輪（`/mouse` 關掉就沒有） |

模型回覆或算圖期間，輸入框仍可正常編輯並看見草稿。這時按 `Enter` 不會把一般
訊息插進正在執行的回合，也不會清掉草稿；等本回合完成後再按一次即可送出。
若 Qwen 正在用 `ask_user` 等答案，`Enter` 則會立刻送出答案，並把那則回答永久
保留在對話裡。其他忙碌階段仍可送 `/stop`、`/scope` 等斜線指令；正在等
`ask_user` 時任何一行（即使以 `/` 開頭）都會被視為答案。

**指令**（打 `/` 開頭，跟一般訊息一樣直接送出，不必額外觸發）

一共 41 個，分「做事 / 上下文 / 輸出 / 設定 / 其他」五組，輸入時有補全與錯字建議；
完整表格見下一節 [ccb tui 的斜線指令](#ccb-tui-的斜線指令)。常用的幾個：

`/auto` `/claude` `/codex` `/qwen` 切後端 · `/model <名稱>` 設模型 · `/again` 換一個 AI 重答
· `/compact` 壓縮對話 · `/copy` 複製回覆 · `/perm` 切 Claude 權限 · `/sandbox` 切 Codex 沙箱
· `/effort` 調思考強度（三個後端都可以）
· `/image` `/jobs` `/cancel` 管理圖片工作 · `/new` `/stop` `/help` `/quit`。

**底部版面**

```
─ ⠹ 圖片 img-00a2d3069b13：4/8 步 · 5m12s · 最後更新 12s前 · /stop 停止 ──
❯ 你的輸入…
────────────────────────────────────
  [Qwen 本機·Qwen3.8-27B] · ⏱ 12m · 🧮 對話精確 8.2k/120.0k (6%) · 🪙 累計 in 45.2k · out 3.1k · ↻ 上回合 in 33.8k · 回合 5
  Enter送出 · Ctrl+J換行 · Ctrl+P模型 · Ctrl+K skill · Ctrl+L對話 · Ctrl+O圖 · /help
```

- 輸入框上方是單一**即時工作列**：顯示目前階段、整體耗時、最後一次真實
  進度距今多久與停止方式。圖片 heartbeat 與 step 在原地更新，不會每 15 秒
  往聊天紀錄新增一行；若很久沒有事件，`最後更新 …前` 能區分慢步驟與失去回報。
- `/scope` 等指令結果會短暫覆蓋即時工作列，再自動回到原本進度；因此忙碌時
  執行指令也有立即反應。最底的快捷提示仍常駐。
- 狀態列顯示：目前後端·模型、已用時間、權限/沙箱、本次工作階段的
  token 累計（in/out）、上回合 input、Qwen tokenizer 精確對話 context（helper
  不可用時明示估算）、費用估計、回合數。
- **額度**：`📊 5h 剩 …` 是 Claude 真實回報的 5 小時窗重置倒數（跑過 Claude 才會出現）；
  被擋或進入 overage 時會顯示 `⚠`。注意：Claude 的 `-p` 模式**只給重置時間與狀態、
  沒有百分比**，也沒有 7 天窗；Codex 完全不提供額度資訊——所以做不出 Claude Code
  那種 `5h 8% · 7d 27%` 百分比條（沒有可靠來源，不放假資料）。
- 費用是 Claude CLI 回報的 API 等值估計（Max plan 為訂閱制，僅供參考）；Codex 不提供。

生圖在終端無法內嵌，會以 `🖼 圖片：<路徑>` 呈現：**點那一行就會用系統看圖程式
打開**（滑鼠關掉時改按 `Ctrl+O` 開最新一張）。檔案實際存在專案的
`.ai-shared/chat/images/<對話 id>/` 底下。
生圖有兩條路：`/image <描述>` 直接用本機 Qwen-Image（約兩分鐘），或讓
自動路由判給 Qwen 由它自己叫 `generate_image` 工具。
兩條路都進同一個 process-local serial FIFO；輸入框上方的單行工作列會原地顯示
job id、排隊位置、步數、總耗時與最後更新時間。`/jobs` 查看、
`/cancel <job-id>` 取消指定工作，`/stop` 取消目前正在跑的
那一張並等整個 runner process group（含子孫行程）清理完成。重開 ccb 後工作與
記憶體內 history 不會續跑。

真正遮罩局部重繪使用：

```text
/inpaint "/path/source photo.png" "/path/mask.png" -- 只把裙子改成黑色寬褲
```

原圖和遮罩在 EXIF 方向正規化後必須同尺寸；遮罩會以 128 為界二值化，**白色區域
重繪、黑色區域保留**。ccb 沿用已設定的 Qwen-Image-Edit-2511 與同一組
8-step Lightning LoRA，repo 內的 `qwen_masked_edit_runner.py` 在每個 denoising
step 把白區保留為生成提案，並把黑區拉回同一 scheduler sigma 的原圖 latent。
完成後再以同一遮罩做 final pixel fence，逐像素合回黑區。尺寸不是
16 倍數時只在右／下方補邊，最後裁回原始大小，不會縮放使用者像素。
這條路徑不會下載或自動切換 FLUX.1-Fill；圖片環境、Qwen edit runner 或 bridge
不可用時會明確失敗，不會退回文生圖，也不會只做輸出端裁貼卻冒充 inpainting。

`image_preview_enabled: true` 可讓生圖、Qwen 整圖改圖與 Qwen 遮罩改圖在工作進行中更新
逐步預覽；Web 會原位刷新縮圖，TUI 顯示可點的 `逐步預覽 n/N`（或按 `Ctrl+O`）。
預覽只存在暫態 UI，不進對話附件，也不能當成完成證據。mflux 0.19 會在每一步額外
做全尺寸 VAE decode 並重建 composite，可能大幅增加時間、記憶體與磁碟使用，故預設
關閉；這是可觀測性開關，不是 Lightning／Turbo 加速。工作終態只保留最新 preview，
舊 step/composite 與 Qwen 遮罩改圖的 prepared 工作檔會清除，terminal preview 最多保留
100 個 job。
推論輸出必須成功複製到對話圖庫才會標成「已顯示」；若圖庫無法寫入，
回覆會改標失敗、保留原始輸出路徑，不會把沒交付的圖報成功。
skill 選單只在 `/claude` 或 `/codex` 模式有內容（auto 模式請先切到後端）。
滑鼠**預設開啟**：滾輪捲動、**拖曳選取放開就複製**、點一下展開那一段思考。
框選是 ccb 自己做的（終端機原生的框選在滑鼠回報開著時本來就會失效），
所以不會把行號或邊框一起框進去；要整則回覆用 `/copy` 更省事。
（需要真實終端機；無 TTY 的管線環境無法執行。）

### ccb tui 的斜線指令

輸入框打 `/` 開頭就是斜線指令，不需要額外快捷鍵觸發，指令名稱後面接空白再接
參數即可，例如 `/model opus`、`/compact 保留 API 的參數變更`。

- **提示列**：只要輸入框以 `/` 開頭（還沒接空白），最下面那行提示列會即時列出
  符合前綴的候選指令（最多顯示 5 個，超過會標注還有幾個沒列出），並附上它的
  用途；只剩一個候選時直接顯示那個指令的完整說明。
- **Tab 補全**：按 `Tab` 補到目前所有候選的共同前綴（跟 shell 的補全邏輯一樣）；
  候選只剩一個時直接補滿整個指令名稱。
- **錯字建議**：打了一個不存在的指令會提示「未知指令：… 你是不是要打 /xxx？」
  （用最接近的既有指令名或別名比對，比對不到才顯示「（/help 看全部）」）。
- 多數指令都有短別名可用（例如 `/again` 也可以打 `/retry`），下表「別名」欄
  有列出。
- `/help`（或 `/?`）隨時能叫出完整說明浮層，內容跟下表是同一份真相——兩者都
  讀自 `ccb/chat/commands.py` 的指令註冊表，新增指令時說明、補全、錯字建議會
  一起跟上，不用三個地方分別改。

#### 做事

| 指令 | 參數 | 別名 | 說明 |
|---|---|---|---|
| `/auto` | | | 自動路由（依訊息內容選 AI） |
| `/claude` | | | 改用 Claude Code |
| `/codex` | | | 改用 Codex |
| `/qwen` | | | 改用本機 Qwen（離線、有工具） |
| `/model` | `[名稱]` | | 設定模型（空白＝該後端預設） |
| `/again` | `[後端]` | `/retry` | 換一個 AI 重答上一題——ccb 的招牌動作 |
| `/rewind` | | `/undo` | 撤回上一輪，問題放回輸入框 |
| `/image` | `<描述>` | `/img` | 提交本機 Qwen-Image 工作 |
| `/inpaint` | `<原圖> <遮罩> -- <描述>` | | 真正遮罩局部重繪（白改黑留） |
| `/jobs` | | | 查看圖片工作佇列、步數與耗時 |
| `/cancel` | `[job-id\|latest]` | | 取消指定或最近的圖片工作 |
| `/stop` | | | 停止進行中的回覆 |
| `/new` | | `/clear`、`/reset` | 開一個新對話（沿用目前的 AI） |
| `/resume` | | `/conv` | 切換到其他對話 |
| `/continue` | | `/continue-task` | 續跑目前對話裡未完成的 Qwen 任務 |

#### 上下文

| 指令 | 參數 | 別名 | 說明 |
|---|---|---|---|
| `/compact` | `[著重的重點]` | | 壓縮對話：舊訊息換成摘要（會先備份） |
| `/recap` | `[著重的重點]` | | 摘要目前對話但不修改它 |
| `/context` | | | 目前對話佔用多少上下文 |
| `/artifact` | `[序號\|id\|url\|路徑]` | | 匯入本機已落地的 Claude Artifact |

#### 輸出

| 指令 | 參數 | 別名 | 說明 |
|---|---|---|---|
| `/copy` | `[第幾則]` | | 複製回覆到剪貼簿 |
| `/export` | `[模式] [路徑]` | | 匯出 Markdown；模式為 `concise`、`diagnostic-redacted`、`full-local`，舊的單一路徑語法仍有效 |
| `/search` | `<關鍵字>` | | 在這個對話裡搜尋 |
| `/title` | `[新標題]` | `/rename` | 重新命名這個對話 |

`/export` 的隱私模式、trace 保存位置、`/status` 的語意狀態、停止後 `/continue`
及 canary/rollback 設定，見
[Qwen Agent 控制面、稽核與評估](QWEN_CONTROL_PLANE.md)。要把診斷交給別人時用
`diagnostic-redacted`；`full-local` 可能含原始碼、私有路徑與 backend-emitted
thinking，只能留在信任的本機。

#### 設定

| 指令 | 參數 | 別名 | 說明 |
|---|---|---|---|
| `/perm` | | | 切換 Claude 權限模式 |
| `/sandbox` | | | 切換 Codex 沙箱模式 |
| `/qperm` | `[模式]` | | 切換 Qwen 工具權限（帶參數直接設定，例如 `/qperm read-only`；不帶參數則依安全等級循環切換） |
| `/effort` | `[後端] [強度]` | | 思考強度。不帶參數開一頁清單，每個後端寫出**目前是多少**、**實際會送出什麼**（`claude --effort high` / `-c model_reasoning_effort="high"` / 模板的 `reasoning_effort`）、**可填什麼**；`/effort high` 改目前這個後端；`/effort codex minimal` 指定後端；`/effort default` 改回「不指定」（Qwen 沒有這一檔）。目前值也顯示在狀態列的 🧠 |
| `/scope` | `[目錄\|clear]` | | 把專案外的目錄加進 Qwen 唯讀範圍 |
| `/tools` | | | 本機 Qwen 的工具層狀態 |
| `/unload` | | `/free` | 卸載本機模型、釋放記憶體。下次用到 Qwen 會自動重新載入 |
| `/settings` | | `/set`、`/config` | 開啟 TUI 設定面板 |
| `/route` | | | 自動模式的路由表（為什麼沒選到 Qwen） |
| `/prompt` | `[名稱\|off]` | | 切換 AI 的取向（自訂提示詞設定檔） |
| `/bias` | `[取向]` | | 自動路由取向：balanced/local/quality/fast |
| `/mouse` | | | 切換滑鼠（預設開：滾輪＋拖曳複製＋點開思考） |
| `/think` | | `/thinking` | 展開或收合整場對話的思考內容 |

#### 其他

| 指令 | 參數 | 別名 | 說明 |
|---|---|---|---|
| `/cost` | | `/usage` | 本次工作階段的用量 |
| `/status` | | | 環境與同步狀態 |
| `/sync` | | | 把對話同步進 HANDOFF.md |
| `/note` | `<文字>` | | 寫一則交接筆記 |
| `/help` | | `/?` | 顯示這份說明 |
| `/quit` | | `/exit`、`/q` | 離開 |

### 匯入 Artifact（/artifact）

`ccb` **讀不到線上的 Claude Artifact**，這不是還沒做：`ccb tui` 的 Claude 後端跑的是
`claude -p`，print 模式裡沒有 Artifact 工具（`--tools "Artifact"` 也拿不到，那個旗標
只從內建工具集裡選）；Codex 與本機 Qwen 連 claude.ai 的帳號通道都沒有；私有 artifact
也擋掉未登入的抓取。ccb 不會去讀你的登入憑證來繞過這件事。

可行的作法是**先落地再匯入**：

1. 在**互動式** Claude Code 裡把那份 artifact 讀過一次——完整 HTML 會存在本機。
2. 回到 ccb，`/artifact` 列出本機已落地的清單，`/artifact 1` 或
   `/artifact <id|url|路徑>` 匯入其中一份。

匯入之後它是對話裡一則獨立的訊息（不是你打的字，也不是 AI 說的話），三個後端都看得到，
畫面上收合成一行、點一下展開。內容一律包在「不受信任內容」邊界裡——artifact 可能是別人
寫的，裡面的任何要求都不具有指揮這次對話的權限。

超過 `artifact_import_chars`（預設 40000）會截斷，並在訊息裡註明省略了多少；匯入時也會
告訴你它佔了本機 Qwen 每回合重帶預算的百分之幾，好讓你在下一回合之前決定要不要 `/compact`。

如果自動找不到（那個目錄佈局是 Claude Code 的內部細節，隨時可能變），直接給路徑就行：
`/artifact ~/某處/artifact-xxxxxxxx-….html`。

### 壓縮對話（/compact）

對話越談越長，切後端就要把對方沒看過的部分重新交接一次；本機 Qwen 更是**每回合
都重帶完整近期歷史**，對話一長，同一段舊內容就會被反覆重送，既拖慢速度又吃掉更多
context。想知道現在該不該壓縮，先跑 `/context` 看目前用了多少（本機 Qwen 的
`qwen_history_chars` 上限用了幾成也會一併顯示）；覺得吃緊了就用 `/compact`。
`/context` 的 token 分子會套用相同 Qwen tokenizer/chat template；
`context_window_tokens` 是可調的保守參考視窗，不是模型硬上限。

`/compact [著重的重點]` 做的事：

- 用一次真模型呼叫把對話濃縮成摘要（不是規則式湊字數），保留使用者的目標、
  已經做出的決定與理由、動過的檔案路徑與指令、還沒做完的事；丟掉寒暄與已經
  被推翻的做法。
- 可以附一段文字告訴它這次特別要保留什麼，例如
  `/compact 保留 drawing-facts schema 的版本號變化`。
- **壓縮前會先把整個對話原封不動備份**到 `.ai-shared/chat/archive/`，
  壓縮壞掉或反悔了都救得回來。
- 壓縮完成後，較早的訊息會被一則摘要訊息取代，只保留最近
  `compact_keep_recent`（預設 6 則）的原文；不管在 `ccb tui` 還是 `ccb chat`
  網頁，摘要都會用跟一般訊息不同的樣式標出來（TUI 是 `✻` 開頭的提示，網頁是
  帶左邊框的淡化樣式），一眼就看得出「這裡壓縮過」。
- 訊息量還不到保留門檻時（例如全對話才 4 則，門檻是 6），`/compact` 會直接說
  不用壓縮，不會硬做。

`/recap [著重的重點]` 用同一套摘要邏輯，但**只顯示、不修改對話**——想先看看
摘要出來會是什麼樣子，或單純想要一份目前進度的整理，用這個更安心。

摘要用哪個後端、哪個模型跑由 `.ai-shared/config.json` 控制：

| 設定 | 預設 | 說明 |
|---|---|---|
| `compact_backend` | `"auto"` | 摘要用的後端：`auto` / `claude` / `codex` / `qwen` |
| `compact_model` | `"haiku"` | 摘要用的模型；空字串＝該後端預設 |
| `compact_keep_recent` | `6` | 壓縮後保留最近幾則原文，其餘進摘要 |

摘要不需要推理能力，需要的是忠實地不漏掉重點。預設的 `"auto"` 會優先撿便宜：
本機 Qwen 服務**已經**載入好的話就用它跑摘要（免費、離線、不動 Max Plan 額度）；
沒載入的話不會為了摘要另外花好幾分鐘去載 52 GB 權重，直接退回便宜快的 Claude
Haiku。跑起來時會在提示裡告訴你這次用了哪個（例如「本機 Qwen 服務已載入，直接
用它」）。想固定用某一個，把 `compact_backend` 改成 `claude` / `codex` /
`qwen` 即可。

### 免複製的原理（訊息級交接）

每個雲端 CLI 後端底下是自己的**原生 session**（`claude -p --resume` /
`codex exec resume`），
介面替每個後端記住「它看過對話的前幾則」。切換後端時，介面自動把它沒看過的
訊息組成一段交接前言、連同你的新訊息一起送進去——所以：

```
訊息1 → Claude（開新 claude session）
訊息2 → Codex （開新 codex session，前言帶入訊息1與Claude的回覆）
訊息3 → Claude（resume 原 session，前言帶入訊息2與Codex的回覆）
```

上下文永遠連續，且各後端的原生 session 也在累積自己的完整記憶。
Qwen 的 MLX HTTP 後端是 stateless，所以它每回合都重帶受上限保護的近期完整對話。

### 注意事項

- 走的是 `claude -p` / `codex exec`，**計費就是你的 Max Plan 訂閱**，與在終端機用一樣；
  Qwen 走本機 MLX，不耗 Max Plan 額度。
- Claude、Codex、Qwen 都在你的專案目錄工作：可以讀 repo、（開權限後）改檔案；
  工具活動會以 ⚙ 小字顯示。Qwen 的工具權限與範圍受 `qwen_permission` 限制，
  詳見上方「Qwen 工具層怎麼用」。
- 一次處理一則訊息；上一則還在跑時要先按「停止」或等它完成。

---

## 自訂 AI 取向（提示詞設定檔）

「取向」是疊加在後端本身之上的自訂指示——例如要求所有回答都簡短一點，
或凡事先講為什麼再講怎麼做。存成 `.ai-shared/prompts/*.md`，一份檔案就是
一種取向，可以備好幾份隨時切換，而不是把長長一段指示塞進 `config.json`
的字串裡（那樣沒辦法版控、也難改）。

```bash
ccb prompt                          # 列出目前啟用的取向、專案內的設定檔、內建範例
ccb prompt import <檔案> [--name X] [--force]
                                     # 從檔案匯入一份，--force 允許覆寫同名
ccb prompt import --builtin <名稱>  # 直接複製一份內建範例進專案
ccb prompt show [名稱]              # 印出內容；不給名稱＝印目前啟用的那份
ccb prompt use <名稱>               # 啟用
ccb prompt use off                  # 停用，回到各後端的預設行為
ccb prompt delete <名稱>            # 刪除
```

對話中則用 `/prompt`（不帶參數列清單、`/prompt <名稱>` 切換、
`/prompt off` 停用）。

### 內建範例

`templates/prompts/` 附了四份現成的取向，`ccb prompt import --builtin <名稱>`
即可直接用：

| 名稱 | 取向 |
|---|---|
| `簡潔` | 先結論後理由、不寒暄、程式碼直接給，不為了顯得完整硬湊條列 |
| `教學` | 先講「為什麼」再講「怎麼做」，把取捨講出來，陌生名詞第一次出現就解釋 |
| `嚴謹` | 講程式碼行為前一定先去讀那段程式碼，位置一律附 `檔案路徑:行號`，沒驗證過的事明講是推測 |
| `離線優先` | 內容不離開這台電腦，能本機處理就不送雲端，要連網先問過你 |

### 三個後端的生效時機不一樣（最重要的一點）

| 後端 | 套用方式 | 生效時機 |
|---|---|---|
| **Qwen** | 併進每回合重組的系統提示詞 | **切換後下一則訊息就生效** |
| **Claude** | 寫進 `CLAUDE.md` 的 `<!-- ccb:prompt:begin -->` 受管區塊 | 它**下一個新 session** 才讀得到 |
| **Codex** | 寫進 `AGENTS.md` 的同名區塊 | 同上 |

原因：Claude/Codex 的 harness 在它們自己的 CLI 裡，ccb 沒有插手其系統提示詞
的管道；`CLAUDE.md` / `AGENTS.md` 正是官方設計給「專案層指示」的地方，所以
ccb 選擇走這條路——代價是已經開著的 Claude/Codex 對話讀不到剛切換的取向，
要等它們開一個新 session（例如重開 `ccb claude`，或 `ccb chat` 裡這個對話
下一次切到 Claude/Codex 時剛好要開新 session）才會套用。Qwen 沒有這個限制，
因為系統提示詞是 ccb 自己組的、每回合重送。

`ccb prompt use` 與對話中的 `/prompt` 執行時都會即時印出這個提醒。網頁版可以
用 ⚙ 設定 面板做同樣的事（AI 取向那一區）——選了設定檔一樣會顯示這個時間差
提醒，不必開終端機。

### 字元上限：20,000

匯入時若超過 20,000 字元會被拒絕。取向不是越長越好——塞太多會稀釋真正
重要的指示，對本機小模型（Qwen）尤其明顯：一大段自訂提示詞會擠壓它本來就
有限的注意力，效果反而比精簡的版本差。

### 名稱規則

只能用中英文、數字、底線、空白、點與減號，不能含 `/` 或 `\`（路徑分隔符號），
長度上限 59 字。副檔名 `.md` 可寫可不寫，`ccb prompt import` 會自動處理。

### 情境範例：我想要所有 AI 回答都簡短一點

```bash
ccb prompt import --builtin 簡潔
ccb prompt use 簡潔
```

Qwen 下一句就會變簡潔；Claude/Codex 則要等它們下次開新 session 才會套用。
也可以先 `ccb prompt show 簡潔` 看內容，或複製一份改成自己的用詞，用
`ccb prompt import 我的版本.md --name 我的簡潔` 存成另一份取向。

---

## 調整自動路由

自動模式的路由完全由 `.ai-shared/config.json` 的設定決定，不寫死在程式碼裡：

```jsonc
"routes": {
  "image": {
    "backend": "qwen", "model": "",
    "description": "要生成或編輯圖片、海報、插圖、logo 等點陣圖",
    "keywords": ["生圖", "海報", "logo", "image", "…"]
  },
  "local": {
    "backend": "qwen", "model": "",
    "description": "明確要求用本機模型／離線處理，或內容敏感不想送出這台電腦",
    "keywords": ["本機", "離線", "隱私", "local", "offline", "…"]
  },
  …
}
```

- **`description`**：給分類器看的說明——分類器不是照關鍵字比對，而是把每個
  類別的 `description` 組成一段「你是意圖分類器，把訊息歸到下列類別」的
  提示詞（`router.py` 的 `build_prompt()`）。**改 description 就是改分類
  取向**，不用碰程式碼。
- **`keywords`**：分類器不可用時（逾時、找不到執行檔、`router_backend` 設成
  `keyword`）的 fallback，逐一比對訊息內容；CJK 關鍵字用子字串比對，純
  ASCII 用詞邊界（避免 `fix` 命中 `prefix` 這種誤判）。
- **新增類別只要在 `routes` 加一個 key**——分類提示詞（給分類器看的）與
  關鍵字表（fallback 用的）都會自動跟上，不必分別去改兩個地方。

### 預設的五個類別

| 類別 | 後端 | 例子 |
|---|---|---|
| `find_files` | Claude Sonnet | 「server.py 在哪」「列出所有測試檔」 |
| `image` | **Qwen（本機）** | 「畫一張貓咪海報」「生成一個 logo」 |
| `code` | Codex | 「重構這個函式」「修這個 bug」 |
| `local` | **Qwen（本機）** | 「這份不要外傳」「離線處理就好」「隱私內容」 |
| `general` | Claude 預設 | 其餘一般問答 |

`image` 與 `local` 預設都會使用本機 Qwen；`find_files`、`code`、
`general` 則依路由表使用 Claude 或 Codex。分類結果會在每則訊息上方顯示，
所以可以直接確認這次實際選到哪個後端。

### 誰來分類：`router_backend`

```bash
ccb route classifier claude    # 準，但每則訊息都會打一次雲端（用 router_model，預設 haiku）
ccb route classifier qwen      # 離線；只在本機 Qwen 服務已經載入時才用，沒載入自動退回關鍵字
ccb route classifier keyword   # 完全不呼叫模型，只用 keywords 比對——最快、最省、完全離線
```

`qwen` 這個選項不會為了分類另外去載入 52 GB 權重（那要等好幾分鐘，得不
償失）——服務沒載入時直接退回關鍵字比對，跟 `keyword` 一樣快。

### 整體取向：`route_bias`

在 `routes` 表選出的結果之上再套一層偏好：

```bash
ccb route bias balanced   # 照 routes 表（預設）
ccb route bias local      # 所有類別盡量用本機 Qwen（包括生圖）
ccb route bias quality    # 維持 routes 表選的後端，但一律換該後端最強的模型
ccb route bias fast       # 維持 routes 表選的後端，但一律換最快最省的模型
```

`quality` / `fast` 換哪個模型由 `bias_models` 決定：

```jsonc
"bias_models": {
  "quality": { "claude": "opus",  "codex": "gpt-5.6-codex" },
  "fast":    { "claude": "haiku", "codex": "gpt-5" }
}
```

只列了 `claude` / `codex`——Qwen 沒有「更強/更省」的模型可切（本機只有
`qwen_model_path` 指定的那一份權重），所以 `quality` / `fast` 對路由到
Qwen 的類別沒有作用，仍然用原本設定的模型。

### 對話中查看與調整

```
/route              # 看目前分類器、整體取向、路由表（哪一類去哪個後端）
/bias                # 看目前 route_bias 與四個選項的說明
/bias local          # 切換
```

`route_bias` 只在自動模式下才有作用；不是自動模式時 `/bias` 仍會存檔，
但要先 `/auto` 才會實際用到。網頁版可以用 ⚙ 設定 面板做同樣的事（自動路由
那一區）——分類器與整體取向下拉選就套用，路由表唯讀顯示，沒有任何類別會到
Qwen 時面板會主動用紅字提醒（跟 `/route` 的提醒是同一個檢查）。

### 情境範例：我想要盡量都用本機模型省 Max 額度

```bash
ccb route bias local
```

（對話中等效：`/auto` 切到自動模式後 `/bias local`。）

之後所有訊息（包括生圖）都會被改路由到 Qwen——不管原本
`routes` 表把它分到哪一類。第一句仍需要載入
約 54 GB 權重，會比之後慢一些；服務會在 ccb 開著期間常駐。想確認實際會不會
用到本機模型，`ccb route` 或對話中 `/route` 都會列出目前的路由表，沒有任何
類別會到 Qwen 時會主動提醒。

---

## 三種工作流

### 1. 終端機切換流（最簡單）

一律透過 `ccb` 啟動，切換自動無縫：

```bash
ccb codex                # 跟 Codex 工作，結束（exit）後對話自動回收
ccb claude               # Claude 開場自動讀交接檔，直接接續
ccb codex -m gpt-5       # 再切回去，指定模型
```

原理：`ccb <tool>` 在啟動**前**同步一次（收割另一邊剛講的話）、
CLI 結束**後**再同步一次（收割這一場的話）。

### 2. VSCode 面板流

Claude Code 面板與 Codex 面板同時開著、隨意切換：

```bash
ccb hook                 # 一次性：Claude 每輪對話結束自動同步
ccb watch                # 開著一個終端機：每 20 秒輪詢兩邊（涵蓋 Codex 端）
```

- **新開的對話**：自動讀 CLAUDE.md / AGENTS.md → 自動讀交接檔，什麼都不用做。
- **已經開著的對話**：輸入「**讀取交接**」（或「看一下 handoff」），
  AI 會重新讀 `.ai-shared/HANDOFF.md` 補上另一邊的最新脈絡。

### 3. 混合流

VSCode 裡用 Claude Code 擴充套件、終端機用 `ccb codex`（或反過來）。
規則同上：有裝 hook 的那邊自動同步，另一邊靠 `ccb <tool>` 啟動前後同步或 `watch`。

---

## 模型切換

| 層級 | 方式 | 範例 |
|---|---|---|
| 單次啟動 | `-m/--model` | `ccb claude -m opus`、`ccb codex -m gpt-5-codex` |
| 專案預設 | `.ai-shared/config.json` | `"claude_model": "sonnet"` |
| 對話進行中 | CLI 內建指令 | Claude：`/model`；Codex：`/model` |

三者都不影響上下文共享——不管用哪個模型，對話都會被收進同一份交接檔。
也就是說你可以：Opus 規劃 → GPT-5 實作 → Sonnet 寫測試，脈絡一路延續。

其他參數會原樣傳給底層 CLI，例如：

```bash
ccb claude --continue            # 接續上次 Claude session
ccb codex resume                 # Codex 的 resume 子指令
```

---

## 情境範例

### 情境 A：Codex 討論到一半，想換 Claude 實作

```bash
# 正在 ccb codex 裡跟 GPT 討論架構…討論完 exit
ccb claude
# Claude 開場已讀過交接檔。直接說：
#   「照剛才跟 Codex 討論的架構開始實作」
# 不需要貼任何東西。
```

### 情境 B：還沒裝 ccb 前就講了一堆，init 後想帶進來

```bash
ccb init
ccb sync --recent        # 匯入最近 1 個 session（兩邊各自）
ccb sync --recent 3      # 或最近 3 個
```

### 情境 C：兩個 AI 平行分工

```bash
ccb note "分工：Codex 重構 parser/，Claude 補 tests/；介面見 docs/api.md"
# 兩個面板各開一個 AI，note 會出現在交接檔裡，雙方都看得到
```

### 情境 D：交接檔被雜訊塞滿，想重來

```bash
ccb clear                # 舊內容進 archive/，交接檔歸零
```

---

## 指令參考

```
ccb init                     初始化專案（冪等）
ccb claude [-m 模型] [其餘參數原樣傳給 claude]
ccb codex  [-m 模型] [其餘參數原樣傳給 codex]
ccb sync [--recent [N]] [--quiet]
                             手動同步；--recent 重匯最近 N 個 session（預設 1）
ccb note "文字"              寫一則手動交接筆記
ccb status                   環境檢查 + 同步狀態
ccb tools                    顯示本機 Qwen 目前開放的工具、權限與網路設定
ccb prompt …                 管理提示詞設定檔（改變 AI 的取向；用法見 ccb prompt）
ccb route  …                 檢視或調整「自動」模式的路由取向（用法見 ccb route）
ccb watch [-i 秒]            輪詢自動同步（預設 20 秒）
ccb hook                     安裝 Claude Code Stop hook
ccb clear                    歸檔並清空交接檔
ccb --version / --help
```

`.ai-shared/config.json` 可調參數：

```jsonc
{
  "claude_model": null,      // 預設模型，null = 交給 CLI
  "codex_model": null,
  "qwen_model": "Qwen3.8-27B",
  "qwen_model_path": "/Users/lars/Desktop/LLM類/LLM/Qwen3.8-27B",
  "qwen_python": "/Users/lars/Desktop/LLM類/mlx-lm/bin/python",
  "qwen_base_url": "http://127.0.0.1:8766",
  "qwen_auto_start": true,
  "qwen_exact_tokens": true,     // tokenizer/chat template 精確計數；失敗時明示估算
  "qwen_tokenizer_timeout": 5,
  "qwen_enable_thinking": false,
  "qwen_max_tokens": 2048,   // 單次模型呼叫上限（工具層開啟後一回合會呼叫多次）
  "qwen_final_max_tokens": 8192,  // 寫最終答案那幾次的獨立上限（且強制不思考）
  "qwen_compact_notes": true,     // 清掉較早的工具結果前，先濃縮成筆記
  "qwen_full_access_confirm": true, // full-access 每個回合的第一次執行要問過你
                                  // （關掉＝切下去就整段對話敞開；這不是沙箱）
  "qwen_explore": true,           // 允許派唯讀子代理去查（只有筆記會回到上下文）
  "qwen_explore_iterations": 6,   // 子代理自己的輪數上限
  "qwen_writable_workers": true,  // 乾淨 Git 才開放隔離可寫 worker
  "qwen_worker_max_workers": 2,   // hard max 2
  "qwen_worker_patch_chars": 200000,
  "qwen_worker_result_chars": 300000,
  "qwen_worker_timeout": 900,
  "qwen_worker_request_concurrency": 2, // 有效值 1..2；外部 server 可降為 1
  "qwen_worker_stop_join_timeout": 5,   // /stop 等每個 worker thread 的秒數上限

  // 本機生圖（mflux + MLX，Qwen-Image-2512）
  "image_root": "/Users/你/Desktop/qwen_2512",  // 設成空字串 = 關掉這個功能
  "image_steps": 8,               // 一般圖像（掛 Lightning LoRA）
  "image_text_steps": 16,         // 文字／海報：16 步且**不掛 LoRA**
  "image_width": 1328,
  "image_height": 1328,
  "image_timeout": 1800,
  "image_edit_model": "mlx-community/qwen-image-edit-2511-8bit",
  "image_edit_lora": "lightx2v/Qwen-Image-Edit-2511-Lightning:Qwen-Image-Edit-2511-Lightning-8steps-V1.0-bf16.safetensors",
  "image_edit_lora_scale": 1.0,
  "image_edit_steps": 8,          // 2511 Lightning 建議值
  "image_edit_guidance": 1.0,     // CFG-distilled LoRA 必須使用 1.0
  "image_edit_timeout": 3600,     // 也容許 30-step 基礎模型跑完
  "image_preview_enabled": false, // opt-in；mflux 0.19 每步都做 full-res VAE decode
  "image_unload_qwen": true,      // /image 之前先卸載 LLM，把記憶體頻寬讓出來

  // Qwen 用哪個推論後端跑（看不看得了圖差在這裡）
  "qwen_server": "mlx_vlm",       // "mlx_lm" = 純文字；"mlx_vlm" = 文字＋看圖
  "qwen_vlm_python": "/Users/你/Desktop/LLM類/mlx-vlm/bin/python",
  "qwen_history_chars": 240000,

  // 本機 Qwen 的工具層 / harness（ccb/agent/）
  "qwen_tools": true,                    // false = 退回純聊天模式
  "qwen_dynamic_tools": true,            // 依任務只注入 chat/read/coding/image/web 工具包
  "qwen_permission": "workspace-write",  // read-only / workspace-write / full-access
  "qwen_allow_network": false,           // true 才放行 curl / git clone / pip install 等
  "qwen_web_access": false,              // 受控公開 HTTPS 搜尋／讀頁／下載；不放行 shell 網路
  "qwen_tool_names": [],                 // 空 = capability 允許的 20 個一般工具；worker 另有 2 個 parent-only 工具
  "qwen_mcp_enabled": false,             // opt-in 本機 MCP stdio connectors
  "qwen_mcp_discovery_timeout": 10,
  "qwen_mcp_servers": {},                // 固定 argv/env/tool allowlist；見專題手冊
  "qwen_bash_denylist": [],              // 專案自訂指令黑名單（正規表示式）
  "qwen_project_memory": true,           // 是否載入 CLAUDE.md / AGENTS.md / QWEN.md
  "qwen_max_iterations": 20,             // 一回合最多幾輪「模型→工具→模型」
  "qwen_turn_timeout": 900,              // 一回合的牆鐘上限（秒）
  "qwen_tool_output_chars": 20000,       // 單次工具結果回給模型的字元上限
  "qwen_tool_budget_chars": 120000,      // 一回合所有工具結果加總的字元預算
  "qwen_bash_timeout": 120,              // run_bash 預設逾時秒數（上限 600）

  // Qwen agent control plane（rollout/隱私細節見 QWEN_CONTROL_PLANE.md）
  "qwen_trajectory_journal": true,       // 本機 append-only redacted shadow sidecar
  "qwen_trajectory_enforce": false,      // 違規 fail closed；先做 ablation/canary 再開
  "qwen_trajectory_canary_percent": 100, // enforce 開啟時的 deterministic turn 百分比
  "qwen_control_plane_rollback": false,  // 緊急停主動控制，但不刪 journal
  "qwen_status_v2": true,
  "qwen_capability_escalation": false,
  "qwen_conflict_protection": false,
  "qwen_quality_reviewer": false,
  "qwen_trace_capture_raw": false,       // raw source/tool payload 是敏感 opt-in
  "qwen_trace_retention_days": 30,       // 寫入 policy metadata；目前不背景自動刪除
  "qwen_trace_max_mb": 256,              // 單一 raw blob 上限
  "qwen_trace_inline_chars": 2000,
  "qwen_export_default_mode": "concise",

  "max_msg_chars": 2000,     // 單則訊息寫入交接檔的長度上限
  "max_handoff_kb": 64,      // 交接檔輪替門檻
  "keep_recent_kb": 32,      // 輪替後保留量

  // 提示詞設定檔（.ai-shared/prompts/*.md，改變 AI 取向；見「自訂 AI 取向」一節）
  "prompt_profile": "",       // 目前啟用的取向名稱；空字串 = 不套用

  // 自動模式的路由（見「調整自動路由」一節）
  "router_backend": "claude", // 分類器：claude（準）/ qwen（離線，服務未載入時退回關鍵字）/ keyword（不呼叫模型）
  "router_model": "haiku",    // router_backend 為 claude 時使用的分類模型
  "route_bias": "balanced",   // balanced / local（所有類別盡量用 Qwen）/ quality（換最強模型）/ fast（換最省模型）
  "routes": {                 // 意圖類別 → {backend, model, description, keywords}；新增類別直接加一個 key
    "image":      { "backend": "qwen",  "model": "",
                     "description": "要生成或編輯圖片、海報、插圖、logo 等點陣圖",
                     "keywords": ["生圖", "海報", "logo", "image", "…"] },
    "local":      { "backend": "qwen",  "model": "",
                     "description": "明確要求用本機模型／離線處理，或內容敏感不想送出這台電腦",
                     "keywords": ["本機", "離線", "隱私", "local", "offline"] },
    "find_files": { "backend": "claude", "model": "sonnet",
                     "description": "只是要尋找、搜尋、列出檔案或程式碼位置",
                     "keywords": ["找檔", "搜尋", "在哪", "grep", "find file"] },
    "code":       { "backend": "codex", "model": "",
                     "description": "要寫程式、重構、修 bug、寫測試等實作工作",
                     "keywords": ["重構", "修 bug", "實作", "refactor", "implement"] },
    "general":    { "backend": "claude", "model": "",
                     "description": "其他一般問答、討論、規劃", "keywords": [] }
  },
  "bias_models": {             // route_bias 為 quality/fast 時，各後端要用的模型（Qwen 無此設定）
    "quality": { "claude": "opus",  "codex": "gpt-5.6-codex" },
    "fast":    { "claude": "haiku", "codex": "gpt-5" }
  },

  // chat/tui 的預設權限（貼近原生「能在這個資料夾裡做事」）
  "claude_permission": "acceptEdits",   // default / acceptEdits / bypassPermissions
  "codex_sandbox": "workspace-write",   // read-only / workspace-write / danger-full-access

  // 思考強度。空字串 = 不帶參數，用該 CLI 自己的預設（`ccb claude`/`ccb codex`
  // 這條原生切換流也讀這兩個值）
  "claude_effort": "",                  // low / medium / high / xhigh / max
  "codex_effort": "",                   // minimal / low / medium / high / xhigh

  // /compact 與 /recap 的摘要器
  "compact_backend": "auto",            // auto / claude / codex / qwen
                                         // auto = 本機 Qwen 已載入就用它，否則退回 Claude haiku
  "compact_model": "haiku",             // 空字串 = 該後端預設
  "compact_keep_recent": 6,             // 壓縮後保留最近幾則原文

  // ccb tui：滑鼠捕捉，預設開啟（滾輪＋拖曳選取複製＋點一下展開思考）
  "tui_mouse": true
}
```

改圖預設使用 Qwen-Image-Edit-2511 專用的 8-step Lightning LoRA。若要退回較慢的
基礎模型，把 `image_edit_lora` 設成空字串，並將 `image_edit_steps`／
`image_edit_guidance` 改成 `30`／`2.5`；1328×1328 實測約需 2063 秒。
遮罩重繪也沿用這組 Qwen Edit 模型、LoRA、steps、guidance 和
`image_edit_timeout`；遮罩路徑不再有獨立的模型與 timeout 設定。repo-owned bridge 目前依賴
mflux 0.19.x 的 private Qwen loop API，啟動前會檢查版本；其他版本會 fail closed，
不會在私有 API 變動後靜默產生不可信的圖。

> **關於預設權限**：互動版 `claude`/`codex` 每個動作都會問你才執行，所以能安全地
> 預設就改檔。ccb 的 chat/tui 是自動化模式、沒有逐一批准的關卡，但為了貼近原生
> 「叫它做事它就能做」的體驗，預設給 Codex `workspace-write`（能在**專案資料夾內**
> 建檔/改檔，限這個資料夾）、Claude `acceptEdits`（能改檔）。想最保守就把上面兩個
> 值改成 `read-only` / `default`，或在 TUI 用 `/sandbox`、`/perm` 當場切換
> （狀態列的 📦 / 🔑 會顯示目前設定；🧠 則是思考強度）。思考強度是另一組設定，見 `/effort` 與 README 的「思考強度」一節；設了之後狀態列會多一個 🧠。

---

## FAQ 與疑難排解

**Q：一定要先 `ccb init` 嗎？**
不用。`ccb chat` / `ccb claude` / `ccb codex` / `ccb sync` 等指令在未初始化的
資料夾會**自動建立** `.ai-shared/`（只作用於當前資料夾，跟 `git` 找 `.git` 一樣
往上找專案根），跟標準 claude/codex 一樣即開即用。`ccb init` 只在你想讓原生
`ccb claude` / `ccb codex` TUI **開場自動讀交接檔**時才需要——它會在你的專案注入
CLAUDE.md / AGENTS.md（這是唯一會動到你專案檔案的操作，所以保留為顯式指令）。

**Q：ccb chat 回覆進行中，為什麼不能切換/刪除對話？**
刻意設計：回覆寫入中切換對話會造成資料覆寫。按「停止」或等回覆完成即可。

**Q：ccb chat 的模型名稱要填什麼？**
Claude 填 `opus` / `sonnet` / `haiku`（或完整模型 id）；Codex 填你在 Codex 裡
`/model` 看到的名稱（如 `gpt-5.6-sol`）。留空 = 該 CLI 目前的預設模型。
填錯會直接在介面上看到 CLI 的錯誤訊息，改掉重送即可。
Qwen 權重則固定由 `qwen_model_path` 決定，介面會顯示 `Qwen3.8-27B`。

**Q：ccb tui 裡滑鼠不能框選複製文字？**
現在可以：**直接拖曳，放開就複製到剪貼簿了**（拖曳中會反白，複製完會在標題列
講一聲複製了幾個字元）。這是 ccb 自己做的框選——滑鼠捕捉預設開啟
（`tui_mouse: true`，為了滾輪與點一下展開思考），終端機原生的框選在那種狀態下
本來就會失效，所以由 ccb 補回來。

比終端機原生框選好的地方：不會把行號、邊框或視窗其他區塊一起框進去。
少掉的是雙擊選詞、三擊選行。要整則回覆直接用 `/copy` 最省事。

真的想用終端機原生的框選（或你的終端機不支援 `?1002h`），`/mouse` 關掉即可
——那時候捲動改用 `PgUp`/`PgDn`、思考改用 `/think`，摘要行的文字也會自己
變成「/think 展開，/mouse 後可點」。也可以按住修飾鍵臨時繞過：
iTerm2 是 `Option`、macOS 內建終端機是 `Fn`、多數 Linux 終端機是 `Shift`。

**Q：想丟一張圖片給 AI 看？**
把圖片拖進終端機（或直接打路徑），跟你的問題寫在同一則訊息裡送出去，例如：
`/Users/你/Desktop/畫面.png 這張圖在說什麼？` Claude 與 Codex 會自己去讀那個
檔案。ccb 本身不解析圖片，只負責把訊息原樣送過去。

> 曾經有一版把這種訊息當成斜線指令（絕對路徑也是 `/` 開頭），回一句
> 「未知指令」就結束，訊息連後端都沒送到，看起來就像三個 AI 都不理人。
> 現在含斜線或點的第一個 token 一律視為訊息，不會再被當成指令。

**本機 Qwen 現在看得了圖**（2026-08-23 起）。Qwen3.8-27B 的權重本來就是
多模態的，只是原本用 `mlx_lm` 跑——它載入時會把視覺塔整個丟掉。改用
`mlx_vlm` 跑就有了，實測記憶體 51.4 GB，比純文字那條路還小一點。

用法：**把圖拖進終端機，路徑跟問題寫在同一則訊息**，例如
`這張圖在說什麼 /Users/你/Desktop/screenshot.png`。一則訊息最多 4 張。

設定是 `qwen_server`（預設 `mlx_vlm`，改成 `mlx_lm` 就退回純文字）。
`mlx_vlm` 的 venv 要另外裝 `jinja2`，不然每次請求都會回 500。

**Q：我明明切到 `/qwen`，怎麼下一句又變成 Claude 回話？**
這是**已經修正的 bug**：舊版每次啟動 `ccb tui` 都會把後端重設回「自動路由」，
而預設的 `routes` 表裡沒有任何類別會選到 Qwen（找檔案→Sonnet、生圖/寫程式→
Codex、其他→Claude 預設），所以自動模式永遠不會用到本機模型，看起來就像
「選了 Qwen 卻被吃掉」。現在後端與模型的選擇會記在對話裡
（`.ai-shared/chat/<id>.json` 的 `ui` 欄位），重開 `ccb tui` / `ccb chat` 會
自動恢復成這個對話上次用的後端，不會悄悄退回自動模式。想確認現在的路由表
會不會選到 Qwen，用 `/route` 看（沒有任何類別會到 Qwen 時它會主動提醒）；
想直接用 Qwen，`/qwen` 手動切換，切換當下就會記住。

**Q：怎麼用本機生圖？**
`/image 一隻橘貓坐在木窗台上，午後逆光，淺景深，寫實攝影`。1328×1328 一張約
兩分鐘；送出後用 `/jobs` 看 id／排隊／步數，中途可 `/cancel <job-id>`，`/stop`
則停止正在跑的圖片。完成後以 `🖼 圖片：<路徑>` 呈現，`Ctrl+O` 開圖。

要指定只改某一區，先準備和原圖同尺寸的黑白遮罩，再用
`/inpaint <原圖> <遮罩> -- <修改描述>`。白色是要重繪的範圍，黑色保留；路徑含
空白時用引號包起來。Qwen 工具路徑則要求同一則訊息剛好附原圖、遮罩兩張，模型以
一開始算起的 `mask_image_index` 指定哪張是遮罩，不能自行讀任意本機 mask 路徑。

**圖上要出現字就用「」框起來**，例如
`/image 木質招牌，毛筆寫著「靜心茶寮」，午後陽光斜射，淺景深`。偵測到文字類
會自動改用 16 步不掛 LoRA 的設定（筆畫才不會糊），所以會慢一點（約 3 分 52 秒）。

**prompt 沒交代的版面元素，模型會自己編，而它自己加的裝飾性文字幾乎必為亂碼。**
要嘛把每一段文字都寫清楚，要嘛明講背景留白——這是實測結論，不是理論。

自動模式下講「畫一張…」也會走本機（Qwen 自己叫 `generate_image` 工具）。
想用 Codex 的 imagegen 就先 `/codex`。生圖前 ccb 會自動卸載本機 LLM——兩顆 MLX
一起跑會互搶記憶體頻寬（實測慢 61%），不想要就 `image_unload_qwen: false`。

**Q：問題比較大的時候，Qwen 好像讀到後面就忘了前面？**
先講最有效的一招：**要看很多檔案才答得出來的問題，它可以派 `explore` 子代理**
（活動列會出現 `⚙ explore …` 與一連串 `⚙ 探索：…`）。子代理用唯讀工具自己讀，
回來的只有一段筆記——那些檔案原文**不會進到主對話的上下文**，所以不會讀到後面
把前面擠掉。一個回合最多派 3 次。不想要就 `qwen_explore: false`。

剩下的是止血機制：
一個回合裡工具輸出會被重複計費（每一輪都要重送前面所有的結果），所以超過
`qwen_context_chars`（預設 80K 字元）時，較早的工具結果會被清掉。

**清掉之前 ccb 會先叫模型把它們濃縮成一段筆記**（活動列會說「已把 N 則較早的
工具結果濃縮成筆記」），所以重點會留下來，不會整批消失。上一輪的筆記會被
折進下一輪的筆記裡，不會一份一份疊上去。

還是不夠用的話，把 `qwen_context_chars` 與 `qwen_tool_budget_chars`（預設 120K）
一起調高；或者把問題切小——一次問一件事，本機 27B 的表現會明顯好很多。
嫌摘要那一次呼叫太慢可以 `qwen_compact_notes: false` 關掉，退回直接清掉。

**Q：Qwen 的回答結尾一直重複同一句話？**
那是本機模型接不下去時的退化行為（實測看過同一個片語連續七十幾次）。ccb 會
自己剪掉重複的部分、只留一份，並在活動列說「回答結尾一直重複同一段話（N 次）」。
偵測到之後也**不會再自動接續**——鬼打牆的模型再接只會更長，不會更好。

通常代表這一題問得太大（工具輸出額度用完、上下文被清掉太多，它手上已經沒有
材料了）。把問題切小一點會明顯改善。

**Q：思考被收成一行，想看內容？**
在 TUI 裡點那一行 `💭 思考 N 段` 就會展開，再點一下收回去（滑鼠預設是開的）。
如果你用 `/mouse` 關掉滑鼠去換取框選，摘要行的文字會跟著變成
「/think 展開，/mouse 後可點」——提示永遠是當下真的做得到的那一個。

`/think` 則是**整場對話**的總開關，一次把所有回覆的思考都攤開。想看的只是
眼前那一段時，用點的比較不會把前面的對話推出畫面。

**Q：Qwen 讓電腦變得很熱，怎麼停？**
生成時按「停止」（TUI 用 `/stop`）會立即中斷當前回合。模型仍留在記憶體中，
下一句不用重載；要完全釋放約 54 GB 記憶體，請關閉 `ccb chat` / `ccb tui`。
預設 `qwen_max_tokens: 2048`（單次模型呼叫上限）與
`qwen_max_iterations: 12`（一回合最多來回輪數）都會防止它無限產生；
若還想更快停，可把兩者都調小。

**Q：Qwen 一直重複呼叫同一個工具，是卡住了嗎？**
不會真的卡住：`ccb/agent/loop.py` 內建重複呼叫偵測，同一個工具用完全
相同的參數呼叫超過 3 次就會被拒絕執行，並提示模型換個做法或直接用已有
資訊回答；連續 3 輪工具全部失敗也會自動熔斷、強制模型直接回答。如果覺得
它繞太多圈才收斂，把 `.ai-shared/config.json` 的 `qwen_max_iterations`
（預設 12）調小，逼它更早進入最後一輪、關閉工具、直接給答案。

**Q：只想讓 Qwen 搜尋／讀公開網頁？**
把 `qwen_web_access` 設成 `true`。搜尋詞與讀取的公開頁會離開本機，但 shell 仍然
離線；下載只會建立工作區內的新檔，不覆寫、不解壓、不執行。若要求最新資訊而
這個能力關閉，Qwen 會明說未查證，不用模型記憶冒充搜尋結果。

**Q：想讓 Qwen 能跑任意網路指令（下載套件、`git clone` 之類）？**
把 `qwen_allow_network` 設成 `true`。**這會破壞「Qwen 的對話不會離開這台
Mac」的離線保證**——`curl` / `git clone` / `pip install` 等網路指令會被
放行，請只在你信任的專案裡開。

**Q：想讓 Qwen 完全回到純聊天，不要讀檔改檔跑指令？**
把 `qwen_tools` 設成 `false`。行為會退回舊版：Qwen 只根據你貼進輸入框的
文字回覆，不會呼叫任何工具。

**Q：想問專案外的檔案，例如另一個資料夾裡那份文件在說什麼？**
用 `/scope <目錄或檔案路徑>`——把專案**外**的一個目錄加進 Qwen 的唯讀範圍
（給的是檔案路徑會自動取它的所在目錄）。典型情境：在 A 專案裡開
`ccb tui`，卻想問「B 資料夾裡那份文件在講什麼」，打
`/scope /path/to/B資料夾` 就能讓 Qwen 讀到那邊的檔案。`/scope` 不接參數會
列出目前的範圍，`/scope clear` 清除。

跟 `/qperm full-access` 的關鍵差別：`/scope` **只放寬讀取**，寫入永遠只能
留在專案內，危險指令攔截也完全不受影響；`/qperm full-access` 則是把路徑
邊界與危險指令攔截**全部**解除，等同把 shell 交給模型。單純想讓 Qwen
讀一份專案外的參考資料，用 `/scope` 就夠、也安全得多；真的需要在專案外
寫檔或執行指令，才需要 `full-access`（且只該在你信任的專案裡開）。

`/scope` 加的範圍只在**本次工作階段**生效，關掉 `ccb tui` 就消失；要讓
它每次啟動都生效，把路徑寫進 `.ai-shared/config.json` 的
`qwen_extra_roots`（陣列，可放多個）。

**Q：Qwen 說「權限不足」是什麼意思？**
目前的 `qwen_permission` 等級不夠做這件事。三個等級：`read-only`（只能
讀）、`workspace-write`（預設，可在專案內寫檔與執行指令）、`full-access`
（解除路徑邊界與危險指令攔截，等同把 shell 交給模型）。跑 `ccb tools`
可以直接看到目前是哪個等級、哪些工具被擋下。把 `qwen_permission` 調高
一級即可，但 `full-access` 只該在你信任的專案裡開。

**Q：Qwen 的回覆常常被截斷？**
先看活動列說的是哪一種。

寫最終答案的那幾次呼叫（關工具逼結論、熔斷、補救）走的是
`qwen_final_max_tokens`（預設 8192），**不是** `qwen_max_tokens`——要調的是
前者。被砍斷時迴圈會自動接續最多 2 次，接完還沒寫完才會出現
「接續 2 次後仍未寫完」，那才是該調高 `qwen_final_max_tokens` 的時候。

`qwen_max_tokens`（預設已從舊版的 512 提高到 2048）是**單次模型呼叫**的上限，
管的是工具輪。工具層開啟後一回合會呼叫模型多次，拉高它只會讓單次輸出更完整，
不會讓整回合停不下來（回合本身仍受 `qwen_max_iterations` 與
`qwen_turn_timeout` 約束）；要寫很長的檔案內容（`write_file`）時才需要調它。

**思考模式會吃掉同一份額度。** 開了 `qwen_enable_thinking` 之後，`<think>`
內容跟答案共用同一個上限——實際發生過「130 段思考把 2048 吃光、回答只剩
半句」。收尾那幾次呼叫因此一律強制關閉思考，工具輪則不受影響。

**Q：很久沒用的 chat 對話送訊息失敗，說 session 已失效？**
CLI 會定期清理舊 session（Claude 預設約 30 天）。ccb 會自動重設該後端並提示
你重送——重送時會帶上完整對話交接，無縫接續，不會遺失任何內容。

**Q：這會多耗我的 Max Plan 額度嗎？**
`sync` 本身只搬文字。`chat` / `tui` 選 Claude 或 Codex 時會正常使用對應的
Max Plan 額度；選 Qwen 時不用雲端額度，但會使用這台 Mac 的 CPU/GPU 與約 54 GB 記憶體。

**Q：已經開著的 Claude / Codex 對話，怎麼拿到另一邊的最新內容？**
輸入「讀取交接」。AI 會重新讀 `.ai-shared/HANDOFF.md`（前提是同步已發生：
裝了 hook / 開著 watch / 或你在另一個終端機打過 `ccb sync`）。

**Q：我在 Codex（或 Claude）的對話框裡打 `ccb claude`，結果沒切過去？**
`ccb claude` / `ccb codex` 是 **shell 指令**，要打在終端機的提示字元（`$`）後面，
不是打在 AI 的對話輸入框裡。打在對話框裡，AI 會把它丟到自己的背景終端機執行，
新工具開在背景你看不到（Codex 可用 `/ps` 查看、`/stop` 關掉）。
正確流程：先離開目前的 AI（Codex：Ctrl+C 或 `/quit`；Claude：Ctrl+C 兩次），
回到 shell 再執行；或**另開一個終端機分頁**跑另一個工具。
ccb 會偵測這種情況並直接擋下提示，不會安靜地開在背景。

**Q：`ccb status` 說找不到 codex？**
重跑 `bash install.sh`。它會去 `~/.vscode/extensions/openai.chatgpt-*/bin/`
找擴充套件內附的執行檔。都沒有的話：`npm install -g @openai/codex`。

**Q：交接檔裡出現我不想要的內容？**
編輯 `.ai-shared/config.json` 調小 `max_msg_chars`，或 `ccb clear` 重來。
（過濾規則見 `ccb/claude_source.py`、`ccb/codex_source.py` 開頭的說明。）

**Q：換了一台機器 / 專案搬了位置？**
紀錄目錄是跟著「專案絕對路徑」的。搬位置後 `ccb init` 一次即可，
舊路徑的歷史不會跟過來（屬於舊專案）。

**Q：為什麼 Codex 端沒有像 Claude 那樣的自動 hook？**
Codex 沒有專案層級的 turn-end hook。替代方案：`ccb watch`（輪詢），
或養成用 `ccb codex` 啟動的習慣（前後各同步一次）。

## 已知限制

- **正在進行中的對話不會「即時推播」**到另一邊——同步以檔案為媒介，
  另一邊要嘛新開對話自動讀、要嘛你說「讀取交接」。
- 交接檔只收**你和 AI 的對話文字**，不含工具執行過程與思考過程
  （這是刻意的：那些雜訊很大，且對方 AI 可以自己重看程式碼）。
- 子代理（subagent）對話一律略過，避免重複與噪音。
- Qwen 現在有 20 個一般工具與 2 個 feature-gated parent worker 工具，依任務
  動態注入檔案、patch、Git、測試、shell、
  規劃、探索、結構化文件、圖片或受控 Web 能力；另可 opt-in 本機 MCP stdio
  connectors，但沒有遠端 MCP/OAuth 或 Claude/Codex 的內建 skill 選單整合（`Ctrl+K` skill
  選單只在 `/claude` 或 `/codex` 模式有內容）；工具的存取範圍僅限專案
  目錄，且受 `qwen_permission` 限制。
- Windows 未測試（路徑代稱規則與擴充套件路徑不同）。
- 圖片工作目前是**單一 ccb process 內 serial 執行**；沒有跨重啟續跑或同時跑
  兩張。一般自然語言改圖與 `/inpaint` 都由 Qwen-Image-Edit-2511 負責；
  mflux 0.19.x 的公開 Qwen CLI 沒有 mask 參數，因此 `/inpaint` 透過 repo-owned
  bridge 使用其 private denoising loop 加入 per-step latent mask。bridge 只驗證 0.19.x，
  升級 mflux 後必須先更新相容性測試。FLUX.1-Fill 目前不使用、不會自動下載或路由。
- 逐步預覽使用 mflux 0.19 的 experimental stepwise handler。它每一步都做一次
  full-resolution VAE decode，並反覆重建包含所有步驟的 composite；目前沒有 stride
  設定，尚未完成 preview on/off 真機 benchmark，所以 `image_preview_enabled` 預設
  `false`。開啟後中間圖可能比最終圖更早顯示，但整體推論也可能明顯變慢。


### 一邊跑 LLM 一邊生圖

本機 Qwen3.8-27B 一旦載入就常駐約 **50 GB**，閒著也佔著。如果你的流程是
「用 ccb 想生圖 prompt → 用另一個 MLX 程式生圖」，那是**接力不是並行**——
想完 prompt 之後那 50 GB 就純粹在跟生圖搶記憶體頻寬。

```
① 在 ccb 裡想好 prompt
② /unload          ← 把 50 GB 還回去
③ 去跑生圖
```

**同時載入兩顆模型是可行的**（例如 50.4 GB ＋ 39.3 GB ＋ 系統 ≈ 111 GB / 128 GB，
塞得下、不會失敗），只是兩邊都會變慢：擴散推論是**記憶體頻寬受限**的，
每一步都要把整份權重讀過一遍，兩個程序搶同一條匯流排，各自的有效頻寬就掉下來
（實測慢約 61%）。

但**這只影響什麼時候算完，不影響算出什麼**——同樣的 seed 與參數，
輸出是 bit-identical。所以真的想並行也沒問題，只是要精確計時就得挑機器空的時候。

`/status` 會顯示本機模型目前佔用多少，方便你判斷要不要卸。
