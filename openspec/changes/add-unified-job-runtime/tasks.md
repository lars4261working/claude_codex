## 1. J1 前置與核心契約

- [ ] 1.1 確認 E 基礎 runner/外部 oracle 可用，盤點 image、shell、tests、Qwen、worker、MCP 的持有者、stop 入口與清理責任；完成 O-J1/O-J2 決策紀錄。（J1/J4）
- [ ] 1.2 新增 ccb/jobs 的 JobOwner、JobRecord、狀態／ResourceState、CleanupReport 與 producer adapter 協定；為不合法狀態轉換建立契約驗證。（J1/J2）
- [ ] 1.3 實作 admission/cancel/register/start 的原子順序與 owner 隔離；取消在 spawn 前成立時不得產生副作用。（J1）
- [ ] 1.4 實作 queued/running/stopping/cleanup_failed 及 orderly settlement；cleanup_failed 保留 lane/lease，不因 deadline 自動標 terminal。（J2）
- [ ] 1.5 接 legacy/observe/enforce 啟動 snapshot；observer 只映射既有執行，不建立第二條副作用路徑。（J9）

## 2. 共用 subprocess supervisor

- [ ] 2.1 實作有界 stdout/stderr 擷取與 output metadata，避免 capture_output 記憶體無界成長；與 output spill change 保持邊界。（J3）
- [ ] 2.2 實作固定 handle/PGID、取消輪詢、TERM/KILL、pipe drain、root reap 及 CleanupReport；root 正常先退出也要處理後代。（J3）
- [ ] 2.3 以忽略 TERM、孫程序持 pipe、快速 root exit、輸出洪水與取消 race fixtures 驗證 cleanup，不掃全機 PID。（J2/J3）
- [ ] 2.4 驗證 setsid/reparent 及無法中止 thread 的限制，記錄未保證範圍；控制執行緒能回 ACK，未回收工作保持待清理。（J2/J3/J7）

## 3. J2 shell、tests 與圖片 adapter

- [ ] 3.1 讓一般 run_bash 經 supervisor 與 Job owner，保留 cwd、permission、timeout 和現有回傳相容。（J3/J8）
- [ ] 3.2 遷移 parent run_tests 的 spawn/stop/drain，保留 test exit 和 handler error 的區別與 evidence rules。（J3/J8）
- [ ] 3.3 將 ImageJobManager 接成 Job adapter，保留單 lane FIFO、queued cancel、progress/preview/final delivery 與既有 IDs。（J4）
- [ ] 3.4 驗證圖片 runner 返回前後的 cleanup ordering、shutdown timeout 與舊 /api/image-jobs 相容，加入重複取消與 pipeline error 情境。（J2/J4）
- [ ] 3.5 以 E 真入口比較 J2 與 baseline 的工具結果及效果；通過後保存 J2 checkpoint，不先把 worker/MCP 標完成。

## 4. J3 Qwen、worker 與共享 MCP

- [ ] 4.1 把 Qwen request/探索工作接入回合 owner，保留 ClientRegistry 停止競態處理；取消只釋放本回合 MLX 租約。（J1/J4）
- [ ] 4.2 將 worker admission、受限 worktree 和 stop 接 Job，保留 worker 上限二、external 上限一與 single-use merge token。（J4）
- [ ] 4.3 驗證 worker stop/failed cleanup 後不可交付或 merge，取消不誤傷另一對話，worktree 僅在自身 handles 已釋放後回收。（J2/J4/J8）
- [ ] 4.4 將 MCP session 建成 service owner、tool call 建成短生命子 job/lease；回合 session closure 與 per-call cancellation 不互等。（J4）
- [ ] 4.5 驗證成功 call 重用、單 call timeout/error、session teardown failure、重複 close 與共用服務不被誤關。（J2/J4）

## 5. J4 journal、控制入口與 UI

- [ ] 5.1 新增 jobs-v1 診斷 sidecar 與原子事件序列；只關聯現有 trajectory/evidence IDs，不增加舊 reader 不認得的 EventKind。（J5/J8）
- [ ] 5.2 驗證 admission journal 失敗阻止新副作用；執行後 journal 失敗仍清理、不自動重試命令，回報 diagnostics failure。（J5）
- [ ] 5.3 實作 restart 的 interrupted/unknown 標記及 retention；不重播外部效果、不以裸 PID kill、不任意刪除舊 worktree。（J5）
- [ ] 5.4 實作 owner-scoped /jobs、/job、/cancel、/stop 與新 versioned API；舊圖片操作仍路由到同一 job。（J6）
- [ ] 5.5 實作 runtime/owner/sequence cursor、watermark snapshot 和有界 SSE 重連，過期 cursor 明示 reset-required。（J6）
- [ ] 5.6 接 TUI/Web status，分開 cancel ACK、stopping、cleanup_failed、terminal；heartbeat 不冒充 progress，保留未送出輸入。（J6/J7）
- [ ] 5.7 驗證跨對話 ID、舊 runtime cursor、snapshot/live 邊界與重複事件；所有入口不得越 owner 操作。（J1/J6）

## 6. 遷移與驗收

- [ ] 6.1 執行 J 的全部 failure-injection 和真入口情境，確認 ACK/heartbeat/cleanup metrics、容量不早釋放、無取消後成果發布。（J1–J9）
- [ ] 6.2 演練 enforce 退出：停止接新工作、drain/清理、再切回 legacy；舊程式讀取新 fixture，不需要修改 .ai-shared 或 native session。（J5/J9）
- [ ] 6.3 更新架構、Job API/狀態表、操作和故障清理文件，明示 interrupted 不代表曾清理成功。
- [ ] 6.4 執行相關測試、既有全套與 openspec strict validation，保存證據及 checkpoint；所有必要 gate 通過才把預設遷移另案評估。
