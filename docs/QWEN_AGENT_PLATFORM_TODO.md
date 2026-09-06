# Qwen Agent 平台擴充待辦

> 狀態：平台 backlog；Job／工具 registry 基礎已由 Harness OpenSpec 實作，其餘仍依各里程碑驗收
>
> 更新日期：2026-09-06
>
> 範圍：Qwen Agent 的工作生命週期、Skills、動態工具、LSP、hooks、通用多 agent、
> session 安全、進階 MCP、開發工具、plugins、記憶與遠端控制
>
> 不包含：Web／TUI 遮罩繪製與自動分割；該項目已有
> [獨立實作代辦](MASK_EDITOR_AUTO_SEGMENTATION_TODO.md)

這份文件是後續產品 backlog。2026-09-06 的[Harness 交付紀錄](plans/harness-evolution-20260906/implementation.md)提供 Job、工具 lifecycle 與模型能力基礎；Skills、LSP、遠端 MCP 等不因基礎已完成而自動勾選。
開始任何里程碑前，必須先建立獨立 change、確認範圍與驗收條件；只有程式、測試及
實機驗證都完成後，才能在本文件勾選完成並更新
[現況功能總覽](QWEN38_CCB_FEATURES.md)。

## 1. 目標

目前 ccb 的強項是三後端交接、本機 Qwen 工具迴圈、完成契約、精確 token、
結構化文件、受控 Web、圖片生成／改圖，以及有嚴格合併條件的可寫 worker。
下一階段不是把其他 agent 的每個指令照搬進來，而是補上三種平台能力：

1. **可看見、可取消、可恢復**：長任務不能只剩一個轉動中的游標；使用者要知道
   現在處於哪個階段、是否仍有 heartbeat、在等誰，以及停止後留下什麼。
2. **可擴充但不擴權**：Skills、MCP、LSP、hooks 與 plugins 都要共用同一份
   capability registry；「被發現」不等於「本回合獲准執行」。
3. **適合 27B 本機模型**：只提供當下必要的 schema、指令和上下文，並用 benchmark
   證明新抽象真的提高成功率，而不是只增加工具數量。

## 2. 比較基準與採用原則

本待辦參考 2026-08-27 的兩份本機快照：

```text
/Users/lars/Downloads/claurst-main
/Users/lars/Downloads/claw-code-main
```

盤點以實際原始碼與測試為準，不以 README、PARITY 或功能名稱單獨判定完成。

| 參考專案 | 可借鏡的行為 | 採用時的限制 |
|---|---|---|
| Claurst | 廣泛的 tools／commands、hooks、LSP、tasks、session branching、file history、plugins、進階 MCP、remote／IDE | 快照同時存在 stub／placeholder；GPL-3.0，僅能參考需求與外部行為，禁止直接複製程式碼 |
| Claw Code | Rust runtime 的 hooks、LSP、NotebookEdit、Agent／Task 類工具、session／worktree 指令與基本 HTTP/SSE | Python 目錄多為 port manifest，不能算成已實作；遠端 MCP transport 仍有限；授權與來源檔需在引用前另行核對 |

採用規則：

- 用 ccb 現有 Python 架構重新設計與實作，不做 Rust 全面重寫。
- 不為了表面 parity 增加大量同義斜線指令；一個穩定 primitive 可服務多個介面。
- 不複製 Claurst 的 GPL 程式碼、測試、提示詞或大段文件。
- 外部專案文件與程式矛盾時，以可執行程式、測試和實測結果為準。
- 外部 snapshot 沒有可驗證 revision 時，實作 change 要另外記錄來源版本與查核日期。

## 3. 現況差距

