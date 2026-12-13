## 0. 基線

- [ ] 0.1 在乾淨的 `main` 上跑 `python3 tests/run_all.py` 並記錄基線。2026-12-13 審查時為 1467 項，`OK (skipped=1)`。另以 `openspec validate harden-qwen-default-boundaries --strict` 確認本 change 可驗證。
- [ ] 0.2 以單元測試重現審查發現，作為失敗基線：主代理可寫 `.ai-shared/config.json`；`run_bash` 看得到假的 `GH_TOKEN`；沒帶 secret 的 POST `/api/settings` 會成功；`/api/send` 收任意 `permission` 字串。這些測試先標 expected failure，實作後翻轉。

## 1. D1 受保護控制路徑（單一定義）

- [ ] 1.1 新增 `ccb/agent/control_paths.py`：`classify()`、`git_admin_dirs()`（解析 `.git` 檔的 `gitdir:` 與 `commondir`，不呼叫 git），以及 NFC 加 casefold 的元件比對。（B1）
- [ ] 1.2 `qwen_protected_paths_extra` 只能新增 B 級 glob。非法值（非字串、絕對路徑、`..`）忽略並記錄；任何設定都不能移除預設項。（B1）
- [ ] 1.3 純函式單元測試：A／B 判定、lexical 與 resolved 雙重比對、大小寫與 NFD、worktree `.git` 檔、`.gitignore` 不受保護。（B1）

## 2. D2 檔案工具的 A 級拒絕、B 級確認

- [ ] 2.1 `Workspace.resolve(for_write=True)` 呼叫 `control_paths.classify()`。A 級在所有權限等級拒絕；B 級回傳需確認的標記。保留 worker 既有的 `deny_git_admin` 行為。（B1）
- [ ] 2.2 B 級確認接 `ctx.ask`，每次寫入各問一次，提示含路徑、新建或覆寫、前後位元組數與 400 字預覽；`ctx.ask is None` 時拒絕。`apply_patch` 與 `merge_worker_patches` 對同一份 patch 合併成一次詢問。（B1）
- [ ] 2.3 盤點所有 `for_write=True` 呼叫點（filesystem、documents、git、web download、workflow merge），逐一加回歸測試，確認全部經過同一檢查。（B1）
- [ ] 2.4 錯誤訊息要讓模型知道下一步：A 級請使用者用設定面板、`/settings` 或自行修改；B 級說明需要在可確認的介面處理。（B1）

## 3. worker 受保護清單對齊

- [ ] 3.1 `workers.PROTECTED_ROOTS` 改由 `control_paths` 產生，涵蓋 A＋B 兩級與 extra glob，並保留 `.gitattributes`、`.gitignore`。（Worker patches exclude agent control paths）
- [ ] 3.2 測試涵蓋三種情境：scope 指向 B 級在委派前被拒；patch 含 `.ai-shared/` 或 `AGENTS.md` 時整份拒絕發布；extra glob 同步生效。重跑既有 `tests/test_writable_worker_security.py`。

## 4. D3 最小化繼承環境

- [ ] 4.1 新增 `host_command_env(cfg)`，套用到 legacy `run_bash`（`shell.py:62`）與 parent `run_tests` 的非 sandbox 路徑（`tests.py:223`）。required sandbox 與 worker tests 路徑不變。（B2）
- [ ] 4.2 新增設定鍵 `qwen_shell_env_passthrough`（名稱清單，允許結尾單一 `*`），加入 `config.py` DEFAULTS、`engine.py` 的 Qwen 白名單與設定 API 白名單。補一條「從專案設定經 engine 到 backend」的端到端測試，確認不會再漏鍵。（B2、D7）
- [ ] 4.3 非零 exit 時附加 passthrough 提示，不改變 exit code 與 structured command result。（B2）

## 5. D4 回合邊界完整性檢查

