# tool-lifecycle-registry Specification

## Purpose
TBD - created by archiving change add-tool-lifecycle-registry. Update Purpose after archive.
## Requirements
### Requirement: T1 Scoped immutable registry
registry SHALL 提供來源、版本、schema digest、scope 與 immutable request snapshot，MUST 拒絕同 scope 的名稱碰撞。

#### Scenario: Duplicate registration
- **WHEN** 兩個來源註冊同 scope 同名工具
- **THEN** 第二次註冊失敗且第一次仍完整可用，不部分覆蓋。

#### Scenario: In-flight snapshot
- **WHEN** 設定或來源 catalogue 在 call 執行中改變
- **THEN** 該 call 使用原有 immutable definition，新增 schema 只進後續 safe point。

### Requirement: T2 Separate discovery and execution authority
系統 MUST 區分 discovered、shown_to_model、allowed_to_execute，執行須通過 exact per-turn allowlist、來源 generation、workspace、network 及 runtime capability 交集。

#### Scenario: Guessed tool name
- **WHEN** 模型呼叫可發現但未授權／未注入的工具
- **THEN** 在 handler 前拒絕，不能從 global registry 偷找到執行路徑。

#### Scenario: Revoked source
- **WHEN** 來源在 dispatch 前被撤銷
- **THEN** 新 call 被拒絕，active call 按 policy 取消並完成清理。

#### Scenario: Worker authority
- **WHEN** worker snapshot 建立
- **THEN** 不得繼承 parent-only orchestration、一般 shell 或 MCP 權限。

### Requirement: T3 Monotonic pre-execution policy
pre hooks SHALL 只能 deny 或 abstain，MUST 不改變工具身分、參數、權限、網路或 workspace；不可撤銷核心 denial，dispatch 前須重查停止和來源撤銷。

#### Scenario: Hook tries to allow denied call
- **WHEN** 核心權限拒絕且 hook 要求允許
- **THEN** handler 不執行，記錄拒絕。

#### Scenario: Mutation or exception
- **WHEN** hook 修改 read-only view 或拋錯
- **THEN** 該次 dispatch 失敗且不产生工具效果。

### Requirement: T4 Immutable canonical outcome
post hooks SHALL 只提供有界診斷，MUST 不改 canonical error、exit code、timeout、tool result 或 evidence；相容 facade MUST 保留原 tuple bool 與完成驗證語意。

#### Scenario: Failed test and optimistic hook
- **WHEN** 測試非零 exit，而 hook 回傳完成字樣
- **THEN** canonical test failure 保留，不能滿足測試／完成契約。

#### Scenario: Handler error
- **WHEN** handler 拋 ToolError
- **THEN** 舊 facade 仍回傳原來的 handler-error 類別與有界訊息，不被 hook 吞掉。

### Requirement: T5 Owned cancellation and disposal
lifecycle SHALL 使用共用 Job resource scope，取消與 dispose 必須冪等、清理錯誤可見，且 MUST 不釋放其他 owner 的資源。

#### Scenario: Repeated cancel and unload
- **WHEN** 同一來源被多次取消並 unload
- **THEN** 每份 owned resource 只清理一次，新 call 停止，其他來源繼續。

#### Scenario: Cleanup callback fails
- **WHEN** 某一 disposer 丟錯
- **THEN** 其餘清理仍執行，job 依 CleanupReport 呈待清理／失敗，不捏造 released。

### Requirement: T6 Trusted extension boundary
第一版 SHALL 只載入明確出貨的受信任內部模組，MUST 不因工作區檔案／SKILL.md／MCP description 自動 import 或執行任意 Python plugin。

#### Scenario: Untrusted plugin file
- **WHEN** 工作區出現宣稱提供 lifecycle hook 的 Python 檔
- **THEN** 它只被視為未載入資料，沒有程式執行或新增授權。

#### Scenario: Blocking callback
- **WHEN** 內部同步 hook 不合作且停止已請求
- **THEN** control UI 可回 ACK，但 runtime 不宣稱 callback 已被強制終止或清理完成。

### Requirement: T7 Stable compatibility and rollback
registry 的 legacy/observe 路徑 SHALL 保留 native 工具名稱、排序、參數型別、guided schema 與舊 facade；observer MUST 不再次呼叫 handler。Enforce SHALL 要求對應 producer 已接入且啟用 J 的 owner/cleanup authority，缺依賴 MUST 在 activation/admission 前拒絕，不自動改其他模式。

#### Scenario: Module extraction
- **WHEN** shell/test/image handlers 搬到獨立模組
- **THEN** 既有最終 schema digest 與行為 fixtures 相同，Qwen string 參數格式維持。

#### Scenario: Registry disabled
- **WHEN** 後續 consumers 已 drain 並停用 registry
- **THEN** 舊工具和 CLI 路徑正常，pending disposal 仍可完成。

#### Scenario: Required job adapter is inactive
- **WHEN** 使用者啟用 registry enforce 但對應 producer 仍使用 legacy Job 路徑
- **THEN** 在執行副作用前回報設定依賴錯誤，不跳過 Job cleanup 或默默啟用新 authority。

