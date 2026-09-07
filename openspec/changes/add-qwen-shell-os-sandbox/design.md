## Context

依據 [研究 R3](../../../docs/plans/harness-evolution-20260906/research.md)。本機只有 Mac 原生驗證條件；worker Seatbelt 經既有測試，但 general shell 允許 fork/exec，所需 policy 不同。OS sandbox 和 J 的程序監督是不同責任。

## Goals / Non-Goals

**Goals:** 所請求限制由 OS 套用，能力缺失明示；required 失敗不擴權；公開實際 enforcement。
**Non-Goals:** 本輪提供 Windows、讓所有第三方 MCP/CLI 自動入箱、聲稱全系統安全稽核、限制已獲 full-access 的 native CLI、讓 file confinement 自動代表 network isolation。

## Decisions

### 2026-09-07：完整模式使用 OCI execution copy

新增 host 指定的 `qwen_sandbox_provider=podman`，與既有 native provider 並存。Mac 使用已安裝且正在執行的本機 Podman Linux VM；Linux 使用本機 Podman engine。產品不自動啟動 VM、下載 image、更新 bubblewrap 或變更使用者 connection。既有 Seatbelt/direct-workspace 仍只回報 partial；這不是將它升格為 full。現有 VM 的 bubblewrap 0.11.0 未含上游 0.12.0 的安全修補，不拿它作新 release 證據。

OCI image 先解析成固定 sha256 identity；命令在 image 的 Linux ABI 執行，PATH/runtime 來源明示，不能宣稱是 Mac 原生 Python/MLX。以目前可用 Python/npm image 作驗收。guest 具有私有 PID/IPC/network namespace、read-only root、drop-all capabilities、no-new-privileges、固定 seccomp、pids/memory/tmpfs 上限。network=false 在既有 seccomp allowlist 移除 socket/socketpair，阻止各 address family；true 仍不提供 host network 或 engine socket。

**檔案副本與發布：** host 以有界 no-follow snapshot 複製一般檔案，排除 protected roots、外置 gitdir 及其 canonical aliases，拒絕 multi-link、symlink、special files 和不穩定來源。guest workspace 使用私有 tmpfs，沒有 host rw bind 或原 workspace/read roots 的 inode；即使原目錄競態換入 hardlink，也不會成為 guest 的寫入目標。唯讀 extra roots 另作驗證副本，不容 guest 回寫。command 結束後由 image 內不可改寫、root PID 1 的 warden 清除私有 namespace 後代，以 root-only receipt 確認，再由固定 exporter 擷取有界 archive；host 自行檢查 entry path/type/size/duplicates，不直接 extractall。取消／timeout 不發布。正常 nonzero exit 可以保留已完成且驗證的檔案效果，並保留原 exit code。

發布先比對 baseline、當前檔案與 ancestor identities，拒絕 concurrent edit／protected path／symlink/hardlink，採 host-only staging 和 atomic replace，不直接寫入原 inode；不允許 guest 指定發布根或修改 host runtime。原 root 或 ancestor 被換掉時回報 publication-conflict；已準備結果保留為診斷。威脅範圍包含 workspace 中的敵對 alias；host 自身、engine、kernel 及 host-only staging 仍是信任基礎，不宣稱能防禦同 UID 攻擊者任意改寫 harness 程式／私有管理狀態。

**生命週期：** 在 container 建立前先把含隨機 owner label 的 container lease 掛到 Job。所有 engine control process、copy stream 和 cleanup callback 都屬於該 lease，每步有 deadline。tmpfs 的 engine archive 未含執行中的內容，因此採 image 內不可變的 PID 1 warden：命令先降為 uid 65532 並查核 effective/permitted/ambient capabilities 全空；warden 的最小 control capabilities 只用於 seed、降權、讀取結果與回收。命令結束時由 host signal 觸發 namespace kill(-1)/waitpid，所有命令後代釋放後才由固定 root exporter 讀取 archive；agent 無法寫 root-only receipt 或對 root warden 發訊號。取消 ACK 不等於 completion，只有已驗證的 container identity 移除、namespace descendants 消失、client pipes/threads 與 scratch 都釋放後才能 terminal。移除失败保留 cleanup_failed，可重試 cleanup，不重播原命令。

