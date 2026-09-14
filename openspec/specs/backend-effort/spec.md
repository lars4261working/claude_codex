# backend-effort Specification

## Purpose
TBD - created by archiving change add-backend-effort-control. Update Purpose after archive.
## Requirements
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

### Requirement: Every surface states the level and what it sends（R-E4）
顯示強度的地方 MUST 同時寫出**目前是多少**；設定與說明介面 MUST 再寫出**它實際會
變成什麼參數**。當一個已設定的值不會被送出（Qwen 沒開思考模式）時，介面 MUST 標明
它不會送出，MUST NOT 只顯示那個值。

#### Scenario: Status bar with nothing configured
- **WHEN** 目前後端沒有設定強度
- **THEN** 狀態列仍寫出「預設」，而不是把這個欄位整個藏起來

#### Scenario: Auto mode
- **WHEN** 目前是自動路由，還不知道會走哪個後端
- **THEN** 狀態列一次列出三個後端目前的強度，而不是挑一個顯示

#### Scenario: Qwen level that will not be sent
- **WHEN** `qwen_reasoning_effort` 有值但 `qwen_enable_thinking` 是關的
- **THEN** 狀態列標「未開思考」、`/effort` 標「這一檔不會送出」

#### Scenario: Choosing a level
- **WHEN** 使用者在設定浮層或網頁設定面板看某一檔
- **THEN** 那一列同時寫出值與它會送出的參數（例如 `high → --effort high`）

#### Scenario: /effort listing does not fit one line
- **WHEN** 使用者輸入 `/effort`
- **THEN** 清單走可捲動的浮層，而不是只看得到最後一行的提示列

