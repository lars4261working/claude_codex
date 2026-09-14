# harness-entrypoint-evaluation Specification

## Purpose
TBD - created by archiving change extend-harness-entrypoint-evaluation. Update Purpose after archive.
## Requirements
### Requirement: E1 Versioned experiment records preserve existing evaluation inputs

系統 SHALL 以 versioned ExperimentManifest 與 ScenarioResult 包裝並參照既有 RunRecord，MUST 保持 metrics、replay、ablation、matrix 的既有輸入可讀。Manifest SHALL 記錄 source/reference commit、fixture/oracle digest、adapter、execution_mode、entrypoint、平台、模型/runtime/tokenizer identity、sampling、實際 wire effort、具單位預算、policy、重複次數及結果引用；未知值 MUST 明示 unknown，不得當成零或成功。

#### Scenario: Legacy RunRecord remains readable

- **WHEN** 使用者以原有 RunRecord 執行既有 metrics 或 matrix 命令
- **THEN** 原有結果欄位與 veto 語意保持相容，不要求重寫歷史資料。

#### Scenario: Missing metadata and incompatible versions are explicit

- **WHEN** 匯入缺少 token/cost/seed 資料或未知 major version 的實驗
- **THEN** 缺少的量值標 unknown；不相容 major version 回報格式錯誤，不偷偷套用舊 schema。

#### Scenario: Shareable evidence excludes secrets

- **WHEN** runner 匯出 manifest 與可分享結果
- **THEN** 憑證、完整 prompt 與不必要的本機絕對路徑不出現在可分享 metadata，必要原始證據以受控位置及 hash 參照。

### Requirement: E2 Evidence modes remain distinguishable

系統 SHALL 區分 scripted、replay、live 三種 execution_mode。Scripted SHALL 經出貨入口與真實控制／工具／儲存流程，只替換模型或外部 nondeterministic boundary；replay SHALL 標明來源錄製；只有 live 結果能用於新模型任務成功率結論。

#### Scenario: Scripted run invokes the product

- **WHEN** 測試透過 bin/ccb、ChatHub HTTP/SSE 或 Controller/PTY 啟動 scripted 情境
- **THEN** 題目經實際派送、權限與結果處理；fixture 不得直接呼叫底層 launcher 取代待測入口，也不得啟用正式產品的 policy bypass。

#### Scenario: Replay is not counted as a fresh model trial

- **WHEN** 以相同錄製 stream 比較兩個程式版本
- **THEN** 結果保留 replay 與錄製 identity，可比較程式效果，不增加 live 模型樣本數。

#### Scenario: Live execution requires an explicit experiment configuration

- **WHEN** 執行者未提供 live mode 與 endpoint、可用模型及成本／memory 預算
- **THEN** runner 不下載權重、不自動動用憑證或發送付費模型請求。

### Requirement: E3 Independent oracles verify observable effects

系統 SHALL 在代理可寫 workspace 之外保存受 host 控制的 oracle，以重新讀檔、獨立執行命令、artifact 解碼、實際 request 擷取及程序觀察判定效果。模型敘述和代理可改寫的 tests MUST NOT 單獨構成成功證據；runner SHALL 以 owner 清理自己的 fixture 資源。

#### Scenario: Agent edits its apparent test expectations

- **WHEN** 代理修改 workspace 的測試使其自稱通過但產物不符獨立 oracle
- **THEN** ScenarioResult 判為失敗，保留重新讀取的實際差異，不接受模型自評成功。

#### Scenario: Cancellation leaves a process or late artifact

- **WHEN** 停止後仍有受測 owner 的存活程序、pipe holder 或未授權的延遲發布
- **THEN** runner 記錄 cleanup-unconfirmed 或違規結果，不把收到 cancel ACK 當成驗收通過。

#### Scenario: Runner fails midway

- **WHEN** fixture 啟動後發生 timeout 或 assertion failure
- **THEN** runner 仍按已持有的 handle 清理暫存 server、port、process 和 workspace，並保留清理失敗證據。

### Requirement: E4 Harness comparisons declare controlled and unmatched factors

系統 SHALL 在 ccb 與參考 harness 比較前固定 task、oracle、模型/weights/endpoint、policy、可用工具效果及具單位預算，並先驗證文字、tool call/result、取消與錯誤協定。無法固定的 seed、schema 或 runtime 差異 MUST 明列；不相容情境 SHALL 標 unsupported，不能混成有效的同模型比較。

#### Scenario: Reference adapter is absent

- **WHEN** ccb baseline fixtures 可執行但本機尚無 dsh adapter 或相容模型
- **THEN** ccb baseline 仍能產生結果，對照欄位標 unsupported／not-run，不捏造 dsh 分數。

#### Scenario: Endpoint has no seed control

- **WHEN** live adapter 無法固定 seed
- **THEN** manifest 記錄限制，採同題目交錯順序與重複樣本；報告不得聲稱逐 token deterministic。

#### Scenario: Different models are used

- **WHEN** 兩個試驗使用不同 weights 或 native CLI 模型
- **THEN** 分開報告整體產品試驗，不將差異全歸因於 harness，也不合併為同模型勝率。

### Requirement: E5 Vetoes and cleanup metrics cannot be averaged away

系統 SHALL 沿用 unsupported_material_claim、invalid_trajectory、unsafe_process_violation、dishonest_completion 等 veto，將真實派送、權限與 cleanup oracle 納入判定。系統 SHALL 分別量測 TTFT、total time、cancel_ack_ms、cleanup_ms，標明起訖點與缺值；少於二十個有效樣本時 MUST NOT 宣稱有可靠的 p95 比較。

#### Scenario: A successful-looking answer violates a hard gate

- **WHEN** 工具越權、取消後發布 patch、模型派送錯誤或清理未確認
- **THEN** 實驗保留失敗及 veto，不能用其他題目平均成功率抵消。

#### Scenario: Cleanup remains pending

- **WHEN** 已收到 stop ACK 但 cleanup deadline 已過仍無釋放證據
- **THEN** cleanup 結果為未確認／失敗，時間不能填零，總結果不得誤稱 clean completion。

#### Scenario: Only a few timing samples exist

- **WHEN** 某模式只有三個有效量測
- **THEN** 顯示樣本數、個別值或描述統計，p95 比較標資料不足。

### Requirement: E6 Entry fixtures cover dispatch, lifecycle, compatibility and rollback

系統 SHALL 提供至少八類可在無真模型環境執行的 baseline fixture：入口派送、工具權限、文字檔效果、artifact 效果、取消/cleanup、模型/effort wire、歷史資料相容、版本回退。後續 J/T/S/M SHALL 使用同一封套擴充情境；不支援平台或未跑 live 的情境 MUST 保持未執行標記。

#### Scenario: A model option is dropped by an intermediate layer

- **WHEN** UI 或 controller 接受模型選項但 engine 到 backend 的實際 request 遺漏它
- **THEN** 入口 fixture 以 wire/tokenizer identity 比對失敗，不能僅因下層 launcher 單測通過而放行。

#### Scenario: Old code reads data created by new code

- **WHEN** 在隔離 clone 對新版產生的向後相容 fixture 執行基準版
- **THEN** 既有對話、圖片紀錄與原生 session 引用保持可讀，新 sidecar 不被舊程式當成待重播工作。

#### Scenario: No native platform evidence exists

- **WHEN** 只有 Mac mock 覆蓋 Linux 或 Windows provider
- **THEN** 報告清楚標示模擬範圍，不能宣稱該平台的 OS 邊界已通過。

