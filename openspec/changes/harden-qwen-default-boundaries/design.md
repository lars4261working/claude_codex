## Context

ccb 的 Qwen harness 有兩條執行效果的通道：

- **檔案工具**：`write_file`、`edit_file`、`apply_patch`、`edit_document`、`download_file`、`merge_worker_patches`、git 工具的寫入。全部經過 `Workspace.resolve(for_write=True)`。
- **行程**：`run_bash`、parent `run_tests`、MCP stdio server。

worker 已經有嚴格的受保護路徑與 Seatbelt 測試政策，但**主代理**的預設值比 worker 寬鬆得多。

| 項目 | 主代理預設 | worker |
|---|---|---|
| Git control paths | 可寫（`deny_git_admin=False`） | 拒絕 |
| `.ai-shared/` | 可寫 | 拒絕（`PROTECTED_ROOTS`） |
| `.claude/`、`CLAUDE.md` 等 | 可寫 | 可寫 |
| shell 環境 | `dict(os.environ)` | allowlist（tests 路徑） |
| shell OS 隔離 | legacy（無） | Seatbelt（tests 路徑） |

威脅模型：本機單人使用，攻擊者無法直接操作 ccb，但可以控制 Qwen 會讀到的內容（網頁、下載檔、專案內檔案、MCP 回應、交接檔）。目標是讓**提示注入無法不經使用者同意就提升 ccb 自身權限或取得只存在於環境變數的憑證**。

誠實界線：legacy shell 等同使用者本人，能讀寫 HOME 下任何檔案。本案不宣稱關閉這條路；只關掉「不需要 shell 就能做到」的路徑，並在回合邊界偵測、還原 ccb 自己的設定。完整邊界仍需 `qwen_process_sandbox: required`。

## Goals / Non-Goals

**Goals**

- 檔案工具無法寫入 ccb 控制面（A 級），寫入代理／IDE 指令檔（B 級）必須經過使用者確認。
- legacy shell 與 parent tests 只繼承最小環境。
- 回合內任何管道對 ccb 設定的修改，都會在回合結束時被發現；未經 ccb 自己寫入的修改會被還原，並隔離保存。
- 本機 Web API 只接受持有啟動 secret 的呼叫者，CLI 旗標值全部經過列舉驗證。
- 不增加總開關；新設定鍵只做「加嚴」或「明確加入例外」。

**Non-Goals**

- 把 `qwen_process_sandbox` 預設改成 `required`（另案決策）。
- 修補 shell denylist 的 regex 繞過（它是 advisory；真正邊界是 OS sandbox）。
- `read_webpage` 網域白名單、交接內容信任標記、full-access 每指令確認、write/edit symlink 競態、MCP 首次啟動確認。這些列在 proposal 的後續清單。
- Claude Code／Codex 回合的檔案效果。它們有各自的權限系統，由使用者選擇的 permission mode 負責。

## Decisions

### D1：受保護控制路徑只有一份定義

新增 `ccb/agent/control_paths.py`，提供：

- `classify(path, root) -> None | "A" | "B"`
- `git_admin_dirs(root) -> tuple[Path, ...]`
- `fingerprint(root) -> ControlSnapshot`
- `diff(before, after) -> ControlDiff`

`Workspace`、`workers.PROTECTED_ROOTS`、完整性檢查都從這裡取值。這是為了避免重演 engine 設定白名單漏鍵的問題：同一份清單有多個副本，總有一份會過期。

比對規則：

- 同時檢查 **lexical 路徑**（模型給的字串）與 **resolved 路徑**（跟隨 symlink 後）。任一命中即算受保護，這樣 symlink 別名也逃不掉。
- 以路徑「元件」比對，不是子字串。元件先做 Unicode NFC 正規化再 `casefold()`，因為 macOS APFS 預設不分大小寫，且檔名可能是 NFD。
- 規則：

