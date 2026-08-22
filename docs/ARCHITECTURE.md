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

- **雙層記憶**：Claude/Codex 有自己的原生 session，介面只補
  「seen 水位線之後」的缺口。Qwen HTTP 本身 stateless，每回合重帶近期
  完整對話，並用 `qwen_history_chars` 保守限制 prompt 大小。
- **Qwen 服務生命週期**：首次選用時由行程共用的 manager 啟動 MLX server；
  模型只載入一次，回合的「停止」只關閉 SSE 連線，ccb 離開時再終止整個服務。
  預設關閉 thinking，`qwen_max_tokens`（預設 2048）限制單次模型呼叫輸出；
  開了工具層後真正防止無界生成的是 `qwen_max_iterations` 與
  `qwen_turn_timeout`（見「本機 Qwen 的代理層」一節），`qwen_max_tokens`
  只約束單次呼叫的長度。
- **自動路由**（`router.py`）：後端選「自動」時，先用便宜模型（Haiku）把訊息
  分類成 `find_files / image / code / general`，再依 `config.json` 的 `routes`
  對應到後端+模型（找檔案→Sonnet、生圖/寫程式→Codex…）。分類器逾時/失敗
  自動退回關鍵字判斷，永不卡住。
- **AI 生圖**：生圖訊息路由到 Codex，它用內建 imagegen 技能（走 Max plan、
  免 API key）產出點陣圖到 `~/.codex/generated_images/`。`backends.py` 以
  mtime 掃出「這回合的新圖」（chat 單工，時間窗即可唯一對應），server 複製到
  `.ai-shared/chat/images/<對話>/` 並經 `/api/image`（擋路徑穿越）在對話中顯示。
- **seen 只在成功後推進**：後端回覆失敗時水位線不動，下次會重送缺口
  （寧可重複也不遺漏）。
- **busy 單工**：一次一則訊息，避免兩個 CLI 同時改 repo 的競態。
- **SSE 廣播**：多分頁一致；`delta`（回覆文字）與 `activity`（工具/指令活動）
  即時推送。
- **對話持久化**：`.ai-shared/chat/<id>.json` 原子寫入（tmp + replace）。
- **失效自動復原**：resume 失敗（CLI 清掉舊 session）時自動重設該後端的
  session_id 與 seen 水位線，下一則訊息以完整交接前言重開新 session。
- **安全**：網頁與 MLX 都只綁 127.0.0.1；Qwen adapter 也拒絕非 loopback URL。
  網頁所有請求檢查 Host/Origin（擋 DNS rebinding 與
  惡意網頁跨站呼叫）；busy 期間鎖住對話切換/刪除避免資料覆寫。
- **與 sync 的相容**：chat 的 prompt 含交接前言，會被 CLI 記進原生 session；
  `ccb sync` 收割時用 `markers.extract_chat_user_text()` 只取真正的使用者
  訊息，HANDOFF.md 不會被前言污染。

## 本機 Qwen 的代理層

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
                     └─► tools.execute()（經 Workspace 沙箱檢查）── 7 個工具之一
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
- **只給 7 個工具**（`ccb/agent/tools.py`）：教材（AI-Agent 精讀課 ch4
  實驗 4-5）實測，工具一多，小模型的選擇準確率會明顯掉下來；120 個工具
  全量注入對 Qwen3-4B 是災難。27B 好一些，但「讀／寫／改／列／找檔／
  找字／跑指令」已覆蓋 90% 的實際需求，再多只是稀釋注意力。
- **路徑邊界是硬邊界、指令黑名單是軟邊界**（`ccb/agent/sandbox.py`）：
  所有工具拿到的路徑都經 `Workspace.resolve()` 解 symlink 後比對是否仍
  在專案根目錄底下；指令黑名單擋得住「模型手滑」，擋不住蓄意繞過（macOS
  上的 `sandbox-exec` 已被 Apple 標為 deprecated，規則檔也難維護），所以
  `full-access` 等於把 shell 交給模型，只該在你信任的專案裡開。
- **預設離線**（`ccb/agent/sandbox.py`）：README 對使用者的承諾是「Qwen
  的對話不會離開這台 Mac」；若工具層放任模型 `curl` 出去，這個承諾就破了，
  所以網路指令預設一律擋下，要開得自己在 `.ai-shared/config.json` 打開
  `qwen_allow_network`。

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

## 設計決策記錄

- **為什麼用檔案而不是 MCP server？** 檔案對兩邊都是原生支援
  （CLAUDE.md / AGENTS.md 開場自動讀），零設定、零常駐程序、
  VSCode 擴充套件與終端機 CLI 行為一致；MCP 需要兩邊各自設定且 Codex
  端支援程度不一。
- **為什麼擷取原文而不是叫 AI 摘要？** 摘要要多花一次模型呼叫
  （消耗 Max Plan 額度），而且會有資訊遺失。原文 + 截斷 + 輪替
  已經把大小控制住。
- **為什麼 `ccb init` 不匯入全部歷史？** 舊對話多半和目前工作無關，
  灌進去只會稀釋交接檔；使用者要的話 `ccb sync --recent N` 隨時可補。
