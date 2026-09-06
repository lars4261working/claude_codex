## Why

圖片已有取消後等待清理的良好契約，但 Qwen 回合、shell、測試、worker 與 MCP 仍各自管理停止和生命週期，UI 很難提供一致的實際進度。一般 run_bash 目前使用阻塞 subprocess.run，尤其需要受控的程序擁有權、輸出上限與取消回饋。

## What Changes

- 新增共用 Job runtime 與 process supervisor，統一 owner、parent/child、progress、取消、資源清理及有界事件查詢。
- 以 adapter 接入圖片 FIFO、Qwen 回合/explore/worker、parent shell/tests、MCP discovery/session/call；不把所有工作強制序列化。
- 區分停止已接受、清理中、資源已釋放及清理失敗；不能因為 join timeout 就宣告已停止。
- 延用 image job id/preview API 與既有完成證據，加入 owner-scoped 的 /jobs、/job、/cancel 與版本化 Web 事件。
- 保存最小診斷事件與重啟後 interrupted 狀態，不自動重播 shell、MCP write 或生圖；job lifecycle 和任務 semantic outcome 分開。
- 以 legacy/observe/enforce 三階段 rollout，observe 僅觀察同一次執行；不雙跑工具。

## Capabilities

### New Capabilities

- agent-job-runtime: 工作身分、擁有權、程序管理、取消／清理、診斷持久化與統一介面。

### Modified Capabilities

- image-job-control: 明定推論 handle 仍為 process-local，而最小診斷 metadata 可持久化；不提供 denoising 續跑。

## Impact

- 新增 ccb/jobs/；修改 imagejobs.py、imagegen.py、agent 的執行／MCP／worker adapter、backends、controller、commands、server 與 Web renderer。
- Job journal 僅擁有 lifecycle 事實；既有 trajectory/evidence 仍擁有工具效果及完成判定，以引用關聯，不能互相假造成功。
- 維持圖片每 process 一件、MLX worker 上限二及外部 server 保守降一；共用 MLX server 是有租約的服務，單一 job 不能任意卸載它。
- 前置為 extend-harness-entrypoint-evaluation 的基礎入口 fixtures；producer adapter 逐批交付，每批能退回舊路徑。
- 研究與回退方案見 ../../../docs/plans/harness-evolution-20260906/README.md。
