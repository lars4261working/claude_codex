# 架構說明

## 設計原則

1. **不需要雲端 API key** —— Claude Code 與 Codex 走各自 CLI 內建的
   Max Plan 登入機制；Qwen 只透過 loopback HTTP 呼叫同一台 Mac 上的 MLX。
   原生 CLI 對話同步仍只讀它們寫在本機的 session 紀錄。
2. **模組化、單一職責** —— 每個 `.py` 檔只做一件事，模組間只透過
   `Project`（路徑/設定）與訊息 dict（`{"role": ..., "text": ...}`）溝通。
3. **核心零相依** —— ccb 本身只用 Python 標準函式庫；選用的 Qwen
   後端使用獨立 `mlx-lm` 環境。
4. **冪等與可恢復** —— `init` 可重複執行；同步靠水位線去重；
   交接檔過大自動輪替歸檔，不會無限膨脹。

## 資料流

```
                    （唯讀）                          （讀寫）
~/.claude/projects/<slug>/*.jsonl ──┐
                                    ├─► sync.py ─► .ai-shared/HANDOFF.md
~/.codex/sessions/****/*.jsonl ─────┘      │
                                           └─► .ai-shared/state.json（水位線）

CLAUDE.md ─（指示）─► Claude Code 開場先讀 HANDOFF.md
AGENTS.md ─（指示）─► Codex      開場先讀 HANDOFF.md
```

## 模組職責

| 模組 | 職責 | 關鍵函式 / 類別 |
|---|---|---|
| `config.py` | 所有路徑與設定的單一出入口；設定兩層疊加（內建預設 ← `config.json`） | `Project`、`find_root()` |
| `util.py` | 終端輸出（顏色、層級）、文字截斷 | `info/ok/warn/error`、`truncate()` |
| `context.py` | 交接檔的追加、輪替、歸檔、清空；段落（`## ` 開頭）是操作最小單位 | `Handoff` |
| `claude_source.py` | 解析 Claude Code JSONL；過濾 meta / sidechain / 系統注入 | `extract_messages()`、`project_slug()` |
| `codex_source.py` | 解析 Codex JSONL；用 session_meta 的 `cwd` 判斷專案歸屬；略過 subagent | `extract_messages()`、`belongs_to_project()` |
| `sync.py` | 增量同步的協調者；水位線讀寫 | `run_sync()`、`baseline()`、`rewind_recent()` |
| `launcher.py` | 同步 → 啟動 CLI → 再同步；自動尋找 codex 執行檔 | `launch()`、`find_codex()` |
| `initproj.py` | 建 `.ai-shared/`；把模板注入 CLAUDE.md / AGENTS.md（標記區塊，冪等） | `init_project()` |
| `hooks.py` | 在專案 `.claude/settings.json` 安裝 Stop hook | `install_claude_stop_hook()` |
| `cli.py` | argparse 分派，不含業務邏輯 | `main()` |

## 兩個 CLI 的紀錄格式

### Claude Code

路徑：`~/.claude/projects/<專案路徑代稱>/<session-id>.jsonl`
（代稱 = 絕對路徑中非 `[A-Za-z0-9-]` 的字元全部換成 `-`）

每行一筆 JSON，ccb 只取：

```jsonc
{"type": "user",      "message": {"content": "文字 或 block 清單"}}
{"type": "assistant", "message": {"content": [{"type": "text", "text": "..."}]}}
```

過濾規則：`isMeta`、`isSidechain`（子代理）、tool_result、
以 `<command-name>`、`<system-reminder>`、`Caveat:` 等開頭的系統注入。

### Codex

路徑：`~/.codex/sessions/YYYY/MM/DD/rollout-<時間>-<id>.jsonl`

第一行是 `session_meta`（含 `cwd` → 用來判斷屬於哪個專案；
`thread_source: "subagent"` → 子代理，整檔略過）。之後只取：

```jsonc
{"type": "event_msg", "payload": {"type": "user_message",  "message": "..."}}
{"type": "event_msg", "payload": {"type": "agent_message", "message": "..."}}
```

過濾規則：含 `<environment_context>`、`<user_instructions>` 的注入訊息。

## 水位線（去重）機制

`.ai-shared/state.json`：

```jsonc
{
  "sources": {
    "claude": {
      "files": {"/home/…/s1.jsonl": {"lines": 120}},   // 已處理到第 120 行
      "last_sync": "2026-07-23T14:40:41"
    },
    "codex": {
      "files": {"/home/…/rollout-a.jsonl": {"lines": 45, "match": true}},
      "last_sync": "…"
    }
  }
}
```

- 每次同步只讀水位線之後的新行 → **同一句話永遠不會匯入兩次**，
  同步操作可以任意頻繁地執行（hook、watch、啟動前後）。
- Codex 的 `match` 是「這個 session 屬不屬於本專案」的快取，
  避免每次同步都要開幾百個舊檔讀第一行。
- `ccb init` 會把既有紀錄整批標為已處理（`baseline()`），
  所以不會把幾個月的歷史灌進交接檔；要帶入近期對話用 `ccb sync --recent`。

## 交接檔輪替

- 追加後若 `HANDOFF.md` 超過 `max_handoff_kb`（預設 64KB），
  從最舊的段落開始搬到 `archive/HANDOFF-<日期>.md`（附加模式），
  保留最近約 `keep_recent_kb`（預設 32KB）。
- 這讓 AI 每次開場只需要讀一個小檔案，又不會遺失歷史（都在 archive/）。

## 統一對話介面（ccb chat）

TUI 切換流的交接單位是「整個 session」；統一對話介面把交接單位縮小到「單則訊息」。
**網頁（`ccb chat`）與終端（`ccb tui`）共用同一個回合引擎**，行為保證一致：

```
   瀏覽器 static/index.html            終端 curses（tui.py）
        │ HTTP + SSE                        │ 鍵盤 / 重繪
   server.py（網頁前端）             controller.py（終端前端核心，可測試）
        └───────────────┬───────────────────┘
                        │  emit(event) 過程事件 + TurnControl 停止
                   engine.run_turn ──── 單一回合邏輯（唯一實作）
                        │   自動路由 → 交接前言 → 串流 → resume 復原
                        │   → 推進水位線 → 儲存生成圖
              ┌─────────┼───────────┐
       router.py   conversation.py   backends.py
      （意圖分類） （對話/水位線）  ┌──┴───┬─────────┐
                                claude -p  codex exec  mlx_lm server
                                --resume   resume      127.0.0.1:8766
```