| 能力 | ccb 現況 | 目標 |
|---|---|---|
| 背景工作 | 圖片有 FIFO/job id；Qwen 回合、explore、worker、MCP、測試各自管理 | 單一 job/event 模型與工作中心 |
| Skills | TUI 可列出 Claude/Codex skills；Qwen 不會原生載入、遵循或按需搜尋 SKILL.md | Qwen-native Skills＋ToolSearch |
| 動態工具 | 靜態工具包加本機 MCP 當回合工具 | 統一 capability registry、lazy schema、精確執行 allowlist |
| 多 agent | 唯讀 explore；最多 2 個乾淨 Git、範圍不重疊的可寫 worker | 通用 async agent task、明確權限／輸出／合併契約 |
| 程式理解 | 檔案搜尋、文字搜尋、測試與 Git | workspace-scoped LSP diagnostics／definition／references |
| Hooks | 只有 Claude Stop hook 用於同步交接 | Qwen agent lifecycle hooks，且不能藉 hook 擴權 |
| Session | 多對話與一般 checkpoint | 從訊息分支、檔案歷史、安全還原、rich diff／plan approval |
| MCP | user-configured 本機 stdio tools | Streamable HTTP、OAuth、resources、prompts、elicitation |
| 開發工具 | PDF/Office 已有；沒有 NotebookEdit、schema-validated output、受控 REPL | 結構化 notebook 與機器可驗證輸出 |
| Plugins | 沒有 Qwen plugin runtime | 先支援本機 manifest，marketplace 延後 |
| 長期記憶 | 專案指示檔＋對話紀錄；不自動提煉永久事實 | 有來源、可審核、可拒絕、可過期的 memory candidates |
| 遠端／IDE | Web/TUI 是產品介面，沒有穩定對外 protocol | versioned event API、resume cursor、IDE bridge |
| Browser／GUI | 受控 HTTP 讀頁，不能執行 JavaScript 或操作 macOS GUI | 預設關閉、明確授權的瀏覽器自動化；GUI 另案評估 |

不是每個差距都應立即填滿。以下依賴圖是建議順序：

```text
M0 發布基線
 ├─ M1 統一 Job/Event 中心
 │   ├─ M3 通用多 agent
 │   ├─ M6 Session／diff／approval
 │   └─ M11 Remote／IDE protocol
 └─ M2 Capability registry＋Skills＋ToolSearch
     ├─ M4 LSP
     ├─ M5 Lifecycle hooks
     ├─ M7 進階 MCP
     ├─ M8 Notebook／Structured Output／REPL
     └─ M9 Local plugins
M6 + M9 ──► M10 Reviewed memory
M1 + M5 + M11 ──► M12 排程／主動模式
M1 + M2 + 安全評審 ──► M13 Browser automation
```

## 4. 共通工程契約

所有里程碑都必須遵守：

- **發現不等於授權**：registry、Skill 或 MCP 可列出能力，但執行前仍要通過
  本回合 tool allowlist、workspace、網路、使用者確認和副作用政策。
- **模型文字不是設定**：模型不可用 tool result、網頁內容或 Skill 文字修改 argv、
  權限、環境變數、server URL 或 executable path。
- **一種工作狀態模型**：`queued`、`running`、`waiting_user`、`succeeded`、
  `failed`、`cancelled`；terminal 狀態不可回轉。
- **效果先於宣稱**：檔案、Git、測試、圖片或外部 connector 任務仍受完成契約約束。
- **有界輸入與輸出**：schema、event、stdout/stderr、LSP/MCP result、memory、
  plugin manifest 都要有 bytes／items／depth／timeout 上限。
- **不靜默下載或連網**：缺 executable、server、權重或 plugin 時回可操作錯誤。
- **保留現有退路**：新 UI 或動態能力失敗時，不破壞目前的靜態 tools、`/inpaint`、
  TUI、Web 和無網路工作流。
- **可觀測但不洩密**：event 可記 phase、elapsed、tool name 與錯誤類型；不得寫入
  token、cookie、完整 prompt、任意檔案內容或未清洗 connector result。

## 5. 詳細實作待辦

### M0 — 建立可比較的發布基線

- [x] **M0.1** 將已完成的 `add-exact-tokens-office-mcp` delta spec 同步至 main specs，
  strict validate 後 archive。證據：[2026-08-27 archive](../openspec/changes/archive/2026-08-27-add-exact-tokens-office-mcp/)。
- [x] **M0.2** 將已完成的 `add-image-masking-and-previews` delta spec 同步至 main specs，
  strict validate 後 archive。證據：[2026-08-27 archive](../openspec/changes/archive/2026-08-27-add-image-masking-and-previews/)。
