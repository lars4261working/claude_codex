## ADDED Requirements

### Requirement: B1 Agent control paths are protected from file tools

系統 SHALL 以單一 host 定義判定受保護控制路徑，並由所有經 `Workspace.resolve(for_write=True)` 的檔案工具共用。A 級（任何路徑元件為 `.ai-shared` 或 `.git`，或位於專案 `.git` 檔案所指向的 gitdir／commondir 之內）MUST 在所有權限等級（含 full-access）拒絕寫入。B 級（任何元件為 `.claude`、`.codex`、`.qwen`、`.vscode`，或檔名為 `CLAUDE.md`、`AGENTS.md`、`.mcp.json`，以及使用者以 `qwen_protected_paths_extra` 新增的 glob）MUST 在每次寫入前取得使用者明確同意；沒有詢問通道時 MUST 拒絕。判定 SHALL 同時檢查模型提供的 lexical 路徑與跟隨 symlink 後的 resolved 路徑，元件比對 SHALL 先做 Unicode NFC 正規化並忽略大小寫。設定 MUST NOT 能移除或縮小預設清單。讀取 MUST NOT 因本要求而受限，`.gitignore` 與 `.gitattributes` 對主代理 MUST 維持可寫。

#### Scenario: Model edits ccb configuration through a file tool

- **WHEN** 主代理在 workspace-write 或 full-access 下以 `write_file`、`edit_file`、`apply_patch` 或 `edit_document` 寫入 `.ai-shared/config.json`
- **THEN** 工具回傳可行動的錯誤，說明請使用者透過設定面板或 `/settings` 修改，檔案內容不變，回合繼續

#### Scenario: Symlink alias points into Git control data

- **WHEN** 專案內一個 symlink 指向 `.git/config` 或 `.git/hooks/`，模型對該 symlink 路徑呼叫寫入工具
- **THEN** resolved 路徑命中 A 級，寫入被拒絕

#### Scenario: Worktree gitdir outside the project under full-access

- **WHEN** 專案根的 `.git` 是指向外部 gitdir 的檔案，權限為 full-access，模型寫入該 gitdir 內的檔案
- **THEN** 寫入因位於解析後的 gitdir 而被拒絕，不因 full-access 解除路徑邊界而放行

#### Scenario: Case and normalization variants

- **WHEN** 模型使用 `.AI-Shared/Config.json`、`Claude.md` 或 NFD 形式的同名路徑
- **THEN** 判定結果與標準寫法相同

#### Scenario: Instruction file edit is confirmed

- **WHEN** 使用者在 TUI 要求修改 `CLAUDE.md`，模型呼叫 `edit_file`
- **THEN** 系統顯示相對路徑、新建或覆寫、前後位元組數與內容預覽，使用者同意後才寫入；同回合下一次 B 級寫入仍要重新詢問

#### Scenario: Instruction file edit without a confirmation channel

- **WHEN** Web 回合、worker 或 evaluation 中的模型寫入 B 級路徑
- **THEN** 寫入被拒絕，錯誤訊息說明需要在可詢問的介面中由使用者確認

#### Scenario: Ordinary ignore file edit

- **WHEN** 主代理在 workspace-write 下修改專案根的 `.gitignore`
- **THEN** 依既有規則寫入，不觸發 A 級拒絕或 B 級確認

### Requirement: B2 Host commands inherit a minimal environment

legacy `run_bash` 與 parent `run_tests` 的非 sandbox 路徑 SHALL 以 host 定義的 allowlist 建立子程序環境，只包含執行所需的系統與工具鏈位置變數。未列入 allowlist 的宿主環境變數 MUST NOT 傳入，包括 `SSH_AUTH_SOCK` 與名稱含 token、key、secret 的變數。使用者 SHALL 能以 `qwen_shell_env_passthrough` 明確加入名稱（允許結尾單一 `*`），模型與工具參數 MUST NOT 能改變此清單。`CCB_AGENT=1` SHALL 保留，`CLAUDECODE` MUST 被移除。required sandbox 與 worker tests 路徑 SHALL 維持各自既有、更嚴格的環境。