- **engine.run_turn** 是唯一的回合實作；兩個前端只提供 `emit`（網頁→SSE 廣播、
  終端→更新串流緩衝）與 `TurnControl`（停止）。改一次行為，兩個介面同時受惠、不分岔。
- **終端前端拆兩層**：`controller.py`（狀態機，無 curses，可單元測試）＋ `tui.py`
  （curses 檢視層，只把 `snapshot()` 畫出來）。換行用 `tuiview.py` 的 CJK 寬字元
  邏輯（curses 對寬字元換行不可靠，故自行預先斷行）。
- 事件迴圈為單執行緒（畫面→有 timeout 讀鍵→依 dirty 重繪）；後端串流在背景執行緒，
  透過 controller 的 on_update 觸發重繪；串流中鎖定送出、預設貼底捲動。

關鍵設計：

- **共用工作與資源完成契約**（`ccb/jobs/`）：使用 `--job-runtime enforce`
  啟動時，回合、shell/tests、圖片、Qwen request/explore、worker、MCP 和外層
  native CLI 具有 host-issued owner 與父子工作關聯。停止先回 ACK；資源未釋放
  時仍顯示 stopping/cleanup_failed，不保存已完成的 assistant 或提早放回容量。
  `/jobs`、`/job`、`/cancel` 與 Web 的版本化控制入口指向同一工作。
  模式在前端啟動時固定，預設仍為 legacy；操作、限制與回退見
  [Job runtime](JOB_RUNTIME.md)。
- **雙層記憶**：Claude/Codex 有自己的原生 session，介面只補
  「seen 水位線之後」的缺口。Qwen HTTP 本身 stateless，每回合重帶近期
  完整對話，並用 `qwen_history_chars` 保守限制 prompt 大小。設了
  `qwen_history_tokens` 之後改以模型自己的 tokenizer 計價，字元上限退居
  沒有 tokenizer 環境時的 fallback；兩者都走 `agent/budget.py` 這一個入口，
  回傳的計量一律帶「精確還是估算」，介面不會把估算講成精確。
- **Qwen 服務生命週期**：首次選用時由行程共用的 manager 啟動 MLX server；
  模型只載入一次，回合的「停止」只關閉 SSE 連線，ccb 離開時再終止整個服務。
  預設關閉 thinking，`qwen_max_tokens`（預設 2048）限制單次模型呼叫輸出；
  開了工具層後真正防止無界生成的是 `qwen_max_iterations` 與
  `qwen_turn_timeout`（見「本機 Qwen 的代理層」一節），`qwen_max_tokens`
  只約束單次呼叫的長度。**寫最終答案的那幾次呼叫（關工具逼結論、熔斷、
  補救、續寫）走獨立的 `qwen_final_max_tokens`（預設 8192）並強制關閉思考**
  ——思考跟答案共用同一個 `max_tokens`，收尾時開著會把答案腰斬；
  萬一還是被砍斷，迴圈會自動接續最多 2 次（規格 R-H18 / R-H19）。
- **Qwen 的推論後端**（`qwen_server`）：`mlx_lm` 只載語言部分（看不了圖），
  `mlx_vlm` 載完整權重（看得了圖，實測 51.4 GB）。兩者的 OpenAI 端點幾乎相容，
  差異集中在 `client.to_vlm_sampling()`（思考開關的位置）與 `model` 欄位的意思
  ——兩個都是**送錯不會報錯**的那種差異，細節見規格 `qwen-vision.md`。
- **本機圖片任務**（`imagegen.py` + `image_mask.py` + `imagejobs.py`）：mflux + MLX
  跑 Qwen-Image-2512 與 Qwen-Image-Edit-2511；`qwen_masked_edit_runner.py` 是 repo-owned
  per-step latent mask bridge，沿用同一組 Qwen Edit 與 Lightning 權重。`/image`、`/inpaint`、
  Qwen `generate_image` 與自動
  路由的 image 類都先交給同一個 **process-local、single-worker FIFO**
  manager；每件有穩定 job id、queue position、step/total/elapsed 與終態快照。
  因此同一行程最多只有一個 MLX 圖片推論，但 TUI 與 Web 都能繼續
  排隊、用 `/jobs` 查詢、用 `/cancel <id>` 精確取消；`/stop` 只取消當前
  所屬的圖片 job，不會誤傷其他排隊工作。Qwen 工具會等到 job 終態，
  只在成功且輸出檔仍存在時記錄「已改圖／已生圖」證據。POSIX runner 會自成
  process group；取消時整組 TERM→KILL，確認 descendants 消失後 FIFO 才啟動下一件。

  runner 仍共用頂層 `image_*` 設定；最終圖片走 `image` 事件 →
  `engine.store_image`。掛 LoRA 時 `--no-bake-lora` 與 `--guidance 1.0`
  同進同出；文字／海報拿掉 LoRA 改跑 16 步。有附圖時改走 edit runner，
  若只安裝生圖 runner 就在接任務前誠實拒絕；預設掛 edit 專用
  8-step Lightning（guidance 1.0），也可清空 LoRA 退回 30 步／2.5。

  遮罩任務不把 Qwen whole-image edit 後裁切冒充 inpainting：`image_mask.py` 先把
  EXIF 方向正規化、驗證 source/mask 同尺寸，以 128 門檻轉成白改黑留的二值遮罩，
  再把非 16 倍數尺寸向右／下補邊。bridge 只編碼一次 source，每個 scheduler
  step 都讓白區接受生成 proposal，並把黑區拉回同一 next sigma、使用同一
  noise 的 source latent。callback 在 clamp 之後才產生 stepwise preview。推論後再用
  同一遮罩做 final pixel fence，使黑區逐像素等於原圖，最後裁回原始大小。
  Qwen schema 只接收本回合兩張附圖中的 one-based `mask_image_index`，不讓
  模型自由提供任意本機路徑。缺 Qwen edit runner、bridge／驗證失敗都 fail closed，
  不下載、自動路由或退回 FLUX.1-Fill。

  bridge 目前使用 mflux 0.19.x 的 private Qwen loop API，因為公開 CLI 尚未
  提供 mask 參數。runner 在載入大型權重前固定檢查 0.19.x；版本不同就明確
  拒絕，必須先更新 bridge 與零模型相容性測試，不會靜默使用已變動的私有 API。

  `image_preview_enabled` 開啟時，各 runner 使用 job 專屬 stepwise 目錄；
  `imagegen` 只發布符合 step 命名、PNG signature/IEND 完整且單調遞增的檔案。
  manager snapshot 的私有 `preview_path` 不進 `as_dict()`，公開面只有
  available/step/total/revision。direct Web job 經 owner + opaque id + exact revision 的
  `/api/image/jobs/<id>/preview` 服務並加 `no-store`／`nosniff`；Qwen 工具事件則由
  `engine.store_preview_image` 原子複製到有界的對話預覽目錄，再只送相對路徑。
  預覽不進 Conversation、不能滿足 completion evidence，失敗也不改變最終 job。
  runner 終態會刪除 composite 與舊 step，只留最新可服務 PNG；terminal preview
  目錄上限 100，另一個仍存活 ccb process 的 active marker 不會被 pruning。
  `.ccb-masked-edit` 的 prepared source/mask/generated 工作檔在成功、失敗、取消後都清除，
  只有 `output/ccb-*.png` 最終圖保留。
  mflux 0.19 的 stepwise handler 每步額外 full-res VAE decode 並重建 composite，故
  預設 opt-in。manager 狀態不跨重啟，也不假裝能續跑 denoising；使用與實測限制見
  `docs/USAGE.md` 的本機生圖／已知限制。
  terminal conversation 落盤即使失敗也會在 `finally` 解除 owner busy、回滾
  記憶體內未保存的訊息，並由 TUI notice／Web SSE 明確回報，不會永久卡住。
  多個 terminal callback 的 snapshot/save/rollback 會序列化，避免一件失敗
  刪掉另一件已保存的訊息。後端原始圖檔若無法複製進對話
  圖庫，engine 會覆寫假成功文字與 completion，改報 `image_delivery` 失敗。