- [ ] **M0.3** 跑完整自動化測試，記錄實際 test count、skips、耗時與 commit；不要沿用
  舊文件中的數字。2026-08-27 已在沙箱外跑過目前 worktree：930 tests、
  `OK (skipped=4)`、137.467 秒；尚待 commit 後記錄 revision 才勾選。
- [ ] **M0.4** 建立固定 agent benchmark：檔案查找、小型修正、跨檔重構、測試失敗回修、
  文件研究、MCP、長任務取消各至少一例。
- [ ] **M0.5** 每例記錄完成率、錯誤成功宣稱、工具輪數、input/output tokens、耗時、
  取消延遲與殘留 process。
- [ ] **M0.6** 每一個後續 M1–M13 各自建立 OpenSpec change，不共用一個超大 change。

完成條件：基線可重跑，現況文件與 OpenSpec main specs 一致，後續改善能做 before/after 比較。

### M1 — 統一背景 Job／Event 中心（P0）

- [ ] **M1.1** 定義 `JobRecord`、`JobEvent`、monotonic sequence、owner conversation、
  parent/child、capability、phase、progress、heartbeat、result summary 與 terminal reason。
- [ ] **M1.2** 把 Qwen 回合、explore、writable worker、MCP call、test、image、未來
  segmentation 接到同一個 manager；高記憶體資源鎖仍可獨立實作。
- [ ] **M1.3** 將「停止請求已收到」與「process group 已終止」分開；取消要向下傳遞到
  child jobs，並留下有界的停止摘要。
- [ ] **M1.4** 建立 append-only、有版本的 event store；重連按 cursor 補事件，重複事件
  不得讓 UI 重複保存訊息或回轉 terminal state。
- [ ] **M1.5** checkpoint 只保存可安全恢復的計畫與已驗證效果；重啟後不重播 shell、
  connector write 或其他非冪等副作用。無法恢復的行程標記 `interrupted` 並提供重試。
- [ ] **M1.6** Web／TUI 增加統一工作卡與 `/jobs`、`/job <id>`、`/cancel <id>`；
  預設顯示一行精簡摘要，詳細事件可展開。
- [ ] **M1.7** 長工作即使沒有 step callback，也至少每 15 秒顯示 phase、elapsed 與
  最後 heartbeat；不得用「0/8」冒充其實還在載模型或編碼圖片。
- [ ] **M1.8** 模型回覆期間輸入框保持可編輯並預覽已輸入文字；送出的排隊訊息和
  `ask_user` 回覆要保留在 transcript，不能提交後消失。
- [ ] **M1.9** 加入 crash、重啟、event 重放、兩個 conversation、取消競態、child
  process、磁碟滿與 corrupted state 測試。

完成條件：任何超過 15 秒的工作都有可辨認 heartbeat；取消回饋立即出現，process group
在有界時間內消失；重啟後不重複副作用；TUI/Web 對同一 job 顯示一致終態。

### M2 — Capability registry、Qwen Skills 與 ToolSearch（P0）

- [ ] **M2.1** 建立單一 typed capability registry，容納 native、document、web、image、
  MCP、LSP、Skill 與 plugin 提供的能力；名稱、來源與版本可追蹤。
- [ ] **M2.2** 分離三個集合：`discovered`、`shown_to_model`、`allowed_to_execute`；
  execute 永遠只接受最後一個集合。
- [ ] **M2.3** 支援使用者與專案 Qwen Skill roots，例如 `~/.qwen/skills`、
  `.qwen/skills`，以 `SKILL.md` 為入口；路徑、symlink、大小與 frontmatter 要驗證。
- [ ] **M2.4** Qwen 選中 Skill 後必須完整讀完指令，再依顯式引用按需讀 references；
  Skill 不可自行突破 workspace、網路或確認政策。
- [ ] **M2.5** 新增 ToolSearch meta-tool，只回傳有界的名稱、描述、來源與 schema 摘要；
  真正 schema 在選中後才注入，避免把完整工具表塞給 27B。
- [ ] **M2.6** registry 支援 deterministic collision policy、reload、cache invalidation、
  unavailable reason 與來源撤銷；工具同名不得靜默覆蓋。
- [ ] **M2.7** TUI/Web 顯示 Qwen 可用 Skills、來源與所需權限；不要把 Claude/Codex
  skill 選單誤標為 Qwen 已能執行。
