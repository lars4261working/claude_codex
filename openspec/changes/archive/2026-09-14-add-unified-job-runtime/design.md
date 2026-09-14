## Context

依據 [研究 R1](../../../docs/plans/harness-evolution-20260906/research.md)。圖片 manager 已有 FIFO 和清理後取消；ClientRegistry 已有 stop/start 競態防護，run_tests 有有界 pipe。新 runtime 統一它們的公共契約，不能重新引入已修過的 race。

## Goals / Non-Goals

**Goals:** 可追蹤、owner scoped、能安全取消的共用工作；工作結果和資源釋放分開驗證；事件可重連。
**Non-Goals:** 把本機模型改為無上限平行、多程序全機 scheduler、重播任意 shell／MCP write、denoising resume、用 job succeeded 代替 semantic complete。

## Decisions

### J1：runtime 放在 ccb/jobs，保持 adapter 邊界

新增 records.py、manager.py、journal.py、processes.py、adapters/。對外介面為 submit/get/list/cancel/wait/subscribe/shutdown；每次需 host 產生的 JobOwner，不能只憑 id 或 request body 自填 owner。JobHandle 提供 cancellation token 與完成 receipt；呼叫方不能直接寫 job state。

JobOwner = workspace identity + runtime instance + conversation id + turn id；parent_id 可空。registration 在任何 spawn／寫入之前完成，start token 與 cancel 原子化：取消先到則 runner 不得開始。callbacks、spawn、join 與磁碟 I/O 在 lock 外，提交狀態用同一 lock/sequence。

### J2：狀態與資源釋放是兩個欄位

JobState：queued、running、stopping、cleanup_failed、succeeded、failed、cancelled、interrupted。
ResourceState：unacquired、held、releasing、released、unknown。
Orderly terminal succeeded/failed/cancelled 都要求 released（或從未取得資源）；cleanup_failed 仍阻擋同資源新工作，不能釋放容量或顯示已停止。
interrupted 僅是重啟時的歷史診斷，resource=unknown；不是清理成功，不可拿作 evidence。

路徑：
    queued → running → releasing（以 phase 表示）→ succeeded/failed
       └→ cancelled
    running → stopping → cancelled
                       └→ cleanup_failed → cancelled/failed（確認釋放後）
    runtime loss → interrupted + unknown

CleanupReport 含 producer 身分、own handles、子 jobs、lease release、pipe drain、thread quiescence、worktree cleanup、錯誤及時間；短生命 call 只對自己持有的 lease 負責，不能要求共享服務退出。resource-free 的 reader/metadata job 也要明確 unacquired/released。

### J3：保留資源族別及服務租約

| Producer | Job/lease 邊界 | 保留的限制 |
|---|---|---|
| image generate/edit/fill | 一次 inference runner；output delivery 是後續有關聯步驟 | process 內 FIFO=1、preview 不算完成 |
| Qwen turn/explore | request client 與子工作集合；MLX server 為共享服務 | 不因取消一個 turn 卸載其他 owner 用的模型 |
| worker | assignment/worktree/request lease；bundle 由 parent 管 | <=2、disjoint scope、single-use merge、外部 cap=1 |
| shell/tests | process scope + bounded output readers | timeout/cancel group cleanup；退出碼獨立 |
| MCP | turn-owned session job + 短生命 discovery/call jobs | 成功 call 釋放 request lease，server 到 turn disposal 才清理 |
| Claude/Codex | 外層 turn/process activity adapter | 原生 session/resume 與內部 harness 權限不變 |

MCP call 失敗時需先關閉壞 session；session 關閉會讓其 pending calls 結算。不能讓 call 等待 session terminal、session 又等待 call done 形成環。
同理 turn 的模型最終文字可以先串流顯示，但 assistant_done／資源全釋放的公開事實要等所屬工作與清理結算；semantic partial/stopped 由既有 verifier 決定。

### J4：共用 process supervisor，逐批替換

ProcessRequest 由可信 handler 提供固定 argv、cwd、環境、deadline、output cap 與 scope label。先搬用現有 image group cleanup 和 tests drain 的原理，不直接抄 worker 限制到 parent。
capture 同時排空 stdout/stderr，只保留固定 head/tail；必要的檔案 spill 仍由既有 context-budget change 擁有，這裡不另造 retrieval 系統。

spawn 前檢查 stop，spawn 後立即註冊 handle；記住取得的 PGID，不在 root 退出後才尋找。TERM grace 後仍查 scope，再 KILL，reap child、確認 pipe readers 與受管後代，再結算。不是只有 timeout 才清理；root 正常退出而後代仍占資源也要處理。

POSIX process group 不等於不可逃離的程序樹。記錄 cleanup_scope=process-group／namespace 及尚未覆蓋的 daemon/setsid gaps；required 的強保證由 S provider 原生測試建立。已知後代未回收或無法驗明時維持 cleanup_failed，不宣告「全部停止」。

