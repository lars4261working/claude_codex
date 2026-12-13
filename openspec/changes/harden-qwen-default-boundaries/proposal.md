> **狀態：暫停，不實作（2026-12-13）。** 使用者決定不再延續 ccb 架構，本 change 只保留作為審查紀錄與設計參考；tasks 全部未開始。日後若重啟 ccb，請先重跑 tasks 0.1 的基線再動工。另外使用者不使用 VSCode Simple Browser，D5 可直接採 `SameSite=Strict`，不需要做內嵌驗證。

## Why

2026-12-13 的三路唯讀審查（核心迴圈／安全／架構）加上人工重現確認：在**預設設定**下，被提示注入的本機 Qwen 可以不經任何確認提升自己的權限、拿到宿主的憑證環境變數。設計上的防護（SSRF、worker patch、Host/Origin）都做得細，但下列四個預設缺口讓它們可以被繞過：

1. **主代理可寫入控制檔。** `Workspace.resolve(for_write=True)` 只在 `deny_git_admin=True` 時保護 Git control paths，而這個旗標只有 worker 會開（`ccb/agent/worker_runtime.py:149`）。主代理的 `write_file`／`edit_file`／`apply_patch` 等工具可以改 `.ai-shared/config.json`、`.git/config`、`.claude/`、`CLAUDE.md`。`Project.config` 每次存取都重讀檔案（`ccb/config.py:748-758`），因此下一回合就生效：可以自升 `full-access`、開網路、把 sandbox 改回 legacy、新增會在探索階段以任意 argv 啟動的 MCP server。
2. **shell 繼承整個宿主環境。** 預設 `qwen_process_sandbox: "legacy"`（`ccb/config.py:134`），`run_bash` 以 `dict(os.environ)` 啟動（`ccb/agent/tool_handlers/shell.py:62`），parent `run_tests` 的非 sandbox 路徑相同（`ccb/agent/tool_handlers/tests.py:223`）。在 `workspace-write` 下不需確認，就能讀到 API token、`SSH_AUTH_SOCK` 等只存在於環境變數的憑證。
3. **legacy shell 可以直接改控制檔。** 即使補上第 1 點，未隔離的 shell 仍能 `echo > .ai-shared/config.json`；目前沒有任何機制會發現或還原。
4. **本機 Web 伺服器沒有呼叫者驗證。** Host/Origin 檢查擋住了瀏覽器跨站請求，但同機任何程序（包括 legacy shell 裡的模型）都能直接 POST `/api/settings` 開啟 `bypassPermissions`／`danger-full-access`。`/api/send` 的 `permission`／`sandbox` 未驗證就成為 CLI 旗標（`ccb/chat/server.py:851-854` → `ccb/chat/backends.py:283-285, 360`）。首頁沒有 framing 限制。

這些都是小範圍修改，但能直接關掉「注入 → 自我提權」這條路徑，因此列為 P0，優先於體驗類修正（工具選擇誤判、跨後端宣稱中和）與結構整理。

## What Changes

- **受保護控制路徑（單一定義）**：新增一份 host 擁有的清單，分兩級。
  - A 級（ccb 控制面）：`.ai-shared/`、`.git/`（含 gitdir 解析後的實際路徑）。檔案工具在**所有**權限等級一律拒絕寫入。
  - B 級（代理／IDE 的指令與自動化檔）：`.claude/`、`.codex/`、`.qwen/`、`.vscode/`、`.mcp.json`、`CLAUDE.md`、`AGENTS.md`。每次寫入都需使用者確認；沒有詢問通道時拒絕。
  - 使用者可用設定「新增」B 級路徑，但不能移除預設項。
- **worker 受保護清單**對齊 A＋B 兩級（worker 沒有詢問通道，B 級一律拒絕）。
- **最小化繼承環境**：legacy `run_bash` 與 parent `run_tests` 的非 sandbox 路徑改為 allowlist 環境。只帶執行所需的變數，另提供 `qwen_shell_env_passthrough` 讓使用者明確加入其他名稱。
- **回合邊界控制檔完整性檢查**：每個 Qwen 回合開始時記錄控制檔指紋，結束時（含停止、逾時、例外）比對。
  - `.ai-shared/config.json` 與 `.ai-shared/prompts/` 被回合內的非 ccb 寫入修改時，還原成回合開始的內容，並把被改的版本隔離保存供檢視。
  - 其他受保護檔案只做可見警告，並標出高風險變更（例如 Git hooks、`core.fsmonitor`、Claude hooks）。
- **Web 伺服器呼叫者驗證**：每個 process 產生一次性 secret，只出現在終端顯示的啟動網址。所有請求（頁面、API、SSE、圖片）都必須帶這個 secret，framing 只允許自身與明確支援的編輯器內嵌。`/api/send` 的 `permission`／`sandbox` 以既有列舉驗證。
- **不新增總開關**：這些是預設安全邊界，不提供一鍵關閉（避免再加大設定組合）。逃生口只有 B 級確認、env passthrough 與編輯器內嵌設定；回退方式為 git revert。

## Capabilities

### New Capabilities

- `local-chat-server`：本機 Web 介面的呼叫者驗證、framing 政策與每回合 CLI 選項驗證。

### Modified Capabilities

- `qwen-agent-tools`：新增受保護控制路徑、最小化繼承環境、回合邊界控制檔完整性三項要求。
- `qwen-writable-workers`：worker patch 的受保護路徑擴充到 A＋B 兩級。

## Impact

- 程式：`ccb/agent/sandbox.py`（Workspace 寫入檢查）、新模組 `ccb/agent/control_paths.py`（清單與指紋，供 Workspace／workers／完整性檢查共用）、`ccb/agent/tool_handlers/shell.py`、`ccb/agent/tool_handlers/tests.py`、`ccb/agent/workers.py`（`PROTECTED_ROOTS`）、`ccb/chat/backends.py`（`QwenBackend._run_started_turn` 前後掛完整性檢查）、`ccb/config.py`（`update_config` 通知基準更新、新增設定鍵）、`ccb/chat/engine.py`（新設定鍵進白名單）、`ccb/chat/server.py`（secret、cookie、framing header、參數驗證）、`ccb/chat/static/index.html`（未授權頁面提示，盡量不改）。
- 使用者可見變化：
  - 模型無法再透過檔案工具改 ccb 設定或 Git 內部檔。改 `CLAUDE.md` 等檔案會跳確認。
  - shell 裡看不到未列入 allowlist 的環境變數。
  - Web 介面必須用終端印出的網址開啟（舊書籤會得到說明頁）。
  - VSCode Simple Browser 是否維持可用，取決於 design.md D5 的驗證結果。
- 已知不涵蓋（列入後續 change）：legacy shell 對 HOME 內檔案的讀寫、回合結束後才觸發的延遲寫入、shell 黑名單繞過、`read_webpage` 帶 query 外送（Web 預設關閉）、交接內容的信任標記、full-access 每回合只確認一次、write/edit 的 symlink 競態、MCP 首次啟動確認。真正的 shell 邊界仍是 `qwen_process_sandbox: required`；把它改成預設值需另案決策（見 archive `2026-09-14-add-qwen-shell-os-sandbox` tasks 5.4）。
- 與進行中 change 的關係：`harden-qwen-agent-control-plane`（57/58，只剩真模型矩陣）與 `add-qwen-skills-tool-search`（5/25）都不改上述檔案的同一段落；本案在 `_run_started_turn` 的掛點只包外層，不改迴圈本體。