- **自動路由**（`router.py`）：後端選「自動」時，依 `router_backend` 用
  claude/qwen/keyword 其中一種方式判斷訊息意圖，再依 `route_bias` 套一層
  整體偏好，才決定實際的後端＋模型。類別、分類提示詞、關鍵字表全部由
  `config.json` 的 `routes` 生成，不寫死在程式碼裡——細節見「設定驅動的
  路由與提示詞設定檔」一節。分類器逾時/失敗自動退回關鍵字判斷，永不卡住。
- **AI 生圖／改圖**：預設 `image` 路由交給本機 Qwen，透過
  Qwen-Image 的工作佇列執行文字生圖、圖片編輯與遮罩局部重繪；進度與
  heartbeat 以不落盤的 `status` 事件覆寫，stepwise preview 用獨立的
  `image_preview` 事件更新。最終圖複製到
  `.ai-shared/chat/images/<對話>/` 並經 `/api/image`（擋路徑穿越）在對話中顯示。
  使用者若手動切到 Codex，仍可用它的內建 imagegen（Max plan、免 API key）；
  `backends.py` 會以 mtime 掃出這回合的新圖並交給同一套圖庫持久化。
- **seen 只在成功後推進**：後端回覆失敗時水位線不動，下次會重送缺口
  （寧可重複也不遺漏）。
- **busy 單工**：一次一則訊息，避免兩個 CLI 同時改 repo 的競態。
- **SSE 廣播**：多分頁一致；`delta`（回覆文字）、`activity`（要保存的工具／
  指令里程碑）與 `status`（只覆寫單行、不進 Conversation 的即時進度）分流推送。
- **對話持久化**：`.ai-shared/chat/<id>.json` 原子寫入（tmp + replace）。
- **失效自動復原**：resume 失敗（CLI 清掉舊 session）時自動重設該後端的
  session_id 與 seen 水位線，下一則訊息以完整交接前言重開新 session。
- **安全**：網頁與 MLX 都只綁 127.0.0.1；Qwen adapter 也拒絕非 loopback URL。
  網頁所有請求解析完整 Host/Origin authority，只放行精確 loopback
  hostname、HTTP scheme 與實際 server port（擋 DNS rebinding 與
  惡意網頁跨站呼叫）；busy 期間鎖住對話切換/刪除避免資料覆寫。
  Qwen 網路另分兩條能力軸：`qwen_web_access` 只開放原生的搜尋、
  讀取公開 HTTPS 靜態頁與受限下載（每次 redirect 都重驗 URL/DNS，
  TCP pin 到已驗證 public IP 但 Host/SNI/憑證仍用原 hostname；禁
  proxy/cookie/credential、限時限量、正文標成 untrusted data）；
  `qwen_allow_network` 才是放行 `run_bash` 的 curl、remote Git 與套件下載。
  前者開啟不會暗中放大後者。
- **與 sync 的相容**：chat 的 prompt 含交接前言，會被 CLI 記進原生 session；
  `ccb sync` 收割時用 `markers.extract_chat_user_text()` 只取真正的使用者
  訊息，HANDOFF.md 不會被前言污染。

### 設定面板：`/api/settings` 的白名單

`GET /api/settings`（`ChatServer.settings()`）回傳面板需要的完整狀態；
`POST /api/settings`（`ChatServer.update_settings()`）是**瀏覽器唯一能改到
`config.json` 的路徑**，因此刻意不做成「把 request body 直接
`dict.update()` 進 config」——那等於讓任何打得到這支 API 的請求（不只設定
面板本身）能任意改寫 `qwen_python`、`qwen_model_path` 這類會被直接拿去
`subprocess`/載入模型的路徑，一旦 `_origin_ok()` 的 Host/Origin 檢查被
DNS rebinding 或惡意頁面繞過，等級就是任意程式碼執行。

改成白名單逐一驗證：