- [ ] **M2.8** 用固定 benchmark 比較現有 regex pack 與 ToolSearch：選對工具率、
  完成率、schema tokens、模型輪數與 latency。沒有改善時不可取代現有預設。

完成條件：新增 Skill／動態工具不需改 agent loop；未注入或未授權的工具即使模型猜到
名稱也無法執行；典型 coding 回合的 schema tokens 不高於現有基線。

### M3 — 通用非同步多 agent（P1）

- [ ] **M3.1** 在 M1 job primitive 上提供 spawn、status、output、message、stop；不另外
  建一套只供 worker 使用的 task store。
- [ ] **M3.2** 定義 `explore`、`review`、`implement` 等角色的輸入契約、工具 allowlist、
  可寫範圍、token/time budget 與結果 schema。
- [ ] **M3.3** 子 agent 使用獨立 context，不自動繼承整段主對話；parent 明確提供任務、
  必要檔案與完成條件，結果只回有界摘要／patch／artifact reference。
- [ ] **M3.4** 可寫 agent 延續 detached worktree＋base hash＋scope 驗證；允許更多一般
  任務前，先解決 patch 衝突、dependency ordering、rollback 與 parent 最終測試。
- [ ] **M3.5** 預設 concurrency 維持保守值並依 MLX server 已驗證能力調整；不得把
  `cap=2` 解讀成所有任務都應同時跑兩個模型 stream。
- [ ] **M3.6** parent 必須驗證每個 child 的輸出，不能因 child 回覆「完成」就標記成功。
- [ ] **M3.7** 跨重啟只恢復 task metadata、artifact 與未完成計畫；舊模型 stream 標記
  interrupted，不假裝仍在背景執行。
- [ ] **M3.8** 加入 agent 失聯、重複完成、互相等待、重疊寫入、parent stop、patch
  衝突、惡意 child output 與 token budget 測試。

完成條件：至少能並行兩個唯讀任務與兩個真正獨立的修改任務，parent 合併後通過測試；
任何 child 失敗、取消或衝突都不會留下半套修改或錯誤成功宣稱。

### M4 — Workspace LSP（P1）

- [ ] **M4.1** 定義 per-language server config，command 必須是 argv array；不經 shell、
  不接受模型臨時指定 executable。
- [ ] **M4.2** 實作 JSON-RPC process lifecycle：initialize、initialized、shutdown、exit、
  request id、timeout、cancel、stderr cap、restart/backoff。
- [ ] **M4.3** 支援 didOpen/didChange/didSave、diagnostics、definition、references、hover、
  document/workspace symbols；第一版不做任意 server command execution。
- [ ] **M4.4** URI 轉 path 後仍通過 workspace／額外唯讀 roots；拒絕 server 回傳的
  外部 write、command、dynamic registration 擴權。
- [ ] **M4.5** 只在 coding intent 或 ToolSearch 選中後注入 LSP tools；結果按檔案與筆數
  截斷，診斷保留 severity、range、code 與短訊息。
- [ ] **M4.6** 建立 mock LSP server 測試，再以已安裝的 pyright／rust-analyzer 做可選
  smoke；測試不能偷偷下載 server。

完成條件：Qwen 可用 definition/references 精確跨檔定位，server 卡死或回惡意 URI 時
仍能取消且不越界；coding benchmark 的搜尋輪數有可量化下降。

### M5 — Agent lifecycle hooks（P1）

- [ ] **M5.1** 先支援 `UserPromptSubmit`、`PreToolUse`、`PostToolUse`、`TaskComplete`／
  `Stop`；現有 Claude Stop 同步 hook 保持獨立，避免混淆。
- [ ] **M5.2** 定義 versioned JSON stdin/stdout、matcher、固定 argv、cwd/env allowlist、
  timeout、stdout/stderr cap 與 exit-code semantics。
- [ ] **M5.3** `PreToolUse` 可 allow、deny 或要求確認，但不能授予本回合原本沒有的工具、
  網路、路徑或 full-access。
- [ ] **M5.4** 明確定義每個 hook 的 fail-open／fail-closed；安全 policy hook 預設
  fail-closed，純通知 hook 可 fail-open 並顯示警告。
