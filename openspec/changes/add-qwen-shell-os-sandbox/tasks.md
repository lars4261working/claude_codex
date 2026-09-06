## 1. S1 政策契約與 Mac 研究 gate

- [ ] 1.1 確認 J supervisor、T 固定 policy 邊界與 E 外部 oracle 可用，從目前 Mac/worker policy 建立可重跑的 native probe 計畫。（S1/S3）
- [ ] 1.2 定義 SandboxRequest/Plan/EnforcementReport、分軸狀態與錯誤 enum；列明 threat scope、protected paths 與 required axes，不把 full 當安全稽核。（S1）
- [ ] 1.3 完成 O-S1：逐項驗證 generic Python/npm 的最低 runtime roots、fork/exec、cache 與 scratch 政策；保留 worker 嚴格 profile。（S3/S6）
- [ ] 1.4 完成 O-S2 檔案部分：測 direct path、symlink、hardlink、rename、外置 gitdir、可寫 runtime alias 與競態；保存外部 oracle 結果。（S4）
- [ ] 1.5 完成 O-S2 程序／網路部分：測 descriptors、setsid/reparent、pipe holder、TCP/UDP/Unix socket 範圍，列出真實 gaps。（S4/S5）
- [ ] 1.6 對未能保證的 axis 明列 partial/unavailable；若採隔離 execution copy 等替代方案，先補 design/spec/tasks 再實作，不略過 release gate。（S1/S4）

## 2. Mac provider 與 shell/tests 整合

- [ ] 2.1 新增共用 provider protocol、可驗證 policy digest 與 executable/runtime identity，模型參數不能注入 wrapper/profile。（S1）
- [ ] 2.2 實作 Mac Seatbelt provider 與按 OS/backend/policy version 失效的 probe cache；每次 request 重新驗 roots/permissions。（S3/S4）
- [ ] 2.3 實作 host-owned env allowlist 與 Job scratch/cache lease，關閉不必要 inherited handles；不修改 host/native CLI 環境。（S4/S6）
- [ ] 2.4 在 parent run_bash 接 legacy|required，保持初始 legacy；驗證 J/T enforce 依賴與必需 axes，未滿足時 pre-spawn fail。（S2）
- [ ] 2.5 在 parent run_tests 使用同一 SandboxPlan + J supervisor，保留測試 exit 和 sandbox startup failure 的區別。（S2/S6）
- [ ] 2.6 保留 read-only NEED_EXEC 拒絕、network/Web 獨立權限、denylist 和 explicit full-access；回報 bypassed 而非 full。（S2）
- [ ] 2.7 接可見的 enforcement diagnostics 與拒絕原因，使用者可看見平台與缺失 axis；wrapper 失敗不在 host 重跑命令。（S1/S2）

## 3. Mac 原生負向與真入口驗收

- [ ] 3.1 以外部 fixture 驗證合法 workspace/scratch 寫入及受保護檔案不變，覆蓋 alias 和 descriptor 場景；無法支援的請求確實被拒。（S4）
- [ ] 3.2 驗證 root 先退出、忽略 TERM、孫程序持 pipe、setsid/reparent 的 CleanupReport 與 Job settlement，未回收不能假 terminal。（S5）
- [ ] 3.3 驗證要求的 TCP/UDP/Unix socket 與 process visibility 場景，逐 axis 記錄證據，不以一個 HTTP probe 替代網路證明。（S5）
- [ ] 3.4 注入 provider 缺席、policy syntax error、exec denied、command nonzero、cleanup timeout；檢查無 fallback、無雙跑、無權限擴張。（S2/S6）
- [ ] 3.5 經真 CLI/HTTP/TUI 入口執行 required 與 legacy fixture，確認 UI 設定送到實際 wrapper argv 與 policy。（S1/S2）
- [ ] 3.6 重跑現有 worker escape tests，確認 general shell 政策未反向放寬 worker。（S3）

## 4. Linux lane：原生證據齊備才啟用

- [ ] 4.1 實作 bwrap provider 的固定 executable、namespace/mount/pid/network/session 方案；缺 binary 或 namespace 時 unavailable，不自動下載。（S3）
- [ ] 4.2 在原生 Linux host 完成 O-S3 和全部 file/network/descriptor/process gates；缺原生主機時此 task 保持未完成。（S3–S5）
- [ ] 4.3 以同一真入口 fixture 驗證 Linux required、合法執行及失敗不回退；驗證前維持 experimental/unavailable，不拿 Mac mock 代替。（S2/S3）
- [ ] 4.4 驗證 Windows、Landlock 與其他未提供 provider 的 unavailable 分支，文件明示首版支援矩陣；不宣稱有原生隔離能力。（S3）

## 5. 回退與發布條件

- [ ] 5.1 演練停止接新 call、原 sandbox job drain、顯式切 legacy 後才卸載 provider；已有工作不被無隔離重跑。（S6）
- [ ] 5.2 更新架構與 shell 操作文件，提供 requirements/report 範例、provider 不可用處置和實際網路範圍。
- [ ] 5.3 執行各平台可用的相關測試、既有全套與 openspec strict validation；原生證據缺口保持未執行標記。
- [ ] 5.4 保存 Mac 與 Linux 各自的 gate 結果及 checkpoint；預設改為 required 需獨立決策與相容證據，不在本案默默啟用。