- **`_ENUMS`**（`route_bias` / `router_backend` / `qwen_permission` /
  `claude_permission` / `codex_sandbox`）：值不在合法選項內直接拒絕，
  錯誤訊息列出允許的選項。
- **`_BOOLS`**（`qwen_tools` / `qwen_web_access` / `qwen_allow_network` /
  `qwen_project_memory`）：
  一律 `bool()` 轉型，不接受其他型別溜進去。
- **`qwen_max_iterations`**：`max(1, min(40, int(value)))` 夾在 1–40 之間，
  轉型失敗直接回錯誤（不是靜默夾成邊界值）。
- **`prompt_profile`**：非空值會先呼叫 `prompts.read_profile()` 驗證這個
  設定檔真的存在，不存在就回錯誤，不會先寫進去再讓後面的環節失敗。
- **白名單以外的任何 key**：一律回 400「不允許從網頁修改 {key}」，沒有
  例外——之後新增其他 `qwen_*` 這類危險設定，也不會意外被這支 API 打開。

`update_settings()` 成功後，若這次 patch 裡含 `prompt_profile`，會額外呼叫
`apply_prompt_profile()` 把取向寫進 `CLAUDE.md`/`AGENTS.md`，回傳訊息會是
跟 `ccb prompt use` 相同的時間差提醒（Qwen 下一則生效、Claude/Codex 要等
新 session）。

寫入成功後 `_handle_settings()` 會 `hub.broadcast({"type":
"settings_changed"})`，沿用本節前面「SSE 廣播」用的同一條事件流。前端收到
這個事件時，只有**目前正開著設定面板的分頁**會重新 `GET /api/settings`
刷新顯示；沒開面板的分頁不受影響，下次打開時自然拿到最新值，不需要額外
處理。

## 斜線指令與對話壓縮

### 為什麼指令集中在 commands.py 的註冊表

`ccb tui` 的每個 `/` 指令都是一筆 `Command`（`ccb/chat/commands.py`）：
名稱、所屬分組、一句話說明、處理函式、參數提示、別名。指令**不**散落在
`controller.py` 或 `tui.py` 裡各自 `if line == "/xxx"` 判斷，因為說明
（`/help`）、自動補全（`Tab`、輸入 `/` 時的提示列）、錯字建議
（「你是不是要打 …」）這三件事都得讀同一份「目前有哪些指令」的清單——
分開維護遲早會兜不攏（例如補全知道某個指令，`/help` 卻忘了列）。做成
同一份 `COMMANDS` 註冊表後，`help_lines()` / `suggest()` /
`did_you_mean()` / `dispatch()` 全部從這裡讀，新增一個指令只要加一筆
`Command`，三件事自動一起跟上，不需要改三個地方。

`dispatch()` 找不到指令時用 `difflib.get_close_matches()`
（`did_you_mean()`，`cutoff=0.6`）給一個最接近的既有指令名或別名；
`suggest()` 給 `Tab` 補全與提示列用，依 `ALL_NAMES`（含別名，已排序去重）
比對前綴。

### controller 與 view 的分工：request_view()

`TuiController`（`controller.py`）是無 curses、可單元測試的狀態機；
`_View`（`tui.py`）只負責把 `snapshot()` 畫出來、把按鍵丟進
`handle_input()`。但有些事只有握著 curses/終端機的 view 做得到——開一個
浮層選單（`/resume`、`/help`）、把文字填進輸入框（`/rewind` 把上一輪的
問題放回去讓你改寫）、切換終端機的滑鼠回報（`/mouse`）。controller 處理
指令時不能直接動 curses 物件，所以改用排隊機制：

```
commands.py 的 handler          controller.request_view(kind, payload)
        │                              │  append 進 view_requests
        ▼                              ▼
   純狀態變更（mode/conv/…）    tui.py 每次 _submit() 之後
                                 呼叫 take_view_requests() 取出並執行
```

目前有三種 `kind`：`request_view("overlay", "conv")`（`/resume`，開對話清單
浮層）、`request_view("input", text)`（`/rewind`，把文字填回輸入框）、
`request_view("mouse", enabled)`（`/mouse`，切換終端機滑鼠回報）。
`take_view_requests()` 是唯一的消費點，取出後立刻清空，保證同一個請求
不會被執行兩次。

### 壓縮的資料流與 role="summary"

`/compact`（覆蓋對話）與 `/recap`（只顯示不修改）共用 `compact.py`：
`resolve_backend()` 先把 `compact_backend` 的設定值（預設 `"auto"`）解析成
實際要用的後端——`"auto"` 不是隨機挑，是「用最省的那個」：探測本機 Qwen
服務是否**已經**載入（`backends._qwen_health()` 打一次健康檢查），已載入
就用它（免費、離線、不動 Max Plan 額度），否則不為了摘要另外花好幾分鐘去
載 52 GB 權重，退回 Claude haiku；`controller.start_compact()` 會把
`resolve_backend()` 回傳的原因文字（例如「本機 Qwen 服務已載入，直接用
它」）用 `notify()` 顯示出來，讓使用者知道這次摘要實際跑在哪。解析出後端
之後，`build_transcript()` 把訊息攤平成摘要器讀得懂的文字（從最新往回收，
超過 `_TRANSCRIPT_LIMIT` 就丟最舊的）→ `build_prompt()` 包成帶
`<ccb-internal>` 標記的 prompt → `summarize()` 用解析出的後端／
`compact_model` 跑一次真模型呼叫（不是規則式抓關鍵字）→ 拿到摘要文字後，
`/compact` 才呼叫 `compact()` 真正動對話；`/recap` 到這步就結束，只把
結果丟回聊天視窗。

`compact()` 產生的訊息既不是 user 也不是 assistant，而是第三種角色
`role="summary"`——渲染層要看得出「這裡壓縮過」，模型也要看得到「這是
摘要，不是誰說過的話」的明確標示。這個角色在四個地方各自渲染：

