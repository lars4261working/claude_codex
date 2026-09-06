## Why

一般 Qwen shell 與 parent tests 目前主要依賴路徑規則及指令黑名單，不能提供 OS 層的檔案效果限制。worker 的 Seatbelt policy 已存在，但它禁止一般子程序，只適合受限 Python 測試，不能直接拿來包所有 shell。

## What Changes

- 引入獨立的 process sandbox provider，將 host-side 權限決策轉為固定 argv 與唯讀能力報告。
- 首先驗證這台 Mac 的 Seatbelt provider；Linux 採 bubblewrap，必須有 Linux 原生測試才可宣稱支援；Windows 與 Landlock fallback 留明確 unavailable。
- 分開回報檔案讀寫、網路與程序生命週期限制，不用一個 sandbox=true 宣稱完整隔離。
- required 模式若缺 backend、policy probe 失敗或必需的限制僅 partial，拒絕執行；不在錯誤後偷偷降回黑名單。
- 保留既有 Workspace、denylist、full-access 確認與 worker 權限；新的 shell provider 不能擴大任何既有權限。
- 預設 legacy，相容性及原生邊界測試通過後逐項啟用；使用者明確選用的 full-access 會顯示未套用 OS 隔離。

## Capabilities

### New Capabilities

- qwen-process-sandbox: OS 限制請求、平台 provider、分軸 enforcement 報告與 fail-closed 執行。

### Modified Capabilities

無；此案新增 OS 層契約，不放寬既有 qwen-agent-tools 和 worker 的權限要求。

## Impact

- 新增 ccb/agent/process_sandbox/，由 Job process supervisor 執行核准過的 argv；tool lifecycle 在 host 端完成前置檢查。
- 第一批只包一般 run_bash 與 parent run_tests；MCP、MLX、image runner、Claude/Codex CLI 各保留既有 authority，不宣稱已被此案隔離。
- worker 的嚴格 policy 在等價回歸前維持原樣。
- 核心仍使用 Python 標準庫；Linux bwrap 是選用外部執行檔，不自動安裝或下載。
- macOS 硬連結、逃離 process group、runtime read roots 等不確定項列為明確 release blocker，詳見 design.md。