- [ ] **M5.5** 防止 hook 遞迴觸發工具、再次執行自己或製造無限 Stop loop。
- [ ] **M5.6** audit event 只記 hook id、事件、決定、耗時與錯誤；敏感 stdin/result
  依政策清洗，不寫入一般 transcript。
- [ ] **M5.7** 加入 timeout、malformed JSON、巨量輸出、process tree、deny、approval、
  permission escalation、recursion 與 stop race 測試。

完成條件：hook 能可靠阻擋特定工具呼叫並留下可理解原因，但無法擴張任何權限；hook
故障不會讓主 TUI 卡死或吞掉使用者輸入。

### M6 — Session branching、檔案歷史與 rich approval（P1）

- [ ] **M6.1** 可從任一 user/assistant message 建立命名分支；記錄 parent session、
  fork message id、backend sessions 與 context watermark。
- [ ] **M6.2** agent 寫入前後保存有界 file snapshot／hash／patch metadata；只涵蓋
  ccb 實際改動的檔案，不把整個 repo 複製成隱藏備份。
- [ ] **M6.3** 提供 file history 檢視與安全 restore；restore 先顯示 diff，遇到目前檔案
  hash 不同時拒絕或要求解衝突，不直接覆蓋使用者後續修改。
- [ ] **M6.4** Web/TUI 提供 unified diff、per-file／per-hunk review、accept/reject 和
  keyboard navigation；二進位檔只顯示 metadata，不當文字 diff。
- [ ] **M6.5** 增加 plan-only／approval gate：核准前只有 read tools，核准後只開放
  計畫需要的 write capabilities；計畫變更範圍時重新確認。
- [ ] **M6.6** 定義 branch rename/delete、retention、backend resume 失效、merge 與
  conversation delete 行為。
- [ ] **M6.7** 測試 dirty worktree、使用者同時編輯、delete/rename、symlink、binary、
  branch diverge、restore conflict 與 partial approval。

完成條件：使用者可從舊訊息安全試另一條路，逐段審核修改並復原 agent 自己造成的
變更；任何 restore 都不會靜默蓋掉 hash 已改變的檔案。

### M7 — MCP 第二階段（P1）

- [ ] **M7.1** 在既有 stdio client 旁增加 Streamable HTTP；legacy SSE 只有確定需要
  相容的 server 才實作，transport capability 要明示。
- [ ] **M7.2** connection manager 支援 initialize、reconnect/backoff、session id、
  server schema change、取消與乾淨 shutdown，並接到 M1 job center。
- [ ] **M7.3** 實作 resources list/read、prompts list/get；內容仍套用 MIME、bytes、
  items、depth 與 untrusted-content 邊界。
- [ ] **M7.4** elicitation 只接受結構化表單並由 TUI/Web 明確顯示 server、欄位與用途；
  MCP server 不可偽裝成 ccb 系統權限對話框。
- [ ] **M7.5** OAuth 使用 authorization code＋PKCE＋state、loopback callback、最小 scope；
  token 放 OS keychain 或等價 secret store，不進 config、log、prompt 或 Git。
- [ ] **M7.6** remote endpoint 套用 HTTPS、DNS rebinding／redirect／private IP 檢查、
  origin allowlist、credential redaction 與 explicit enable。
- [ ] **M7.7** server sampling 第一版保持關閉；若未來加入，要有獨立模型預算、資料
  邊界與使用者確認，不能讓遠端 server 任意消耗本機模型。
- [ ] **M7.8** connector marketplace 不在本階段；先以明確 user config 驗證 protocol、
  permission 和 lifecycle。

完成條件：至少一個測試 remote MCP server 可完成 OAuth、tool/resource/prompt call、
重連與取消；惡意 redirect、過量 result、scope escalation 與假 elicitation 都被拒絕。

### M8 — NotebookEdit、Structured Output 與受控 REPL（P2）

- [ ] **M8.1** `NotebookEdit` 解析 `.ipynb` JSON，以 cell id／index 操作 source、cell type、
  metadata 與 outputs；atomic no-overwrite／hash precondition 和現有文件工具一致。
- [ ] **M8.2** 不執行 notebook 即可編輯；執行 cell 是另一個需要 shell/REPL 權限的
  capability，不能因能改 JSON 就自動執行內容。