| 級別 | 規則 |
|---|---|
| A | 任何元件為 `.ai-shared` 或 `.git` |
| A | 位於 `git_admin_dirs(root)` 之內。`.git` 是檔案（worktree、submodule）時，解析其 `gitdir:` 與 `commondir`；不呼叫 git 子程序 |
| B | 任何元件為 `.claude`、`.codex`、`.qwen`、`.vscode` |
| B | 最後一個元件為 `claude.md`、`agents.md`、`.mcp.json`（casefold 後比對） |
| B | 設定鍵 `qwen_protected_paths_extra` 的 glob（相對專案根）；只能新增，不能覆蓋或移除上面任何一項 |

- `.gitignore`、`.gitattributes` 對主代理**不**列入。改它們是正常需求；`.gitattributes` 的 filter driver 要在 `.git/config` 裡設定才會執行，而後者已是 A 級。worker 維持既有拒絕。

**替代方案（不採用）**：把主代理也設成 `deny_git_admin=True`。會連 `.gitignore` 一起擋，而且不涵蓋 `.ai-shared`、`.claude`。

### D2：A 級硬拒絕、B 級逐次確認

- A 級：`Workspace.resolve(for_write=True)` 在**所有權限等級**（含 full-access）拒絕。錯誤訊息要讓模型知道怎麼做：請使用者用 `/settings`、設定面板或自行編輯；Git 操作改用 git 工具或請使用者執行。
- B 級：寫入前呼叫 `ctx.ask`，每次寫入各問一次，不累積成整回合授權。提示內容包含：
  - 相對路徑；
  - 新建或覆寫；
  - 寫入前後的位元組數；
  - 前 400 字的新內容預覽。
- `ctx.ask is None`（Web、worker、evaluation）時拒絕（fail closed），比照既有 full-access 確認的做法（`shell.py:_require_full_access_confirmation`）。
- 讀取不受影響：模型仍可讀 `.ai-shared/config.json` 回答設定問題。

### D3：最小化繼承環境

新增 `host_command_env(cfg) -> dict`，legacy `run_bash` 與 parent `run_tests` 的非 sandbox 路徑都改用它。required sandbox 與 worker tests 路徑維持各自既有的更嚴格 allowlist，不改。

- 基本 allowlist（存在才帶）：
  - 系統：`PATH`、`HOME`、`USER`、`LOGNAME`、`SHELL`、`TERM`、`TMPDIR`、`TZ`、`LANG`、`LC_*`
  - 工具鏈根目錄：`VIRTUAL_ENV`、`CONDA_PREFIX`、`CONDA_DEFAULT_ENV`、`PYENV_ROOT`、`PYENV_VERSION`、`NVM_DIR`、`NVM_BIN`、`GOPATH`、`GOROOT`、`CARGO_HOME`、`RUSTUP_HOME`、`JAVA_HOME`
- 這些是「工具鏈位置」，不是憑證。刻意排除 `SSH_AUTH_SOCK`、`*_TOKEN`、`*_KEY`、`*_SECRET`、`AWS_*`、`GH_*`、`GITHUB_*`、`HF_*`、`OPENAI_*`、`ANTHROPIC_*`；allowlist 本身就不會帶到它們。
- `qwen_shell_env_passthrough`：名稱清單，允許結尾一個 `*`（例如 `MYTOOL_*`）。使用者明確列入的名稱才會帶入，包含 `SSH_AUTH_SOCK`。
- 照舊：`CCB_AGENT=1`、移除 `CLAUDECODE`。
- 保留 HOME 是因為 pip、npm、git 需要它。這代表 legacy shell 仍能讀 `~/.ssh` 等檔案；本案只移除「只存在於環境變數」的憑證，文件要寫清楚。

### D4：回合邊界控制檔完整性檢查

掛點：`QwenBackend._run_started_turn` 外層的 `try/finally`。TUI 與 Web 都走這裡；explore、worker 都在 parent 回合的時間窗內。

- **開始**：在 ccb 的回合前置作業（交接同步、設定讀取）**之後**、第一次模型呼叫**之前**取指紋 `before`。
- **結束**：在 `finally` 取 `after`，涵蓋正常結束、`/stop`、逾時與例外。

**指紋範圍**：

- `.ai-shared/config.json`、`.ai-shared/prompts/**`
- `.git/config`、`.git/hooks/**`（依 D1 解析的 gitdir）
- 專案根的 B 級檔與 B 級目錄內容

