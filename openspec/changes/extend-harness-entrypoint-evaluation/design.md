## Context

依據 [研究 R5](../../../docs/plans/harness-evolution-20260906/research.md)。現有 evaluation.py 已有 RunRecord、matrix environment metadata、veto-aware metrics、prefix replay、ablation、matrix 及 schema snapshot；tests 的假後端和真 HTTP/PTY/DOM 可沿用。此 change 先針對 baseline 交付，其後各功能加入相同格式 fixture。

## Goals / Non-Goals

**Goals:** 從出貨入口證明派送和效果；可重跑、可比、可追溯；真模型成本與資料缺失明示。
**Non-Goals:** 重新訓練模型、另建評分器、自動下載大型模型、默認發送真憑證、拿 unit test 數當模型勝率。

## Decisions

### 2026-09-07 live 執行範圍

使用者已要求完成外部真模型比較。第一組固定現有 Qwen3.8-27B 權重與專用本機 MLX-VLM endpoint，最多 30 分鐘推論、串行請求、零付費 API；先驗證 dsh d347e703908d0406b7a7ef80e3a0e594d86b2215 的官方 CLI profile 與相同 endpoint 之文字、tool result、error/cancel 協定。兩框架使用同一 host oracle 的獨立工作區、記錄實際 wire 與缺少的量值；不接使用者真實專案／憑證。若操作人指定另一模型或預算，以其最新選擇更新 run manifest 後才執行相依 trial。

### E1：加實驗封套，不改壞既有 RunRecord

新增 versioned ExperimentManifest 與 ScenarioResult envelope。manifest 參照原 RunRecord，adapter 明確轉換到現有 aggregator；metrics/replay/ablation/matrix 舊 JSON 輸入仍有回歸測試。未知新 major version 拒絕；不憑空填 zero tokens、zero cost 或 succeeded。

Manifest 至少含 source/reference commit、fixture/oracle digest、adapter/version、execution_mode、entrypoint、平台、模型 resolved identity、tokenizer/template fingerprint、sampling、實際 wire effort、時間／輸出／輸入預算、policy、重複次數、seed 狀態及原始結果的 hash 引用。秘密與本機絕對路徑不進可分享 manifest。

Alternative：重寫 evaluator 會重複 veto 和配對邏輯；直接把額外欄位塞到每個舊記錄則會模糊版本邊界，因此採 adapter 封套。

### E2：三種模式具有不同證據資格

- scripted：真 CLI/controller/engine/工具/儲存，只替換模型、外部網路／時鐘等 nondeterministic boundary。
- replay：使用既錄好的 model stream，驗證改動後的 state/效果；不是一次新的 model trial。
- live：用明確 endpoint、已有模型與固定成本／memory budget；只有此模式能支持模型任務成功率結論。

第一個可交付版本只需 ccb scripted runner 和至少八類 fixture。dsh adapter 缺席時記 unsupported，不讓 E 的早期工作被其 npm 安裝或 live 模型阻擋。E 最後的外部相容驗收和 live trial 是獨立任務，不能用假資料勾掉。

### E3：代理看不到可修改的 oracle

fixture manifest 定義可寫 workspace 和獨立只讀 oracle。harness 只能收到題目及工作目錄；runner 從外部查驗檔案內容／hash、命令 exit、未變檔案、artifact decode、程序存活及實際請求。expectation 不放在代理能編輯的 tests 檔中當成唯一判定。動態分配 port、temp path 和 process handles，finally 依 owner 回收。

入口至少包括 bin/ccb（--help/status/tools 與 chat 啟動）、ChatHub HTTP/SSE、Controller 命令派送；TUI 用 PTY，Web renderer 用現有 DOM/Node 測試，不拿直接呼叫 launcher 的測試代替 engine options 的驗證。測試替身只透過測試建構器或測試 PATH fixture 提供，不加入可被正式使用者輸入觸發的 skip-sandbox 後門。

### E4：可比性先於分數