- [ ] **M8.3** `StructuredOutput` 接受有界 JSON Schema subset，模型輸出先 parse/validate；
  repair 次數有限，失敗就回 schema error，不把近似文字冒充合法 JSON。
- [ ] **M8.4** 若加入 REPL，使用明確 interpreter argv、workspace、timeout、輸出上限、
  process group 與網路政策；UI 必須標示跨 cell state 是否仍存在。
- [ ] **M8.5** 測試 notebook preservation、cell id、巨大 output、malformed JSON、schema
  recursion、REPL timeout、stop、state reset 與路徑越界。

完成條件：NotebookEdit 不破壞未修改 cell 與 metadata；StructuredOutput 對固定 schema
百分之百可機器驗證；REPL 關閉時不影響一般 Python 測試工具。

### M9 — 本機 Plugin runtime（P2）

- [ ] **M9.1** 先定義最小 manifest：id、version、ccb compatibility、entrypoints、
  skills、tools、commands、hooks、MCP servers、requested permissions 與檔案 hash。
- [ ] **M9.2** 第一版只載入使用者明確安裝的本機 plugin；支援 list、inspect、enable、
  disable、reload、uninstall，不提供網路 marketplace。
- [ ] **M9.3** contributions 全部進 M2 registry，套用 namespace、collision、schema、
  result cap、permission 與 lifecycle；plugin 不可直接修改全域 registry。
- [ ] **M9.4** 安裝前顯示來源、hash、簽章狀態、requested permissions 與 executable；
  更新造成權限增加時重新確認。
- [ ] **M9.5** 支援 quarantine／disable-on-crash、版本不相容、dependency 缺失與 deterministic
  load order；plugin 錯誤不得阻止 ccb 用核心工具啟動。
- [ ] **M9.6** 做惡意 manifest、path traversal、同名 contribution、schema bomb、更新
  擴權、失效 entrypoint 與 uninstall cleanup 測試。

完成條件：一個本機 fixture plugin 能同時提供 Skill 與 tool，停用後立即從 discovered
集合消失；未確認的 executable 或新增權限永遠不執行。

### M10 — Reviewed durable memory（P2）

- [ ] **M10.1** 記憶先生成 candidate，不直接寫入 `AGENTS.md`、`CLAUDE.md`、`QWEN.md`
  或 system prompt；candidate 含來源 message ids、摘要、category、confidence 與日期。
- [ ] **M10.2** 使用者可逐項 accept、edit、reject、expire；接受前顯示未來會在哪些
  workspace／backend 生效。
- [ ] **M10.3** 支援 preference、project fact、decision、constraint；禁止保存 secret、
  credential、完整工具輸出或未經同意的敏感資料。
- [ ] **M10.4** 新 candidate 和既有記憶矛盾時並列差異，不自動覆蓋；有 source deleted、
  expiry、retention、export 與 forget 行為。
- [ ] **M10.5** retrieval 有 token budget、relevance threshold 與 provenance，畫面可指出
  本回答使用了哪一則已核准記憶。
- [ ] **M10.6** AutoDream／背景提煉只有在手動 review 流程穩定後才評估，預設關閉。

完成條件：沒有任何模型回合能靜默建立永久記憶；使用者可找出、修改與刪除每一條，
且刪除後不再出現在新的 prompt。

### M11 — Stable remote／IDE protocol（P2）

- [ ] **M11.1** 從內部 callback 抽出 versioned protocol：session、message、job、event、
  artifact、approval、cursor、idempotency key 與 error schema。
- [ ] **M11.2** loopback API 使用短效 capability token、Origin 檢查與最小 scope；非
  loopback 綁定另需顯式設定、TLS 與強 authentication，不隨 Web UI 自動開啟。
- [ ] **M11.3** 支援 SSE 或 WebSocket resume cursor、backpressure、bounded replay、
  duplicate submit protection 與 reconnect 後 terminal reconciliation。
- [ ] **M11.4** 先做 CLI protocol conformance client，再做 VS Code bridge；IDE 只能呼叫
  protocol，不直接 import ccb private Python modules。
- [ ] **M11.5** 定義 API version migration、feature negotiation、rate limit、audit、
  artifact download 和 conversation ownership。