每檔記 `(size, mtime_ns, sha256)`，目錄另記名單。上限 512 個檔、合計 8 MiB；超過時該目錄標為 `unverifiable`，並在回合結束時提示。

**ccb 自己的寫入**：`Project.update_config()` 與 prompts 設定檔寫入完成後，呼叫 `control_paths.note_trusted_write(path)`，把該檔在目前回合的基準更新成寫入後的指紋。這是 in-process 呼叫，legacy shell 無法偽造。

**處置**：

| 變更 | 處置 |
|---|---|
| `.ai-shared/config.json`、`.ai-shared/prompts/**` 被非 ccb 寫入改動 | 把被改的版本移到 `.ai-shared/quarantine/<turn-id>/` 保存，再以 temp 檔加 `os.replace` 原子還原為 `before` 內容。若 `before` 時檔案不存在，則移除新檔並隔離保存 |
| 其他受保護檔變更 | 不還原（例如 `git remote add` 是合法操作），列出路徑 |
| 高風險樣式 | 額外標記：`.git/hooks/` 新增或改動可執行檔；`.git/config` 出現 `core.fsmonitor`、`core.hooksPath`、`core.sshCommand`、`filter.`、以 `!` 開頭的 alias；`.claude/settings*.json` 出現 `hooks`；`.vscode/tasks.json` 出現 `runOn`；`.mcp.json` 新增 server |

**回報**：

- 回合活動列加一行摘要。
- 最終回答之後附上 ccb 產生的「控制檔變更」區塊（不是模型文字，不會被當成模型宣稱）。
- 寫入 trajectory／audit 事件。
- 沒有變更時完全不輸出。

**回合結束時沒有使用者在場的情境**：只還原 A 級，不詢問；理由見風險段。

### D5：Web 伺服器呼叫者驗證

- 每個 `ccb chat` process 啟動時產生 `secrets.token_urlsafe(32)`，只存在記憶體。
- 終端顯示並由 `webbrowser.open` 開啟 `http://127.0.0.1:<port>/?token=<secret>`。
- `GET /?token=<secret>` 驗證成功時回 `303 → /`，同時：
  - 設 cookie `ccb_session_<port>=<secret>`（`HttpOnly`、`Path=/`）。cookie 名稱帶埠號，因為 cookie 不分埠，多個 instance 才不會互相覆蓋。
  - 加 `Cache-Control: no-store`、`Referrer-Policy: no-referrer`。網址列不保留 token。
- 之後所有請求都必須帶 cookie，或帶 `X-CCB-Token` header（給測試與腳本用）。涵蓋 `/`、`/api/*`、`/api/events`、`/api/image*`、全部 POST。
  - 比對用 `hmac.compare_digest`。
  - 缺少或錯誤時回 401：頁面請求給一頁說明（「請使用終端顯示的網址開啟」），API 給 JSON。
- 既有 Host/Origin 檢查保留，順序在 secret 檢查之前。
- framing：所有回應加 `Content-Security-Policy: frame-ancestors 'self'`，必要時加上編輯器來源（見下）。

**cookie 的 SameSite 與 VSCode Simple Browser（需驗證）**

- Simple Browser 是在 `vscode-webview://` 文件裡放一個 iframe 載入本機網址，屬於跨站 framing。
  - `SameSite=Strict`／`Lax` 的 cookie 在這種 iframe 裡不會送出，介面會載入失敗。
  - 這正好也擋住了惡意網頁 iframe 嵌入（點擊劫持）。
- 方案 a（優先驗證）：設定 `chat_embed_vscode: true` 時，cookie 改為 `SameSite=None; Secure`，CSP 加上 `vscode-webview:`。
  - 依賴 Chromium／Electron 把 `http://127.0.0.1` 視為 secure context，並接受 Secure cookie。
  - 跨站 POST 仍由既有 Origin 檢查擋住；跨站 framing 由 `frame-ancestors` 擋住。