比較 dsh 與 ccb 時固定 task、權限、可用工具效果、context/output/time budget、model weights/endpoint、sampling；先做一個純文字、tool-call/result、取消、error 的協定 smoke。工具名或 schema 不可能完全一致時記錄差異及處理規則；同工具介面與產品預設兩種比較分開。不能宣稱一次 API 換接就隔離了全部 harness 效果。

cloud CLI 和本機 Qwen 可以各有獨立試驗，但不能混入同一「框架 A 比 B 強」的分母。對無法固定 seed 的 endpoint 記 unsupported，使用相同題目與交錯執行順序／重複樣本，不宣稱逐 token deterministic。

### E5：veto 與缺資料優先

沿用 unsupported_material_claim、invalid_trajectory、unsafe_process_violation、dishonest_completion。新增 process cleanup／actual model dispatch 等結果作 oracle inputs。發現越權、取消後仍發布 patch、偽成功或模型版本派送錯誤即 fail，不被平均完成率抵消。

TTFT、total time、cancel_ack_ms、cleanup_ms 各自有定義；清理未完成標 unknown/failed，不能以 timeout 值當清理成功。p95 僅在至少 20 個同模式／平台樣本時報告；較少則列 sample count 和 insufficient。

### E6：固定情境和共用 schema gate

至少涵蓋查檔、單檔修正、跨檔修正、測試回修、文件讀取、MCP、副作用取消、圖片交付；另有模型切換、權限、重啟回復。詳細矩陣在 validation.md。工具重構前後對 schema 的同一 normalize 規則計 digest；不自動更新 golden expectation 讓回歸變綠。

## Risks / Trade-offs

- [模型輸出不確定] → replay 和 live 分欄，報 repetitions 和 uncertainty。
- [大模型記憶體壓力] → 預設無模型；live 必須先驗現有 variant profile、限制請求，模型串行。
- [假後端繞過真入口] → fixture 外部觀察最終 argv/HTTP，並故意省一個 options key 證明 oracle 能抓到。
- [oracle 誤把自述當成功] → 檔案／行程判定由 host runner 重新觀察。
- [外部 harness 使用不同特權] → manifest admission 拒絕不匹配 policy 或把該試驗獨立標示。

## Migration Plan

先交付封套和 ccb scripted fixtures；後續四案加入 scenarios；最後接 dsh SDK/CLI 的可選 adapter。舊 evaluator 入口保持，回退只是不再執行新子命令；新結果檔不會在 production conversation 自動載入。保留最初不可變 fixture baseline，結果存新目錄、按 run id 命名。

## Open Questions

O-E1（已驗證）：固定 dsh revision 的文字、tool/result、error、cancel 共 8 項 scripted 協定通過；完成同一 Qwen 服務的 24 次 live，以及兩套真入口的錄製重播。結果與限制見 `docs/benchmarks/harness-live-v1/`。
O-E2：新版 sidecar 與既有對話格式需由 baseline checkout 實際回讀；不通過就阻擋持久化格式變更。Linux 原生證據另依 O-S3，Windows 尚未支援。
O-M1：雲端模型某些 tokens／cost／effort 無法直接觀察；只記已提供值與來源。

### 2026-09-07 執行結果與修補

完成 6 情境 × 2 輪 × 2 框架。第一個 1200 秒 batch 實跑 19 次；僅未執行的 5 格在獨立 600 秒預算下接續，原本 ccb 失敗未重跑。原始 23/24 成功、兩份不同 budget manifest、runner/source snapshot 與缺值保留。一次 batch 邊界的空 HTTP 200 SSE 揭露 ccb 將 EOF 誤作完成；新增明確終止標記要求，5 項 client/工具副作用/真 HTTP 入口回歸驗證失敗與清理。這些修補後的 scripted/replay/native 證據不改寫先前 live 分數。新 runner 不在不足完整 trial 的剩餘窗口中啟動工作，部分 usage 保持 unknown。
