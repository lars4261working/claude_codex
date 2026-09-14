# qwen-process-sandbox Specification

## Purpose
TBD - created by archiving change add-qwen-shell-os-sandbox. Update Purpose after archive.
## Requirements
### Requirement: S1 Host-owned sandbox plans report each enforcement axis

系統 SHALL 由 host policy 產生 SandboxRequest、SandboxPlan 與 EnforcementReport。Report SHALL 分別描述 fs_read、fs_write、network、process_visibility、descendant_cleanup 的 full/partial/unavailable/not_requested、要求範圍、provider/version、policy digest 與 gaps；full MUST 只代表已列明且驗證的限制。模型和工具參數 MUST NOT 覆寫 profile、mounts、環境 allowlist 或 wrapper argv。

#### Scenario: Only filesystem restriction is available

- **WHEN** provider 能限制所宣告檔案存取，但無法隔離要求的 network 或 setsid 子程序
- **THEN** 檔案與其他 axes 分別回報，不能以單一 sandbox=true 隱藏缺口。

#### Scenario: Model requests an alternate sandbox profile

- **WHEN** shell 參數或工具描述嘗試注入 sandbox profile、wrapper 或 mounts
- **THEN** host 拒絕該覆寫，執行計畫僅由受信任政策建立。

### Requirement: S2 Required mode fails before spawn without broadening permissions

系統 SHALL 保留初始 legacy 模式，提供明確的 required 模式；required 中任一被要求 axis 未完整可用時 MUST 在 spawn 前拒絕，MUST NOT 自動回退、重跑原命令或擴張權限。既有 workspace permission、per-turn allowlist、network flags、denylist 和 full-access confirmation SHALL 持續生效。
Required SHALL 要求對應 J/T enforce 路徑已驗收且啟用；初始 filesystem policy SHALL 必需 fs_read/fs_write，network=false 時另必需明列 socket 範圍的 network 限制。Process axes 的要求 SHALL 由 host policy 明列，未列為必需仍 MUST 揭露其實際 gaps。

#### Scenario: Sandbox backend is missing or startup fails

- **WHEN** required 找不到 provider、native probe 不通過或 wrapper 無法啟動
- **THEN** 返回 policy-unavailable／sandbox-start-failed，使用者命令沒有在未受限環境再執行一次。

#### Scenario: Sandbox prerequisites are inactive
- **WHEN** required 請求的 producer 尚未啟用 J supervisor 或 T enforce pipeline
- **THEN** admission 回報 misconfigured-dependency，無使用者命令被啟動，其他模式也不被自動改寫。

#### Scenario: Read-only turn tries to execute a shell

- **WHEN** 工作區權限為既有 read-only 且工具需要 NEED_EXEC
- **THEN** 維持拒絕執行，即使 sandbox provider 本身可建立只讀檔案視圖。

#### Scenario: Existing full-access is explicitly authorized

- **WHEN** 依既有流程確認 full-access 並執行命令
- **THEN** 報告明示 bypassed 與實際限制，不能稱為 OS 隔離。

#### Scenario: Web permission is mistaken for shell network permission

- **WHEN** qwen_web_access 開啟但 shell 的 qwen_allow_network 未授權
- **THEN** shell 仍按其獨立 network policy 拒絕或限制，受控 Web 的授權不外溢。

### Requirement: S3 Platform support requires native capability verification

系統 SHALL 保留 macOS Seatbelt 的實測限制，並提供由 host 明確指定的 Podman OCI provider 作完整隔離路線。Mac 的 OCI provider SHALL 使用已存在的本機 Linux VM，Linux SHALL 使用本機 engine；只有在真實 kernel/file/network/process gates 通過後才可宣稱支援。未通過 gate 的原生 bwrap、Landlock fallback 與 Windows SHALL 回報 unavailable。既有 worker 的嚴格 Seatbelt 政策 MUST 保留。

#### Scenario: Generic Mac tests need fork and runtime files

- **WHEN** 在受支援的 macOS 以 required 執行已授權的小型 Python 或 npm 測試
- **THEN** 僅開放所選 image 的已宣告 Linux runtime、workspace copy 與 scratch，合法工作可完成且受保護路徑仍被拒絕；介面明示 Linux ABI，worker 政策不因此放寬。

#### Scenario: Execution copy returns a workspace change

- **WHEN** OCI 命令結束並準備回寫其檔案效果
- **THEN** host 先確認 warden 已清除 namespace 後代、驗證有界 archive 與 baseline／current identities，再以安全的 atomic replace 發布；遇到 concurrent edit、alias 或 protected path 時拒絕發布，取消或 timeout 不發布。