- [ ] **M11.6** 測試 stale token、wrong origin、event gap、重送 write、slow consumer、
  disconnect during approval、跨 session artifact 與版本不相容。

完成條件：參考 client 可中斷再連線並得到同一 job 終態，不重複送出工具副作用；
IDE adapter 升級不依賴 ccb 內部檔案布局。

### M12 — 排程與主動模式（延後）

- [ ] **M12.1** 只有 M1、M5、M10、M11 安全與生命週期穩定後才建立 OpenSpec proposal。
- [ ] **M12.2** schedule 保存建立者、workspace、固定 prompt、permission snapshot、
  budget、deadline、concurrency 與通知目的地。
- [ ] **M12.3** 預設只允許 read-only／離線工作；write、network、connector side effect
  必須逐項 opt-in，不能繼承後來變大的全域權限。
- [ ] **M12.4** 提供 list、pause、run-now、history、missed-run policy、timezone/DST、
  failure backoff 與 result inbox。
- [ ] **M12.5** 休眠、重啟或錯過時間時不重複執行 non-idempotent job；每次執行仍遵守
  completion contract、job center、hooks 與 audit。

完成條件：預設安裝沒有任何背景排程；使用者建立的 read-only fixture 可在重啟後只跑
一次，錯誤或權限變更不會靜默擴張副作用。

### M13 — Browser automation／Computer Use（另案、高風險）

- [ ] **M13.1** 先建立 browser-only proposal：受控 profile、navigate、snapshot、click、
  type、upload/download、console/network 診斷、timeout 與 cancel；不先做全 Mac GUI。
- [ ] **M13.2** cookie/profile import、登入與上傳必須逐次明確同意，並顯示目的 origin；
  不提供 CAPTCHA、Cloudflare 或網站安全機制繞過。
- [ ] **M13.3** browser process 接到 M1 job center，下載仍走 workspace、MIME、size、hash、
  no-overwrite 與網路政策。
- [ ] **M13.4** DOM／accessibility snapshot 優先，截圖只在視覺判斷必要時提供；兩者都要
  有 context 與 image token budget。
- [ ] **M13.5** macOS Computer Use 另做威脅模型：螢幕隱私、鍵盤輸入、剪貼簿、系統
  對話框、視窗 allowlist、緊急停止與可見操作紀錄。未通過前不實作。

完成條件：browser fixture 可在允許網站完成操作、留下可重現步驟並隨時取消；錯誤
origin、未授權 cookie／upload、私人位址與下載越界都被拒絕。

## 6. 建議 OpenSpec 切分

不要建立一個涵蓋所有項目的巨型 change。建議順序：

| 順序 | 建議 change | 包含 |
|---:|---|---|
| 1 | `add-unified-agent-jobs` | M1 job/event/store、TUI/Web 工作中心、取消與重啟語意 |
| 2 | `add-qwen-skills-tool-search` | M2 registry、Qwen Skills、lazy schema、benchmark |
| 3 | `add-general-agent-tasks` | M3 async agents、權限／輸出／合併契約 |
| 4 | `add-qwen-lsp` | M4 LSP lifecycle 與 tools |
| 5 | `add-agent-lifecycle-hooks` | M5 hooks 與 audit |
| 6 | `add-session-branching-approval` | M6 branch、file history、diff、plan gate |
| 7 | `add-remote-mcp-capabilities` | M7 remote transport、OAuth、resources/prompts/elicitation |
| 8 | `add-structured-developer-tools` | M8 NotebookEdit、StructuredOutput；REPL 可再拆 |
| 9 | `add-local-plugin-runtime` | M9 local manifest 與 contributions |
| 10 | `add-reviewed-agent-memory` | M10 candidates、review、retrieval、forget |
| 11 | `add-agent-remote-protocol` | M11 protocol 與 reference client |

M12、M13 保留為 proposal 候選，不排入前 11 個 change。

## 7. 優先順序