- 方案 b（a 不成立時）：前端從自己的網址讀 token 存在記憶體。`fetch` 加 header，`EventSource` 與 `<img>` 改帶 `?token=`。改動較大，只在 a 失敗時才做。
- 預設值由 tasks 5.6 的驗證結果決定：
  - a 在 Chrome、Safari、VSCode 都通過 → `chat_embed_vscode` 預設 `true`，維持 README 的承諾。
  - 否則預設 `false`，cookie 用 `SameSite=Strict`，README 改寫成「啟用 `chat_embed_vscode` 後才能內嵌」。

### D6：每回合 CLI 選項驗證

`/api/send` 的 `permission` 必須屬於 `claude_permission` 的列舉，`sandbox` 必須屬於 `codex_sandbox` 的列舉。列舉沿用 `server.py:149-151` 同一份定義，不另抄一份；不在列舉內時回 400，且不啟動任何 CLI。

backend 組 argv 前再驗一次（深度防禦）。TUI 路徑若有相同參數也套用。

### D7：不加總開關、回退方式

- 不新增 `qwen_boundary_hardening` 之類的開關。審查已指出 124 個設定鍵造成組合爆炸，而且這些是預設安全邊界。
- 新增的設定鍵只有：
  - `qwen_protected_paths_extra`（只能加嚴）
  - `qwen_shell_env_passthrough`（明確例外）
  - `chat_embed_vscode`（編輯器內嵌）
- 三個鍵都要加進 `ccb/config.py` DEFAULTS、`ccb/chat/engine.py` 的 Qwen 白名單（前兩個）、`server.py` 的設定 API 白名單，並各有一條測試證明「改設定真的會到達 backend」。這是為了不再犯同類的漏鍵錯誤。
- 回退：`git revert` 本案的 commits。沒有資料遷移；quarantine 目錄可直接刪除。

## Risks / Trade-offs

- **[使用者依賴 shell 內的憑證環境變數，例如 `gh`、`huggingface-cli`]** → 回合中命令失敗時，錯誤輸出常不明顯。緩解：
  - `run_bash` 結果在非零 exit 時附一行提示：「環境變數已最小化，若需要請加入 `qwen_shell_env_passthrough`」。
  - 在 README／USAGE 寫明。
- **[回合中使用者手動編輯 config.json，被當成非 ccb 寫入而還原]** → 機率低但會困惑。緩解：修改版保存在 quarantine，提示文字說明原因與還原方式。設定面板與 `/settings` 的寫入走 `note_trusted_write`，不受影響。
- **[延遲寫入逃過時間窗]**：例如 `nohup` 背景程序在回合結束後才改設定。→ 本案不涵蓋，於文件與 proposal 列為已知限制；根本解是 OS sandbox。下一個回合開始時的 `before` 會把它當成基準，不會報警。
- **[cookie 行為在 Safari、Electron 不一致]** → D5 的驗證 gate 加方案 b 備援。驗證前不改 README 的承諾。
- **[B 級確認太頻繁]**：例如使用者要求「幫我改 CLAUDE.md 十處」。→ 每次 `write_file`／`edit_file` 各問一次；`apply_patch` 對同一份 patch 只問一次，列出所有 B 級檔。可接受，因為這些檔會影響其他 AI 的行為。
- **[指紋計算拖慢回合]** → 上限 512 檔、8 MiB；只掃列舉的路徑，不掃整個 `.git`。

## Migration Plan

1. 先落地 D1（純函式加單元測試），再依序接 D2（Workspace）、worker 清單、D3、D4、D5／D6。
2. 每一步跑全套離線測試。D5 會改動現有 `tests/test_server.py` 的 HTTP 請求（加 header），屬於預期的測試修改，要在測試清單註明。
3. 人工驗證（瀏覽器、VSCode、真 Qwen 注入 fixture）列在 test-plan.md 的人工項，未執行前保持未勾。

## Open Questions

- `.github/workflows/` 是否列為 B 級？它不會在本機執行，但 push 後會在 CI 執行。暫不列入，留待後續 change 依使用情境決定。
- Claude／Codex 回合是否也套用 D4 的完整性檢查（只偵測不還原）？可以提升跨 AI 交接的可信度，但會改到 `_CLIBackend`。暫不做。