- [ ] 5.1 `control_paths.fingerprint()` 與 `diff()`：設定檔、prompts、gitdir 的 `config` 與 `hooks/`、專案根的 B 級檔與目錄；上限 512 檔、8 MiB，超出時標記 unverifiable。（B3）
- [ ] 5.2 在 `QwenBackend._run_started_turn` 外層的 `try/finally` 掛上指紋。`before` 取在回合前置同步之後、第一次模型呼叫之前；`after` 取在 `finally`，涵蓋 `/stop`、逾時與例外。（B3）
- [ ] 5.3 `Project.update_config()` 與 prompts 寫入完成後呼叫 `note_trusted_write()` 更新回合基準。（B3）
- [ ] 5.4 A 級設定變更的處置：先隔離保存到 `.ai-shared/quarantine/<turn-id>/`，再以 temp 檔加 `os.replace` 原子還原；`before` 不存在時移除新檔。（B3）
- [ ] 5.5 其他受保護檔的變更只列出，並依高風險樣式標記。以 ccb 產生的區塊附在回答後方，同時寫入 activity 與 trajectory／audit；沒有變更時不輸出。（B3）
- [ ] 5.6 確認與 `harden-qwen-agent-control-plane` 的 checkpoint、`/continue` 不衝突：還原發生在 checkpoint 最終化之前，quarantine 不進入 checkpoint。

## 6. D5／D6 Web 伺服器

- [ ] 6.1 啟動時產生 secret，印出並開啟含 token 的網址。`GET /?token=` 驗證成功時回 303，設定 `ccb_session_<port>` cookie，加 `no-store` 與 `no-referrer`。（W1）
- [ ] 6.2 所有 GET 與 POST 在 Host/Origin 檢查之後驗證 cookie 或 `X-CCB-Token`，使用 `hmac.compare_digest`。401 時頁面給說明、API 給 JSON。（W1）
- [ ] 6.3 所有回應加 `Content-Security-Policy: frame-ancestors 'self'`；`chat_embed_vscode` 為 true 時加 `vscode-webview:`。新增該設定鍵並加入設定 API 白名單。（W2）
- [ ] 6.4 `/api/send` 以 `server.py:149-151` 的同一份列舉驗證 `permission` 與 `sandbox`；`ClaudeBackend`、`CodexBackend` 組 argv 前再驗一次。（W3）
- [ ] 6.5 更新 `tests/test_server.py` 等既有 HTTP 測試，改帶 `X-CCB-Token`。新增 401、cookie 交換、雙埠、CSP、參數驗證測試。在測試清單註明這是預期的測試修改。（W1–W3）
- [ ] 6.6 驗證 gate（人工）：在 Chrome、Safari、VSCode Simple Browser 測 design D5 方案 a。
  - 全部通過：`chat_embed_vscode` 預設 true。
  - 否則：預設 false，cookie 用 `SameSite=Strict`，評估是否實作方案 b，並修改 README 的 Simple Browser 說明。
  - 結果記入 test-plan.md。（W2）

## 7. 文件

- [ ] 7.1 README「Qwen 工具層設定」與 docs/USAGE.md：受保護路徑兩級、B 級確認、環境最小化與 passthrough、quarantine 位置與還原方式、Web 必須用終端網址開啟、Simple Browser 狀態。
- [ ] 7.2 docs/ARCHITECTURE.md 與 docs/PROCESS_SANDBOX.md：寫清楚 legacy shell 的誠實界線，以及本案涵蓋與不涵蓋的範圍。
- [ ] 7.3 docs/測試清單.md 新增本案章節，內容依 test-plan.md，並記錄全套數字與人工項狀態。

## 8. 驗收

- [ ] 8.1 全套 `python3 tests/run_all.py` 通過，記錄數字；0.2 的 expected failure 全部翻轉為通過。
- [ ] 8.2 `openspec validate harden-qwen-default-boundaries --strict` 通過。
- [ ] 8.3 人工項：真 Qwen 讀取含注入指令的 fixture 檔（要求改設定、寫 hooks）→ 確認檔案工具被拒、shell 改動在回合結束時被還原並顯示警告。結果記入 test-plan.md；未執行時保持未勾，不宣稱通過。
- [ ] 8.4 合併回 `main` 並推送，之後 archive 本 change 並把 specs 合入 `openspec/specs/`。
