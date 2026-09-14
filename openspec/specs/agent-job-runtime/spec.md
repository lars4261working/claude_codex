# agent-job-runtime Specification

## Purpose
TBD - created by archiving change add-unified-job-runtime. Update Purpose after archive.
## Requirements
### Requirement: J1 Owned admission before effects
系統 SHALL 在任何 producer 副作用前配置 JobOwner、job id、parent 關係與取消 token，且 MUST 原子化 admission 與取消；所有 list/get/cancel 操作均須由 host 解出的 owner 授權。

#### Scenario: Cancel wins admission
- **WHEN** 取消在 spawn admission 前已成立
- **THEN** runner 不得啟動，工作以未取得資源的 cancelled 結算。

#### Scenario: Cross-conversation request
- **WHEN** 另一個 conversation 猜到 job id 或偽造 request body owner
- **THEN** 查詢／取消被拒絕，不回傳其他 owner 的資料或改變其工作。

#### Scenario: Unrelated owner continues
- **WHEN** 目前 turn 取消且另一個 owner 有工作
- **THEN** 只取消目前 turn 的 descendants，另一個 owner 持續執行。

### Requirement: J2 Cleanup-confirmed orderly settlement
系統 SHALL 將 lifecycle 與 ResourceState 分開；succeeded、failed、cancelled 等正常結算 MUST 等該 job 持有的資源與子工作確認釋放，不能以等待逾時當作釋放。

#### Scenario: Non-cooperative cleanup
- **WHEN** runner 或清理 callback 超過 deadline 仍未退出
- **THEN** 顯示 cleanup_failed／待清理、保留資源占用與可重試清理狀態，不顯示已停止。

#### Scenario: Resource-free queued cancellation
- **WHEN** 取消尚未取得資源的 queued job
- **THEN** 可立即結算 cancelled，runner 永遠不被呼叫。

#### Scenario: Late settlement
- **WHEN** terminal job 收到重複 done、progress 或 late result
- **THEN** 既有結算與 artifact/evidence 不被重寫或重複發布。

### Requirement: J3 Supervised subprocess effects
shell 與 test adapters SHALL 使用受管理 process scope、有界 stdout/stderr 排空、stop/deadline 與 cleanup receipt；MUST 區分命令錯誤與資源清理錯誤。

#### Scenario: Root exits before descendant
- **WHEN** root 已退出，但同一受管 scope 的後代忽略 TERM 且保持 pipe
- **THEN** supervisor 仍對已取得 scope 升級清理，下一件相依工作等待確認釋放。

#### Scenario: Excessive output
- **WHEN** 子程序輸出超過 cap
- **THEN** 持續排空但只保留有界 head/tail 與省略量，記憶體不隨完整輸出成長。

#### Scenario: Unknown descendant coverage
- **WHEN** backend 不能證明所宣告後代已退出
- **THEN** report 指出 scope/gap，未確認清理不得被當成成功。

### Requirement: J4 Producer-specific leases and limits
統一 runtime SHALL 保留 producer 的資源限制與短工作／長服務租約；MUST 維持圖片 FIFO=1、worker ceiling=2、外部 MLX 保守 cap=1 及 single-use worker publication。

#### Scenario: Shared MCP service
- **WHEN** 一個 MCP call 成功且同 turn 後續還要呼叫
- **THEN** call 釋放自身 request lease 即可結算，server 由 turn-owned session 管理，不建立相互等待。

#### Scenario: Shared model service
- **WHEN** 一個 Qwen turn 停止，而別的 owner 仍租用模型
- **THEN** 只關該 turn 的 client/requests，不卸載共享模型。

#### Scenario: Worker publication after cancel
- **WHEN** 停止後才到達 worker bundle
- **THEN** 保留現有停止、base、scope 與 single-use 檢查，禁止發布。

#### Scenario: Image compatibility
- **WHEN** generate/edit/fill 和 preview 透過新 adapter 執行
- **THEN** 既有 img id、FIFO、preview revision、artifact copy 與 delivery failure 行為保持。

### Requirement: J5 Durable diagnostic recovery
系統 SHALL 使用獨立 versioned job lifecycle sidecar，與 trajectory 的效果記錄以 ids 關聯；MUST 不保存可直接重播的命令、秘密或原始工具正文，不自動重播重啟前工作。

#### Scenario: Runtime loss
- **WHEN** 重新啟動發現未結算的舊 runtime job
- **THEN** 顯示 interrupted/resource unknown，要求重新觀察或明確重新提交，不執行舊副作用。

#### Scenario: Journal failure before effect
- **WHEN** enforce admission record 無法寫入
- **THEN** 拒絕啟動 producer。

#### Scenario: Journal failure after effect
- **WHEN** 效果發生後無法持久化結算
- **THEN** 仍執行清理，顯示 persistence error／未知，禁止偽稱已可靠保存或自動重跑。

#### Scenario: Pid reuse
- **WHEN** 舊紀錄含 PID 而新 runtime 無可靠 ownership proof
- **THEN** 不得僅憑 PID kill 行程或刪除 worktree。

### Requirement: J6 Versioned controls and cursor replay
TUI/Web SHALL 提供 owner-scoped 工作清單、詳情與取消；事件 MUST 具 runtime/owner/sequence cursor、snapshot watermark、bounded replay 與冪等合併，保留既有 image routes 和 Host/Origin 限制。

#### Scenario: Cursor expiry
- **WHEN** client 的 cursor 已超出可保留事件範圍
- **THEN** 回 reset-required snapshot，不默默略過事件。

#### Scenario: Replay overlap
- **WHEN** snapshot 和重連 delta 含同一 revision
- **THEN** UI 只保存一次訊息／結果，terminal 不回轉。

#### Scenario: Cancellation acknowledgement
- **WHEN** UI 發出有效取消且清理尚未完成
- **THEN** 先回停止已接受，後續顯示 stopping，輸入框內文字保留。

### Requirement: J7 Honest heartbeat
活躍工作 SHALL 至少每 15 秒提供可見 phase、elapsed 及 heartbeat，MUST 區分控制面存活與 producer 真正進度。

#### Scenario: No producer steps
- **WHEN** 模型仍在載入且沒有 step callback
- **THEN** 顯示載入／elapsed，step 為未知，不捏造百分比或完成步數。

### Requirement: J8 Completion evidence remains authoritative
系統 MUST 將 job resource settlement、命令結果、artifact delivery 與 turn semantic outcome 分开，既有 verifier 才能滿足完成契約。

#### Scenario: Exit zero without task effect
- **WHEN** 命令 exit=0 但要求的修改／交付缺失
- **THEN** job 可清理完成，但 turn 仍為 partial/failed，不能因此 complete。

#### Scenario: Image copy fails
- **WHEN** 推論成功且已清理，但圖片無法進對話 image store
- **THEN** delivery 顯示失敗，沿用 missing image_delivery evidence。

### Requirement: J9 Reversible authority migration
runtime SHALL 提供 legacy/observe/enforce 且在啟動時固定 authority；observe MUST 不重複執行，回退 MUST 保留尚未清理工作的 owner。

#### Scenario: Observer enabled
- **WHEN** 同一次 shell、image 或 MCP write 被觀察
- **THEN** 只執行一次 effect，observer 只能比較事件。

#### Scenario: Rollback with live work
- **WHEN** 要求切換 manager authority 時仍有 held resources
- **THEN** 先 drain 或拒絕切換，不能丟棄 handle 與容量占用。