| 位置 | 檔案 / 函式 | 呈現方式 |
|---|---|---|
| 送給 Qwen 的訊息清單 | `conversation.py` `build_messages()` | 放在 `role="user"` 位置（給模型的背景資料，不是模型說過的話） |
| Claude/Codex 的交接前言 | `conversation.py` `_format_gap()` | `【先前 N 則對話的摘要】` 標籤 |
| 終端 UI | `tuiview.py` `build_lines()` | `✻` 開頭、`meta` 樣式（跟一般回覆的顏色不同） |
| 網頁 UI | `static/index.html` | `.msg.summary` class（淡化透明度 + 左邊框） |

### 壓縮時必須修正水位線

`conv.backends[*]["seen"]` 記的是「這個後端已經看過對話前幾則」的**訊息
索引**。壓縮把 `conv.messages` 前面一段整串換成一則摘要，索引整體往前
位移；`compact()`（`compact.py`）壓縮完一定要跟著位移每個後端的 `seen`
（`seen - cut + 1`，並夾在 `[0, len(messages)]` 之間），否則下次
`build_prompt()` 算交接缺口時，索引指向的位置已經是別的訊息，會把不該
重送的內容再送一次，或者漏送真正沒看過的部分。同一個坑
`controller.pop_last_exchange()`（`/rewind`）也處理過一次——凡是會讓
`conv.messages` 長度改變的操作，都要重新檢查水位線。

### 摘要 prompt 不能污染 HANDOFF.md

`compact.py` 的摘要 prompt 開頭帶 `markers.CCB_INTERNAL_MARKER`
（`<ccb-internal>`）。這個 prompt 會被摘要用的後端 CLI（Claude/Codex）
原封不動記進它自己的原生 session 紀錄，而 `ccb sync` 又會去讀那份紀錄；
`claude_source.py` / `codex_source.py` 的 `_SKIP_MARKERS` 清單裡有這個
標記，比對到就把整筆訊息略過，不會被收進 `HANDOFF.md`——跟 chat 本身的
交接前言用同一套機制（`CHAT_PREAMBLE_PREFIX` / `extract_chat_user_text()`）
處理，差別只在交接前言是「取出真正的使用者訊息保留」，`ccb-internal`
是「整筆都不是真人講的話，直接丟棄」。

### 啟動畫面：kind="startup" 浮層

`ccb tui` 開啟時預設會先顯示一個浮層（`tui.py` 的 `open_startup()`），
讓使用者動手之前先看到「在哪個資料夾、用哪個 AI、有哪些對話」。這個浮層
跟 `Ctrl+P` / `Ctrl+K` / `Ctrl+L` 開的其他浮層共用同一套 `self.overlay` /
`_draw_overlay()` 機制，只是多用到兩個既有機制原本沒用上的地方：

- **`ov["head"]`**：`_draw_overlay()` 原本只畫「標題 + 可選項目清單」，
  啟動畫面多帶一個 `head`（`controller.startup_info()` 產生的環境摘要
  行清單），畫在標題與選項之間、用一條 `─` 分隔線隔開；目前只有
  `kind="startup"` 會帶這個欄位，其餘浮層種類（`model`／`skills`／
  `conv`／`info`）都不帶。
- **對話區讓位**：`draw()` 平常會呼叫 `_draw_conversation()` 把訊息畫在
  版面中段，但 `self.overlay["kind"] == "startup"` 時整段跳過——舊對話
  從浮層兩側露出來會很亂，而且使用者這一刻還沒決定要不要接續它，讓
  啟動畫面獨佔版面比較乾淨。

要不要顯示由三處共同決定：`config.json` 的 `tui_startup`（預設
`true`）驅動 `TuiController.show_startup`；`ccb tui --no-splash` 把
`run_tui(project, splash=False)` 的 `splash` 參數釘死成 `False`；
`_main()` 用 `ctl.show_startup if splash is None else splash`，讓命令列
旗標蓋過 config、兩者都沒指定時才看 config 的值。

### extra_roots：`/scope` 只放寬讀取，不放寬寫入

`/scope`（`commands.py` 的 `_cmd_scope` → `controller.add_scope()`）把一個
目錄加進 `TuiController.extra_roots`——只存在記憶體，不寫回
`config.json`，所以只在本次工作階段生效；送出訊息時
`controller._process()` 把它跟 `config.json` 的 `qwen_extra_roots` 一起
放進這回合的選項，最終在 `backends.py` 建立 `Workspace` 時傳入
`extra_roots=`（`Workspace.__init__` 只收下真正存在的目錄，壞路徑直接
跳過，不會讓整個工具層掛掉）。

真正放寬的地方在 `Workspace.resolve(..., for_write=...)`
（`ccb/agent/sandbox.py`）：路徑先跟專案根 `self.root` 比對，在裡面就
放行；不在裡面時，只有 `for_write=False`（讀取）才會再比對
`self.extra_roots`，`for_write=True`（寫入）完全不看 extra_roots——
所以額外範圍**只能讀，寫入永遠只能落在專案根**。這正是 `/scope` 與
`/qperm full-access` 的關鍵差別：`full-access` 是把 `Workspace.level`
拉到 `PERMISSION_LEVELS["full-access"]`，讓 `resolve()` 整段路徑邊界
檢查直接跳過（`check_command()` 的危險指令黑名單也一併失效）；`/scope`
完全不動權限等級，只是多給 `resolve()` 一份「讀取時可以放行的根目錄
清單」。

## 本機 Qwen 的代理層

> trajectory、AgentStatus、semantic outcome、evidence、restart、衝突保護、
> 隱私匯出與 rollout 的完整控制面見
> [Qwen Agent 控制面、稽核與評估](QWEN_CONTROL_PLANE.md)。

Claude 與 Codex 各是「把 prompt 丟給一個本身就有完整 harness 的 CLI」——
工具、權限、截斷、收斂全部是 `claude` / `codex` 自己的事，ccb 只負責交接
上下文。Qwen 沒有這種 CLI，所以 **harness 是 ccb 自己實作的**，全部放在
`ccb/agent/`：

