## Why

目前 evaluator 能回放控制面決策與聚合 RunRecord，但缺少一個固定、從真正 ccb 入口出發並獨立查驗檔案與行程效果的共同實驗規格。先建立這個基線，才能判斷後續 Job、工具、sandbox 與模型能力調整有沒有改善，也避免把 fake model 的測試結果誤稱為模型能力提升。

## What Changes

- 擴充既有 scripts/evaluate_qwen_control_plane.py，加入入口情境、版本化 manifest、效果 oracle 及可選外部 harness adapter，沿用現有 metrics/replay/ablation/matrix。
- 分開標示 scripted integration、recorded replay、live model；live 預設不執行，兩套框架必須先通過同一 MLX endpoint 的協定驗收。
- 固定至少八類任務與取消／權限故障情境，記錄完成、錯誤成功宣告、取消 ACK／清理延遲、殘留資源、token、時間及實際模型參數。
- 回歸只替換模型／網路等昂貴邊界，保留真正 CLI、controller、engine、tool pipeline 與 artifact persistence。
- 記錄缺少的資料及跳過原因，不把未知值記成零或成功。

## Capabilities

### New Capabilities

- harness-entrypoint-evaluation: 真實入口、外部效果驗證、跨 harness 可比性及版本化實驗證據。

### Modified Capabilities

無；qwen-agent-evaluation 現有指標與 CLI 子命令保持相容，新規格增加實驗層契約。

## Impact

- 主要修改 evaluation.py、評估 CLI、test fixtures 與 docs/benchmarks；不引入第二套 evaluator。
- 第一批只接目前 ccb 舊路徑，因此能先於其他四個 change 交付；新功能 fixture 在各自 change 加入，不形成循環依賴。
- deepseek-harness 以獨立外部程序／SDK adapter 接入，不內嵌其 Node runtime，也不更換 ccb 的 Claude/Codex 原生交接。
- 新測試和實驗資料使用明確暫存 workspace；不寫使用者 .ai-shared、不載入模型權重、不自動使用真憑證。
- 研究、基準版本及分階段 gate 見 ../../../docs/plans/harness-evolution-20260906/README.md。
