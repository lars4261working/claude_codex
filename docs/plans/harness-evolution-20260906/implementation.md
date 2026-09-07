# Harness 實作交付紀錄

2026-09-07 更新：S 已加入明示 Podman/Linux execution-copy provider，Mac client
與 Linux VM 內原生 runner 各通過 19 項 gate；E 完成 pinned dsh 的協定、重播與
24 次真模型比較。最新結果見 [shell 驗收](../../benchmarks/process-sandbox-oci-v1/README.md)
及 [live 比較](../../benchmarks/harness-live-v1/README.md)。S 32/32、E 26/26 tasks 已驗收；
完整回歸 1315 項、1311 passed、4 skipped，獨立 bundle 還原亦通過。下方 2026-09-06 表格是
前一階段的歷史狀態；先前失敗與未執行紀錄保留。

日期：2026-09-06。使用者在規劃後已授權開始實作。本機隔離分支為
`impl/harness-evolution-20260906`；驗收後以 fast-forward 整合主專案，未推送遠端。

| Change | 可用範圍與驗收 | 尚未完成 |
|---|---|---|
| J 統一 Job | 30/30 tasks；生圖、shell/tests、worker、MCP、取消、清理、工作中心與診斷 | 原生 CLI 內部工作仍由各 CLI 管理 |
| T 工具擴充 | 22/22；固定 registry snapshot、受信任 lifecycle hooks、核心權限與 cleanup | 外部 marketplace／任意不受信任 Python 外掛不在本案 |
| M 模型能力 | 25/25；模型/runtime/resource/profile、真派送、effort catalog、回合凍結、五 variant 重設 | 真模型品質、雲端未知能力與新 RAM 上限沒有補造 |
| S OS sandbox | 16/27；共用 policy/report、required admission、Job 清理與回退 | macOS hardlink race 未解；Linux/Windows 原生 release gate 未跑，因此 required 維持拒絕不完整策略 |
| E 真入口驗收 | 20/26；12 情境、PTY/DOM、共同 manifest/oracle/metrics、S/M 補充回退 | 外部 dsh adapter/protocol/replay/live 比較與完整結案仍待後續 |

Qwen Skills 與 LSP 保留在下一階段路線，這次沒有宣稱已實作。

## 如何使用

```sh
ccb chat --job-runtime enforce --tool-registry enforce --model-capabilities enforce
# 終端介面使用相同開關
ccb tui --job-runtime enforce --tool-registry enforce --model-capabilities enforce
```

所有新模式預設仍為 legacy；上列參數只作用於新啟動的服務，不改專案或 native CLI
設定。已在跑的 ccb 程序需先完成／取消現有工作並正常退出，再重啟才能載入新版。
不要把 `--process-sandbox required` 當成已完成的 OS 隔離；目前它會在必要限制不足時
回報原因並拒絕命令，也不會靜默改用一般 shell。

細節：[Job](../../JOB_RUNTIME.md)、[工具擴充](../../TOOL_EXTENSIONS.md)、
[模型能力](../../MODEL_CAPABILITIES.md)、[程序隔離](../../PROCESS_SANDBOX.md)。

## 證據

- M2 production source 的完整回歸為 1285 tests，1281 passed、4 skipped，216.187 秒。
  log SHA-256：`d5ff4018225efb123bbf8b61a2d2c25e9af73fbe50a993009b7f02e1f157b13f`。
  4 skips 需要缺席的 Pillow／Qwen-mflux 外部環境。
- [E v4](../../benchmarks/harness-entrypoints-v4/README.md)：同一 corpus 在基準為
  10 passed/2 known_gap，候選 observe/enforce 各 12 passed。舊結果未覆寫。
- [M](../../benchmarks/model-capabilities-v1/README.md)：五 variant、實際 HTTP/argv、
  tokenizer/template、原生 resume、觀測不雙送、設定切換與舊版回讀；瀏覽器桌面／375px
  及草稿保留已查核。所有模型端都是 scripted fixture，live model_trials=0。
- [S](../../benchmarks/process-sandbox-v1/README.md)：原生 hardlink race 失敗證據已保留；
  required 的 11 項真入口拒絕／回退檢查通過，不能以此推論 OS sandbox 已可 release。
- 五案各自通過 `openspec validate <change> --strict`。全專案驗證另有既存
  `add-artifact-import` 缺少 SHALL/MUST 的規格問題；本輪沒有改 unrelated change 來掩蓋它。

## 保存版本

| Tag | 保留內容 |
|---|---|
| `baseline/pre-harness-evolution-20260906` | 原始 36871664388b3f57bbbe067ef42a4cbf0ddbed23；已從 bundle 獨立還原 |
| `checkpoint/harness-e-foundation-20260906` | E 基礎入口與原格式相容 |
| `checkpoint/harness-j2-20260906`、`checkpoint/harness-j-complete-20260906` | Job 分段驗收 |
| `checkpoint/harness-t1-20260906`、`checkpoint/harness-t-complete-20260906` | 工具拆分與 lifecycle 驗收 |
| `checkpoint/harness-s-foundation-20260906` | S fail-closed 基礎與未通過的原生證據 |
| `checkpoint/harness-m1-20260906` | profile 資料與舊 wire 基線 |
| `checkpoint/harness-m2-20260906` | M 真派送／UI 與 E v4 整合驗收 |

階段完整歷史 bundle 位於 `/Users/lars/Desktop/LLM類/claude_codex-backups`；實作完成後
的 receipt 記錄固定 commit、bundle hash 與本機整合結果。Git 備份不包含使用者權重、
憑證或未追蹤 runtime 資料。先排空 Job 再切 legacy／舊 checkout，操作見
[回退手冊](rollback.md)。沒有對真實 `.ai-shared`、native config/session 或模型權重做遷移。