```
engine.run_turn
   └─ qwen_history = conversation.build_messages(backend, qwen_history_chars)
        └─ QwenBackend.run（ccb/chat/backends.py）
             ├─ _QWEN_MANAGER.ensure()          確保 mlx_lm server 已啟動
             ├─ Workspace(root, permission, …)  建立本回合的沙箱
             ├─ prompt.build_system_prompt()    組系統提示詞（身分/規範/環境/專案記憶）
             ├─ messages = [system] + qwen_history + [這次的 user 訊息]
             └─ run_agent_loop（ccb/agent/loop.py）
                     │  模型 ⇄ 工具，來回直到給出最終回答或觸頂約束
                     │
                     ├─► MlxClient.stream() ──POST /v1/chat/completions──► mlx_lm server
                     │        ▲                                                 │
                     │        └──────────────── tool_calls ─────────────────────┘
                     └─► tools.execute()（經 Workspace 沙箱檢查）── 當回合工具包之一
```

可寫 delegation 仍由同一個 parent loop 控制，但不共用它的 worktree、client、
訊息或 event journal：

```text
parent run_writable_workers
   ├─ clean Git / HEAD / tree / scope manifest admission
   ├─ worker 1: fresh client + detached worktree + reduced tools ─┐
   └─ worker 2: fresh client + detached worktree + reduced tools ─┴─ bounded patches
parent merge_worker_patches
   └─ revalidate → shadow integration worktree → combined patch → apply once to main
parent run_tests
   └─ 唯一可滿足 post-merge verification 的測試證據
```

### 為什麼 Qwen 走 build_messages() 而不是 build_prompt()

Claude/Codex 有自己的原生 session（`claude -p --resume` / `codex exec
resume`），介面只需要把「它沒看過的部分」壓成一段交接前言＋新訊息，也就是
`conversation.build_prompt()`——回傳**單一個字串**。CLI 內部自己有完整的
角色結構與工具迴圈，ccb 不需要、也不應該插手。

Qwen 沒有原生 session，而且現在自己跑一個 agentic 迴圈：工具呼叫的結果依
OpenAI tool-calling 慣例**必須**是 `role="tool"` 的訊息。如果像
`build_prompt()` 一樣把整段歷史攤平成一個 user 字串，模型看到的只是「一則
很長的使用者訊息」，assistant／tool 的角色分野消失，多步推理的因果鏈會
斷掉。更關鍵的是 **Qwen3 的 chat template 會用「最後一則真正的 user 訊息」
當界線，清掉更早的思考內容**（避免 `<think>` 區塊無限累積、也避免舊思路
污染新一輪）。工具結果如果被誤標成 `role="user"`，等於每次工具回傳都觸發
一次「清界線」，把模型在這個回合裡剛建立的思考脈絡砍斷。所以 Qwen 改走
`conversation.build_messages()`——把歷史轉成真正的
`{"role": "user"/"assistant", "content": ...}` 清單，工具結果由
`ccb/agent/loop.py` 在迴圈內以 `role="tool"` 訊息附加，全程不再插入假的
user 訊息。

### 關鍵設計決策

- **工具參數 schema 只用 `string` / `boolean`**（`ccb/agent/tools.py`）：
  mlx_lm 用 `mlx_lm/tool_parsers/qwen3_coder.py` 解析 Qwen3 的
  `<function=名稱><parameter=名稱>值</parameter></function>` 格式，並依
  schema 的 `type` 做轉型；轉型失敗（例如 `int("2000 行")`）會讓**整個
  tool call 被靜默丟棄**，沒有補救機會。所以 schema 一律宣告 `string`
  （parser 對 string 原樣回傳、不拋例外），數字改由 ccb 自己用
  `_as_int()` 寬鬆轉型——這是刻意的防呆，不是偷懶。
- **代理狀態列附在最後一則工具結果尾巴，不另開 user 訊息**
  （`ccb/agent/prompt.py` 的 `build_status_bar()`）：理由與上面相同——
  插一則假的 user 訊息會被 chat template 當成新的清界線，破壞多步推理的
  連貫性。
- **20 個一般工具加 2 個 feature-gated parent 工具、每回合只注入必要工具包**
  （`ccb/agent/tools.py`）：
  教材（AI-Agent 精讀課 ch4 實驗 4-5）實測，工具一多，小模型的選擇準確率
  會明顯下降。因此 schema 維持靜態與位元組穩定，backend 再依 chat / read /
  coding / document / image / web 意圖挑子集；研究 Web pack 不含下載寫檔能力，只有明確
  下載意圖才加入 `download_file`；有歧義或明確設定 `qwen_tool_names` 時保守保留
  完整允許集合。這補上 patch、Git 與結構化測試能力，又避免每輪塞入全量工具。
- **token 精確性必須帶 scope 與 provenance**（`ccb/chat/tokens.py`）：system
  Python 不複製 ML dependency，而是在 MLX venv 用常駐 helper 載入設定模型的
  tokenizer/chat template；純文字請求連工具 schema 一起計數，含圖請求改用
  MLX-VLM `/v1/responses/input_tokens` 計入 vision preprocessing。helper 或 endpoint
  不可用時只允許標成 estimate，模型完成後的 server usage 仍是權威觀測值。
- **Office package 是不執行的資料，不是一般 ZIP**（`ccb/agent/documents.py`）：
  所有 DOCX/XLSX/PPTX 先做 member count/path/encryption/expanded-size/compression/XML
  limits，再以 ElementTree 讀必要 parts，不把 member 解壓到 workspace。修改要求
  同回合 read-before-write、來源 mtime 未變、不同且不存在的同副檔名輸出；暫存
  package 重驗後用 atomic no-overwrite link 發布。PDF 只經有 timeout 的 Poppler
  probes 讀取，不提供假 edit。
- **MCP discovery、model schema 與 execution authority 是三層**
  （`ccb/agent/mcp.py`）：功能預設關閉，只執行 user config 的固定 argv；MCP
  initialize/tools-list 得到的 schema 先做大小與結構驗證，再和 per-server allowlist
  取交集並 namespace。相關性選擇只決定「送哪些 schema」，真正 execute 還要通過
  per-turn `ToolContext.allowed_tools` 與預設首次確認。execution session lazy 啟動，
  呼叫前重新驗證 schema，timeout/stop/protocol error 會清掉該 process group，回合
  結束再關閉其餘 session。annotations 不受信任，binary/base64 不進模型 context。