Mac host＋Linux VM 與 Linux guest 上的驗收各記錄真實平台；不把容器的 Linux runtime 稱為 Mac ABI。Windows 及未驗證原生 bwrap 保持 unavailable。此設計替代本案未通過的 direct-workspace release 路線，保留其失敗證據與相容模式。

### S1：以能力報告而不是布林值表示支援

SandboxRequest 只由 host policy 建立：mode、canonical workspace、read roots、runtime roots、protected paths、scratch lease、network policy、process policy、fixed argv、explicit environment、owner。
SandboxPlan 包含 wrapper argv、policy_digest、backend/version、requirements、EnforcementReport、cleanup ownership。工具／模型只能提供命令，不能提供 raw sandbox profile、mounts 或 argv override。

Report 對 fs_read、fs_write、network、process_visibility、descendant_cleanup 各有 full/partial/unavailable/not_requested 和 gaps。full 僅對列明的承諾及可支援環境，不能解讀為通過安全稽核。PGID supervisor 的回收範圍與 OS file policy 的 strength 分開。

### S2：政策的交集，沒有自動 fallback

qwen_process_sandbox=legacy|required，初始 legacy。legacy 明示只有既有規則；required 必須對該請求要求的 axes 完整，否則在 spawn 前拒絕。
required 同時要求對應 J supervisor 與 T pipeline 使用已驗收的 enforce 路徑；缺依賴回報 misconfigured-dependency，不默默啟用其他模式。初始 filesystem policy 必需 fs_read/fs_write；network=false 時必需所宣告 socket 範圍的 network 限制。process_visibility 與 descendant_cleanup 另列，只有更嚴的 host policy 明確要求時才列為 admission 必需軸；其餘情況仍必須揭露 gap，不能把文件隔離宣稱成完整程序樹隔離。
Workspace permissions、qwen_allow_network、qwen_web_access、denylist 與 per-turn tool allowlist 繼續生效；read-only 現在不允許 NEED_EXEC，這一案不因 sandbox 能接受 read-only argv 就放行 shell。
full-access 保留既有 explicit confirmation 邏輯，回報 bypassed，不偽裝 OS 隔離。找不到 backend、exec 被拒或 backend 出錯不能原命令再跑一次。

網路能力分開：shell 的 false 要求 backend 阻止所宣告的 TCP/UDP/Unix socket 範圍，true 只拿回已授權網路；qwen_web_access 並不替 shell 放行。受控 Web 工具在 host 端仍有自己的限制。

### S3：Mac 先驗證，Linux 用明確 bwrap 方案

Mac：固定 /usr/bin/sandbox-exec，policy 字串只由 validated canonical paths 產生；runtime tree 細列，workspace/scratch 可寫、extra roots 只讀、protected git/admin/runtime state 不可寫；generic tests 的 fork/exec 必須以真正 Python/npm fixture 驗證。
禁止把 worker 的 deny-fork/known-Python-only profile 放寬後給 worker 重用；worker 繼續使用原嚴格方案直到專門等價測試通過。

Linux：固定可信 bwrap 執行檔，驗證實際 unprivileged namespace 可用性；建立隔離 root，只 bind 宣告的 runtime/readonly roots、workspace rw 與私有 scratch，再配置 PID namespace、close inherited descriptors、新 session；不能把整個 host / 以 read-only mount 後宣稱限制了檔案讀取。network=false 使用隔離 network namespace，另驗 filesystem Unix sockets；缺 bwrap 或 namespaces 被政策禁止就 unavailable。
Landlock 自動 fallback 不在第一版；API/ABI、權限缺項與 native helper 支援須另案驗證。Windows 同樣 unavailable，不能在 Mac mock 通過後標 supported。