### J5：Job journal 與 trajectory 各有一個真相來源

新 runtime 自動管理獨立 jobs-v1 sidecar，只有 lifecycle、owner、sequence、bounded progress、terminal cause、correlation ids，無完整 prompt、argv、原始結果、思考或秘密。可使用既有 redaction/atomic primitives，但不往舊 trajectory 加未識別 EventKind。
trajectory 擁有 tool call/result/evidence；Job journal 以 conversation/turn/call/span id 引用它。不能兩份 log 各自判定完成。

enforce 下 submission record 寫入失敗就不開始副作用；執行後 journal 失敗仍一定清理資源，公開 error／unknown，不偽稱 durable success。runtime 單寫者、sequence 單調。實作採有界原子 JSON snapshot：背景 writer 依序 fsync 暫存檔、replace，state lock 內只排入記憶體 queue；完成 receipt 依序發布。未完成的暫存檔不被 recovery 載入，已提交檔損毀或未來 major version 拒絕解讀。這符合 sidecar 契約，並直接限制歷史與事件容量，無需裁切 append log。
重啟只對有 evidence 的已完成效果做 checkpoint reconciliation，不重播 job。裸 PID 不作跨重啟 kill 權限，防止 PID reuse；不確定的舊服務先 quarantine/檢查，不任意刪 worktree。

### J6：UI 兼容與事件 cursor

/stop 取消目前 turn 及其 descendants；/cancel <id> 只取消該 owner 擁有的那個工作；latest 指目前 conversation 最新可取消工作。/jobs 顯示當前 owner，/job <id> 顯示詳情。
Web 新 routes 為 /api/jobs 和 /api/jobs/<id>/cancel，保留既有 image routes；SSE 新增 versioned job_event，不改既有 image_job payload。完整版本對外協定／遠端登入是後續案，這裡維持 loopback Host/Origin 檢查。

cursor=(runtime instance, owner scope, sequence)，只回傳該 owner 的 bounded events；過期 cursor 回 reset-required snapshot，不默默遺失事件。snapshot 帶 watermark，snapshot+delta 的交界不重複。
UI 以 job/revision 去重；heartbeat 每 15 秒內出現，與 last_progress_at 分開。heartbeat 表示控制器存活，不暗示 denoising 或工具實際前進。queued/running 與停止中保持輸入框文字。

### J7：rollout 不雙重執行

job_runtime_mode=legacy/observe/enforce，初始 legacy。runtime 在啟動時固定模式，live jobs 存在時拒絕切換 authority。observe 只接既有 callbacks，同一 action 只有一個 executor；不 shadow-run 寫檔、image 或 MCP。enforce 逐 producer 啟用前先完成 adapter gate，沒有覆蓋的 producer 不假標 unified。

## Risks / Trade-offs

- [非合作 thread] → cleanup_failed 可見、容量不釋放；不強殺 Python thread。
- [兩份 journal 漂移] → lifecycle/effect ownership 分離、correlation-only、雙檔失敗 fixture。
- [MCP/MLX 共享資源誤殺] → lease 與服務 owner 分開、兩 conversation 測試。
- [image facade 雙重保存訊息] → terminal delivery idempotency key、保留現有 copy/save rollback gate。
- [持久化失敗後反覆執行] → 不自動 retry 非冪等 job，restart 只重新觀察。
- [一般 PGID 逃逸] → 報告 scope/gaps，S 提供較強 backend；不以程序輪詢假稱 OS confinement。

## Migration Plan

J1 observer/process primitives → J2 image/shell/tests → J3 worker/MCP → J4 UI/replay。每批獨立 commit 與舊路徑回歸。
回退前停止接件並 drain；cleanup 未完時保留新 runtime 做清理，不切到舊 manager 丟掉所有權。先退 UI/adapters，再退 registry authority。jobs-v1 sidecar 保留，baseline 不讀它；conversation、checkpoint、trajectory 的既有版本保持可讀。詳見共用 rollback.md。

## Open Questions

O-J1/J2 已選定 host capability + execution context 傳遞；worker executor 顯式啟用
assignment scope，MCP session 由 turn 持有、call 僅租用請求。MLX 保留既有共享
server manager，Job 只釋放本次 HTTP request 的資源與 process-local service lease。
其他 process/application 的 server request 不在此租約可觀測範圍；不得把 socket
關閉說成遠端 GPU 已回收。完整持有者表及原生限制見 [Job runtime](../../../docs/JOB_RUNTIME.md)，
Job services failure-injection、HTTP/SSE 真入口及 baseline rollback receipts 佐證。
作業系統如何處理逃離 PGID 的後代由 S1 spike 決定；J 先提供誠實的受管範圍報告。