#### Scenario: A detached descendant closes all pipes

- **WHEN** OCI 內子程序 setsid/reparent 並關閉所有傳輸 pipe
- **THEN** container namespace/cgroup 的移除仍回收該子程序；engine 無法確認移除時 Job 保持 cleanup_failed，不以 client 程序退出代替證據。

#### Scenario: Linux binary exists but namespaces are disabled

- **WHEN** 系統找到 bwrap 但核心或宿主政策拒絕必要的 namespace
- **THEN** provider 回報 unavailable，不把執行檔存在視為 enforcement 成功。

#### Scenario: Unsupported platform receives required request

- **WHEN** Windows 或尚未通過 native gate 的平台收到 required 執行
- **THEN** 在 spawn 前回報不可用，不自動安裝新 backend，也不根據 mock 結果標 full。

### Requirement: S4 File aliases and inherited descriptors are part of the boundary

系統 SHALL 對 workspace、runtime roots、scratch、protected paths 及外置 gitdir 建立明確讀寫政策，並驗證 symlink、hardlink、rename、繼承 descriptor 與路徑變動造成的 alias。對無法安全處理的 multi-link 可寫檔、不明 root 或未涵蓋 race SHALL 回報 partial 並拒絕需要該完整 axis 的請求；MUST NOT 以字串黑名單或單次前置掃描宣稱完整隔離。

#### Scenario: Workspace alias points outside the writable root

- **WHEN** 命令透過 symlink、hardlink 或 rename 嘗試改寫未授權檔案或 git 管理資料
- **THEN** 外部 oracle 確認內容未變；若 provider 無法保證該場景，report 為 partial 且 required 拒絕啟動。

#### Scenario: An inherited descriptor grants access outside policy

- **WHEN** 父程序有指向未授權檔案或 socket 的開啟 handle
- **THEN** 非必要 handle 在 spawn 前關閉；不能關閉或隔離者明列缺口並拒絕需要該限制的請求。

#### Scenario: A validated path changes before execution

- **WHEN** workspace、protected root 或 executable identity 在 probe 與 spawn 間改變
- **THEN** 重新驗證或拒絕；若平台不能涵蓋被宣告威脅範圍，不能沿用先前 full 報告。

### Requirement: S5 Network and descendant cleanup guarantees are explicit

系統 SHALL 分別驗證所要求的 TCP、UDP、Unix socket、process visibility 及 descendant cleanup 範圍。Job supervisor SHALL 持有 wrapper 和資源租約直到清理證據齊備；root exit、TERM ACK 或 PGID 消失 MUST NOT 單獨證明脫離群組的後代已回收。

#### Scenario: A descendant creates a session or holds a pipe

- **WHEN** 被執行程式使用 setsid/reparent、忽略 TERM 或保留 stdout/stderr pipe
- **THEN** 原生 fixture 驗證 backend 的宣告；無法回收或界定者回報 gap/cleanup-unconfirmed，不能宣告 clean terminal。

#### Scenario: Network is denied by policy

- **WHEN** required request 要求所列 TCP、UDP 與 Unix socket 存取受限
- **THEN** 各類 probe 被 policy 阻止；任何類型未受限制就精確標示 partial，不以單一 HTTP 失敗代替全部證據。

#### Scenario: Restart encounters an old process identifier

- **WHEN** journal 留有上個 runtime 的 PID 或 PGID
- **THEN** 不根據裸 PID 終止可能已重用的程序，狀態交由 Job interrupted/unknown 契約處理。

### Requirement: S6 Environment, errors and rollout preserve ownership

系統 SHALL 使用 host 定義的最小環境與 job-owned scratch/cache，不修改 host 原環境或原生 CLI 設定。系統 SHALL 區分 policy 拒絕、sandbox 啟動失敗、command nonzero 與 cleanup 未確認；模式變更 SHALL 只影響之後的新呼叫，已啟動工作仍持有原清理責任。

#### Scenario: A package command wants an external cache

- **WHEN** 合法命令預設想寫使用者目錄外部 cache
- **THEN** 使用已定義的 scratch/cache 設定或回報範圍限制，不自動將整個家目錄設為可寫。

#### Scenario: Command exits nonzero inside a healthy sandbox

- **WHEN** wrapper 正常啟動而測試命令回傳非零 exit code
- **THEN** 結果保留 command-failed 與原 exit code，不誤報 sandbox-unavailable。

#### Scenario: Operator rolls back while work is active

- **WHEN** 使用者明確選擇下一次啟動使用 legacy
- **THEN** 現有 sandbox job 完成或取消並清理後才卸載 provider；命令不被移至未受限環境重跑。