- **工具路徑檢查與 shell OS 隔離分開管理**（`ccb/agent/sandbox.py`）：
  所有工具拿到的路徑都經 `Workspace.resolve()` 解 symlink 後比對是否仍
  在專案根目錄底下；legacy parent `run_bash` 指令黑名單擋得住「模型手滑」，
  擋不住蓄意繞過，所以 `full-access` 等於把 shell 交給模型，只該在你信任的
  專案裡開。這不等同 worker 測試：worker 沒有 generic shell，且只在 macOS
  透過 Seatbelt 執行辨識出的 Python runner；sandbox 不存在時 fail closed。
  parent 可明確選用 `required + podman`，在 Linux image 的私有 namespace 與
  tmpfs 副本執行，清除後代、驗證 container 移除後才回寫一般檔案。工作區與
  host inode 沒有可寫 bind；遇到 alias、concurrent edit、取消或 timeout 拒絕
  發布。macOS 與 Linux arm64 的真 CLI/HTTP/TUI gates 已通過，完整範圍、
  Linux ABI／大小限制與回退方式見 [PROCESS_SANDBOX.md](PROCESS_SANDBOX.md)。
- **可寫 worker 的權力小於 parent**（`ccb/agent/workers.py`）：只有乾淨 Git
  checkout 可進入；每個 assignment 固定 base、獨立 detached worktree 與 normalized
  scope；`.git`、`.gitattributes`、`.gitignore` 與 `.ai-shared` 都是 protected，
  Git control files 僅能由 parent 串行處理。worker schema 與 execute gate 共同排除
  generic shell、Web、圖片、問答、explore 與遞迴 delegation；寫入 handler 另做
  scope enforcement。搜尋是 literal-only，測試 process 的檔案、網路、exec/fork
  權限受 Seatbelt 限制，pipe 則全程排空到有界 head/tail buffer。worker edit/test
  event 不會匯入 parent，只有 single-use bundle 通過獨立 patch parser、shadow
  integration 與最後 main preflight 後的 parent merge，才產生 mutation evidence。
- **取消與併發是雙層界線**：backend 用 thread-safe registry 管 parent/worker
  `MlxClient`、shared stop、thread 與 cleanup；`/stop` 先 snapshot 再於 lock 外
  close/join/cleanup，client-creation race 會在送 request 前關閉。merge 在 main
  publication 前檢查 stop；一旦進入原子 apply，則完成驗證或 rollback 後才返回，
  不留下模糊的半套用狀態。process-wide gate
  最多放行兩個 worker request；ccb 自啟的 mlx_lm 同時設定 prompt/decode cap=2，
  mlx_vlm 設 max sequences=2。外部服務無法驗證原生 cap 時有效值降為 1。
  這是安全上限，不是線性加速承諾。
- **預設離線，Web 與 shell 網路分離**（`ccb/agent/sandbox.py`）：
  `qwen_web_access` 與 `qwen_allow_network` 預設都是 false。前者是可審計的
  `web_search` / `read_webpage` / `download_file` capability，同時在 schema
  選擇與 execute 時強制；後者才解鎖 shell 網路。Web 正文與搜尋摘要
  都置於明確的 untrusted boundary，來源 URL 與下載哈希另存結構化
  event；checkpoint 不寫入 query、URL、正文、header 或臨時路徑。
  取消是 cooperative：請求前與 body chunk 之間立即生效；正卡在
  standard-library DNS/connect/TLS/read syscall 時只能等 socket timeout，
  不宣稱 hard real-time preemption。
  下載 publish 另以 pinned workspace/parent directory fd 與 no-follow walk
  防止等待網路期間的 symlink TOCTOU；已讀來源 registry 也會移除模型正文裡
  未登記的 HTTPS citation，並將驗證後文字對齊回串流 parts。
  串流階段網址不可點；最終 renderer 也只對 prose 轉換來源連結，
  inline/fenced code 裡的 literal URL 不會重新變成可點 citation。

### mlx_lm 原生 tool calling 的實測事實

以下是在本機實測 mlx_lm 0.31.3 + Qwen3.8-27B 得到的結果（記錄於
`openspec/project.md`「實測依據」），不是推論：

- **mlx_lm 對 Qwen3.8 原生支援 tool calling，且會自動推斷 parser**：
  `tokenizer_utils._infer_tool_parser()` 讀到 chat template 裡的
  `<tool_call>\n<function=` 樣式，就會選用
  `mlx_lm/tool_parsers/qwen3_coder.py` 當這個模型的 tool_parser
  （對應屬性 `has_tool_calling=True`、`tool_call_start="<tool_call>"`）。
- **格式是 XML，不是 JSON**：Qwen3.8 的 chat template 實際輸出的 tool
  call 長這樣：`<tool_call><function=名稱><parameter=名稱>值</parameter>
  </function></tool_call>`。請求裡帶 `tools` 時，mlx_lm 的產生器會盯住
  `<tool_call>` / `</tool_call>` token，把中間文字切出來交給
  `qwen3_coder.py` 解析，再轉成 OpenAI 格式放進
  `choices[0].delta.tool_calls`——UI 看到的 `content` 不會混進這些 XML
  標記，且串流時 `tool_calls` 是完整物件、不是逐字分片。
- **轉型失敗會靜默丟棄整個 tool call**：`qwen3_coder.py` 的
  `_convert_param_value()` 對宣告成 `"type": "integer"` 的參數會呼叫
  `int(值)`，模型回 `"50 行"` 這種字串就 `ValueError`；上層
  `ToolCallFormatter.__call__()` 只記一行 warning 就 `continue`，
  丟掉整個呼叫——這正是 `ccb/agent/tools.py` 的參數 schema 只敢宣告
  `string` / `boolean` 的唯一理由（見上一節「工具參數 schema 只用
  string / boolean」）。ccb 這邊看到的訊號只有「`finish_reason=
  tool_calls` 但一個 `tool_call` 都沒有」（`ccb/agent/client.py` 的
  `StreamResult.dropped_tool_calls`；`run_agent_loop` 會憑這個訊號讓
  模型重來一次）。