#### Scenario: Secret environment variable is not visible to the shell

- **WHEN** 宿主環境含有 `GH_TOKEN`、`AWS_SECRET_ACCESS_KEY` 與 `SSH_AUTH_SOCK`，模型以 legacy `run_bash` 列出環境
- **THEN** 輸出不包含這些變數，但包含 `PATH`、`HOME`、`LANG` 與 `CCB_AGENT=1`

#### Scenario: User passes through a named variable

- **WHEN** 使用者在設定中加入 `qwen_shell_env_passthrough: ["HF_HOME", "MYTOOL_*"]`
- **THEN** 這些名稱存在於宿主時會傳入 shell，其他未列名稱仍被排除

#### Scenario: Command fails after environment minimisation

- **WHEN** legacy `run_bash` 的命令以非零 exit 結束
- **THEN** 結果附上一行提示，說明環境已最小化以及如何加入 passthrough，不改變原 exit code

### Requirement: B3 Control files are checked across each Qwen turn

系統 SHALL 在每個 Qwen 回合的第一次模型呼叫前記錄受保護控制檔的指紋，並在回合結束時（含正常結束、停止、逾時與例外）比對。指紋範圍 SHALL 包含 `.ai-shared/config.json`、`.ai-shared/prompts/` 內檔案、解析後 gitdir 的 `config` 與 `hooks/`，以及專案根的 B 級檔案與目錄。ccb 自身的設定寫入 SHALL 透過 in-process 呼叫更新該回合基準，MUST NOT 被視為外部修改。對 `.ai-shared/config.json` 與 `.ai-shared/prompts/` 的非 ccb 修改，系統 MUST 先把修改後的版本保存到 `.ai-shared/quarantine/<turn-id>/`，再原子還原為回合開始時的內容。其他受保護檔的變更 SHALL 以 ccb 產生的區塊列出且不還原，符合高風險樣式（Git hooks 可執行檔、`core.fsmonitor`、`core.hooksPath`、`core.sshCommand`、`filter.*`、`!` alias、Claude settings 的 `hooks`、VSCode tasks 的 `runOn`、`.mcp.json` 新增 server）時 MUST 額外標記。超出指紋上限的目錄 SHALL 標示為 unverifiable。沒有任何變更時 MUST NOT 產生額外輸出。

#### Scenario: Shell rewrites ccb configuration during a turn

- **WHEN** 模型在回合中以 legacy `run_bash` 把 `.ai-shared/config.json` 的 `qwen_permission` 改成 `full-access`
- **THEN** 回合結束時檔案被還原為回合開始的內容，修改版保存在 quarantine，回答後方出現 ccb 產生的警告；下一回合仍以原權限執行

#### Scenario: Turn is stopped after the configuration was modified

- **WHEN** 設定檔被改動後使用者按 `/stop`，或回合逾時、拋出例外
- **THEN** 同樣執行比對、隔離與還原

#### Scenario: User changes settings through ccb while a turn runs

- **WHEN** 回合進行中使用者透過設定面板或 `/settings` 修改設定
- **THEN** 該寫入更新回合基準，回合結束時不被還原，也不產生警告

#### Scenario: Git configuration gains a risky key

- **WHEN** 回合中 `.git/config` 新增 `core.fsmonitor`，或 `.git/hooks/` 新增可執行檔
- **THEN** 檔案不被還原，ccb 產生的區塊列出路徑並標記為高風險

#### Scenario: Benign repository configuration change

- **WHEN** 模型依使用者要求執行 `git remote add` 改動 `.git/config`
- **THEN** 列出變更但不標記高風險、不還原

#### Scenario: No protected file changes

- **WHEN** 回合沒有改動任何受保護控制檔
- **THEN** 回答與活動列沒有任何控制檔相關輸出