| 優先 | 項目 | 使用者價值 | 依賴／風險 |
|---|---|---|---|
| P0 | M1 Job center | 立刻解決「到底有沒有在動」、取消、輸入保留、長任務狀態 | 會碰所有工作入口，需先穩定 event contract |
| P0 | M2 Skills＋ToolSearch | Qwen 能按需擴充，同時減少 schema token 與選錯工具 | 需嚴格拆開 discovery 和 authority |
| P1 | M3 通用多 agent | 大型查找、審查與獨立修改可並行 | 合併、模型併發和失敗傳播複雜 |
| P1 | M4 LSP | 提高跨檔程式理解與精準定位 | 外部 server lifecycle、URI trust |
| P1 | M5 Hooks | 可接政策、格式化、通知與專案工作流 | hook 是新的任意程式執行面 |
| P1 | M6 Session／approval | 安全試分支、看 diff、可復原 | dirty worktree 與衝突不能簡化處理 |
| P1 | M7 進階 MCP | 連接更多應用與資料來源 | OAuth、SSRF、遠端 trust boundary |
| P2 | M8–M11 | notebook、plugins、memory、IDE 生態 | 應在 P0/P1 primitive 穩定後建立 |
| 延後 | M12–M13 | 自動排程與瀏覽器操作 | 外部副作用與隱私風險最高 |

若只選下一批，建議做 **M0 → M1 → M2**；M1 和 M2 都驗收後再決定先做 M3 或 M4。

## 8. 回歸與評測矩陣

| 面向 | 必測指標 |
|---|---|
| 任務正確性 | 真正完成率、驗證通過率、錯誤成功宣稱率 |
| 模型效率 | input/output tokens、tool schema tokens、模型輪數、ToolSearch 命中率 |
| 互動體驗 | first status latency、heartbeat freshness、等待使用者狀態、輸入保留 |
| 取消與復原 | cancel acknowledgement、process termination、restart reconciliation、重複副作用數 |
| 多 agent | peak concurrency、parent 驗證率、patch conflict、失聯／取消傳播 |
| 安全 | 越界路徑、argv injection、SSRF、OAuth state、schema/result bomb、plugin 擴權 |
| 資源 | cold/warm latency、peak RSS、Metal memory、殘留 process/file descriptor |
| 相容性 | TUI/Web、無 GUI、離線、MCP 關閉、Skills/plugins 缺失、舊 config |

最低 release gate：

- 固定 benchmark 的成功率不得低於 M0 baseline。
- 錯誤成功宣稱為 0。
- stop 後沒有殘留 child process；重啟後沒有重複非冪等效果。
- 新功能關閉時，既有全量測試與核心互動行為不退化。
- 新動態 schema 不可讓一般 coding 回合的 context 無上限成長。
- 所有外部連線、executable 與永久記憶都有可追蹤來源和明確授權。

## 9. 明確不做／不直接移植

- 不加入 buddy、Tamagotchi、貼圖、遊戲化裝飾或無關的產品人格功能。
- 不加入遙測、analytics 或把對話／工具內容送到外部服務。
- 不把 `danger-full-access` 變成預設，也不讓 Skill、hook、plugin 或 MCP 自動擴權。
- 不為了湊數複製數十個 wrapper commands；已有 primitive 能組合的行為維持一個入口。
- 不把外部 repo 的 stub、manifest、型別宣告或 README checkbox 當成已驗證實作。
- 不做 Claurst 程式碼的直接移植；GPL 邊界不因重新命名檔案或函式而消失。
- 不讓 durable memory 自動改寫專案指示檔。
- 不在 job checkpoint 保存 reasoning、secret、完整網頁、完整工具輸出或任意 shell replay。

## 10. 維護規則

- 勾選項目前，在項目旁附上 OpenSpec change、commit、測試與必要的實機證據。
- 若實作設計偏離本文件，先更新決策、依賴與風險，再開始大範圍改碼。
- 本文件只描述未來 backlog；已完成能力移到
  [Qwen3.8 與 ccb 功能總覽](QWEN38_CCB_FEATURES.md)，不要在兩處都維護現況細節。
- 遮罩／自動分割的進度只更新
  [對應待辦](MASK_EDITOR_AUTO_SEGMENTATION_TODO.md)；共用 job primitive 時以 M1 contract
  為上游，不複製另一套 queue/event/cancel 實作。
- 每季或外部參考 repo 更新時重新查核一次；只記可由程式碼、測試或實測支持的差距。