因此 `ccb/agent/client.py` 自己另外實作一份文字保底解析
（`parse_tool_calls_from_text()`），同時處理上述 XML 格式與
`<tool_call>{"name":...,"arguments":{...}}</tool_call>` 的 JSON 格式，
換模型或換推論後端時不會整組壞掉。

## 設定驅動的路由與提示詞設定檔

`router.py`（自動路由）與 `prompts.py`（提示詞設定檔）都刻意做成「行為
由 `.ai-shared/config.json` / `.ai-shared/prompts/*.md` 決定，程式碼裡不
寫死類別或文案」，理由跟其他設定驅動的模組（`commands.py` 的 `COMMANDS`
註冊表）一樣：新增一種取向或一個路由類別不該要求改程式碼。

### 分類提示詞由 routes 的 description 組成

`_routes(project)` 把 `config.json` 的 `routes` 讀成
`{name: {backend, model, description, keywords}}`（壞掉的項目直接略過，
全壞才給一個保底的 `general`）。`build_prompt(routes, message)` 逐一把
`- {name}：{description}` 接起來，包進固定的頭尾（「你是一個意圖分類器
…」／「只回覆一個代號（…）：」），組成送給分類器的完整提示詞——這是
`_classify_by_claude()` 與 `_classify_by_qwen()` 共用的同一個函式，兩個
分類器看到的類別說明永遠一致。**改某個類別的 `description` 就是改分類
取向，不用碰 `router.py`**；新增類別也只要在 `routes` 加一個 key，
`build_prompt()` 與 `classify_by_keyword()` 的關鍵字表都會自動涵蓋。

### classify() 的分派與 apply_bias() 的疊加

```
classify(project, message)
   │
   ├─ router_backend == "claude" → _classify_by_claude()（呼叫 claude -p --model <router_model>）
   ├─ router_backend == "qwen"   → _classify_by_qwen()（先探測本機服務是否已載入，
   │                                未載入直接回 None，不為了分類另外去載 52 GB 權重）
   ├─ router_backend == "codex"  → 目前無實作（codex 沒有便宜的一次性分類模式），直接 None
   └─ 以上任何一個回傳 None（逾時/找不到執行檔/服務未載入）
         → classify_by_keyword()：逐一比對每個類別的 keywords，CJK 用子字串、
           純 ASCII 用詞邊界（`(?<![a-z])word(?![a-z])`，避免 fix 命中 prefix）

routes[category] 選出 (backend, model) 之後
   └─ apply_bias(project, backend, model, category) 依 route_bias 再調整一次：
        "balanced" → 原樣返回
        "local"    → 一律改成 backend="qwen"（本來就是 qwen 時不動；
                      image 也包含在內）
        "quality"/"fast" → 查 bias_models[bias][backend]，有值就換成該模型；
                      Qwen 沒有對應項目，所以這兩種取向不影響 Qwen 用的模型
```

`classify()` 永不拋例外（分類失敗絕不能拖垮送訊息），回傳
`{"backend", "model", "category", "reason"}`；`reason` 會標出這次是
「模型分類」「本機分類」還是「關鍵字」判斷、以及是否套用了 bias（例如
「模型分類 → image（取向 local → 改用本機 Qwen）」。只有原本就是
Qwen 時 backend 不變，`reason` 也不會重複附註 bias，因為
`apply_bias()` 這時回傳的說明文字是空字串。

### 提示詞設定檔在三個後端各走哪條路徑

`prompts.py` 是純儲存層（讀寫 `.ai-shared/prompts/*.md`，`MAX_PROFILE_CHARS`
= 20,000，`normalise_name()` 擋路徑分隔符號，`read_profile()` 找不到專案內
的檔案會 fallback 到 `templates/prompts/` 的內建範例），本身不管怎麼套用
到後端；套用邏輯分兩條路：

- **Qwen**：`engine.run_turn()` 組 `backend_options["qwen"]` 時呼叫
  `prompts.active_text(project)`，把目前啟用的取向文字接在
  `qwen_system_prompt` 前面（`profile + "\n\n" + 原本的 qwen_system_prompt`）。
  每回合都重新組一次，所以 `/prompt` 切換**下一則訊息就生效**，不需要
  重開任何東西。
- **Claude / Codex**：`initproj.apply_prompt_profile()` 把
  `prompts.active_text(project)` 寫進 `CLAUDE.md` / `AGENTS.md` 的
  `<!-- ccb:prompt:begin/end -->` 受管區塊（`_replace_block()`，跟交接
  用的 `<!-- ccb:begin/end -->` 是分開的兩個區塊，換取向不會動到交接
  指示，反之亦然）。這兩個 CLI 的系統提示詞組裝在它們自己的 harness 裡，
  ccb 沒有插手的管道；`CLAUDE.md` / `AGENTS.md` 正是官方設計給「專案層
  指示」的地方，所以借道於此——代價是**已經在跑的 session 讀不到**，要
  等 Claude/Codex 下一次開新 session 才會讀進去。`apply_prompt_profile()`
  在 `ccb prompt use` / `ccb prompt off` / `ccb prompt delete`（`cli.py`）、
  `/prompt`（`controller.set_prompt_profile()`）、以及 `ccb init` 時都會
  呼叫；取向為空字串時 `_replace_block()` 會把區塊整個移除，不留空殼。

## 設計決策記錄

- **為什麼 Claude/Codex 的交接仍用檔案而不是 MCP server？** 檔案對兩邊都是原生支援
  （CLAUDE.md / AGENTS.md 開場自動讀），零設定、零常駐程序、
  VSCode 擴充套件與終端機 CLI 行為一致；MCP 需要兩邊各自設定且 Codex
  端支援程度不一。這不妨礙 Qwen 另外以 opt-in MCP stdio client 連接使用者設定的
  應用程式工具；兩者解決的是不同問題。
- **為什麼擷取原文而不是叫 AI 摘要？** 摘要要多花一次模型呼叫
  （消耗 Max Plan 額度），而且會有資訊遺失。原文 + 截斷 + 輪替
  已經把大小控制住。
- **為什麼 `ccb init` 不匯入全部歷史？** 舊對話多半和目前工作無關，
  灌進去只會稀釋交接檔；使用者要的話 `ccb sync --recent N` 隨時可補。