### S4：檔案 alias 與程序逃逸是 release gate

required 上線前需用外部 oracle 驗證 symlink、hardlink、rename、外置 gitdir、繼承 fd 和可寫 runtime alias；不是只測字面 /tmp 外的 path。至少對 pre-existing multi-link 可寫檔和無法解析的 workspace 安全拒絕。若 native policy 仍不能兌現宣告（例如 alias race），該 axis 為 partial，該請求拒絕；替代方案是隔離 execution copy+驗證發布，需先補設計，不能偷偷標 full。

Process cleanup 必須測 root 正常退出／TERM、孫程序忽略 TERM、pipe holder、setsid、reparent。PGID 不涵蓋的 case 若不能由 backend 界定／回收，報告 gaps。不能靠掃全機 PID 並 kill 來補保證，也不接受裸 PID 在重啟後作終止授權。

### S5：環境、錯誤與租約

子程序環境以明確 allowlist 建構，保留所需 PATH/locale 與 CCB_AGENT，runtime/cache 使用 job-owned scratch；任何額外環境授權須來自使用者既有配置，不從模型或 MCP description 取值。host 自己的環境及 native CLI 設定不被重寫。
provider probe 使用小型暫存 fixture，結果按 backend/OS/policy version 快取；必需場景改變就失效。每個真正請求重新驗 root/permissions 與 executable identity，不能依多日前「曾有 sandbox-exec」直接放行。

錯誤結構含 denied-before-spawn、policy-unavailable、policy-partial、sandbox-start-failed、command-failed、cleanup-unconfirmed；工具區分 command nonzero 與 sandbox 無法起動。J supervisor 保留所有 resource lease 到 cleanup confirmed，不因 wrapper 先退出就宣告成功。

## Risks / Trade-offs

- [Seatbelt 政策與平台演進] → probe+native fixtures+版本鎖定；不支援就 required 拒絕。
- [一般套件工具想寫外部 cache] → 合法 scratch 配置，拒絕說明精確路徑範圍；不自動把整個使用者目錄開成可寫。
- [hardlink/alias] → explicit gate 和 partial，不把安全前置掃描當成對敵對並行程序的萬全保證。
- [Linux 缺 native host] → 交付 adapter 可留 experimental/unavailable，Linux 啟用任務保持未完成。
- [讀網路/credentials 不同於 file write] → 分軸報告、最小環境、不擴大 qwen_web_access。
- [過度隔離破壞既有 worker] → worker policy 獨立，保留現有 escape tests。

## Migration Plan

S1 先做不執行使用者命令的 native policy probes；S2 接 J/T shell/tests，預設 legacy；S3 Mac required canary；S4 Linux 原生 gates 後才允許 Linux required。
切回 legacy 是使用者明確的政策降級，只作用於新的 call；已啟動的 sandbox process 仍用原 wrapper 到清理完成。先 drain 再回退程式碼，不把正在執行的命令改成未受限重跑。新 diagnostics 不改舊 checkpoint，詳見 rollback.md。

## Open Questions

O-S1：最小 Mac runtime roots；O-S2：alias/daemon/fd 真正限制；O-S3：Linux user namespaces。都是對應實作階段的必需 spike／gate，未驗證時不宣稱完成。

### 2026-09-06 原生 gate 結果

O-S2 已重現 direct-workspace 硬連結競態：即使初始 st_nlink=1 且 sandbox
禁止自身 file-link，同 UID 外部程序仍可換入硬連結，使命令改寫外部 inode。
因此 Mac fs_read/fs_write 保持 partial，required 不予 admission；未採用
execution-copy 替代設計。共用 plans、J scratch ownership、T/CLI/HTTP
拒絕與回退已實作。完整 npm/socket/process gates 與 Linux native release
維持未完成。詳見 docs/PROCESS_SANDBOX.md 及 docs/benchmarks/process-sandbox-v1。
