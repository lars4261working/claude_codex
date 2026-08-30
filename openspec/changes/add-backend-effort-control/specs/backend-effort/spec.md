## ADDED Requirements

### Requirement: Single source of truth for effort levels（R-E1）
每個後端的合法思考強度 MUST 只宣告一次，後端指令組裝、TUI 設定浮層與網頁設定 API
MUST 全部讀同一份清單。新增或刪除一個強度 MUST NOT 需要在多個清單之間手動同步。

#### Scenario: A level is added to the list
- **WHEN** 在某個後端的強度清單新增一個值
- **THEN** TUI 設定浮層、網頁白名單與指令組裝同時認得它

#### Scenario: Config file holds an unknown level
- **WHEN** `.ai-shared/config.json` 裡的強度值不在白名單內（手改或舊設定）
- **THEN** 該回合不帶強度參數，沿用該 CLI 自己的預設，而不是把該字串放進 argv

### Requirement: Effort reaches each backend in its own dialect（R-E2）
設定了強度時，ccb MUST 把它轉成該後端認得的形式：Claude 用 `--effort <level>`，
Codex 用 `-c model_reasoning_effort="<level>"`，Qwen 用 chat template 的
`reasoning_effort`。沒有設定（空字串）時 MUST NOT 加任何參數。

#### Scenario: Claude with an effort set
- **WHEN** `claude_effort` 是 `high` 且該回合走 Claude
- **THEN** argv 含有 `--effort high`

#### Scenario: Codex resume with an effort set
- **WHEN** `codex_effort` 有值且該回合是 resume 既有 session
- **THEN** `-c model_reasoning_effort="…"` 出現在 `resume` 子指令之前

#### Scenario: No effort configured
- **WHEN** 兩個設定都是空字串
- **THEN** 指令跟這次改動之前完全一樣，行為交給各家 CLI 的預設

### Requirement: Effort is adjustable from every surface（R-E3）
使用者 MUST 能從 TUI 設定浮層、`/effort` 指令與網頁設定面板調整三個後端的強度，
且三邊 MUST 讀寫同一組設定 key。

#### Scenario: Cycle through the TUI overlay
- **WHEN** 在設定浮層上循環某個後端的強度一整輪
- **THEN** 會回到「不指定（用 CLI 預設）」，不會卡在某個強制值上

#### Scenario: /effort without an argument
- **WHEN** 使用者輸入 `/effort`
- **THEN** 列出三個後端目前的強度與可用值，不改任何設定

#### Scenario: /effort with an argument
- **WHEN** 使用者在 claude 模式輸入 `/effort high`
- **THEN** 只改 Claude 的強度並寫回設定檔；在 auto 模式則要求指定後端
