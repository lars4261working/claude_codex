# qwen-local-weights Specification

## Purpose
TBD - created by archiving change add-flash-next-variant. Update Purpose after archive.
## Requirements
### Requirement: Single source of truth for weight variants
每個本機權重版本 MUST 只在一處宣告它對應的路徑設定 key，設定面板、路徑解析與可用性
標註 MUST 全部從該處讀取。新增一個版本 MUST NOT 需要在多個清單之間手動同步。

#### Scenario: A variant is added
- **WHEN** 在權重版本表新增一個版本與它的路徑 key
- **THEN** TUI 設定浮層、網頁設定面板與路徑解析同時認得它，不需要再改其他清單

#### Scenario: Two variants would share a path key
- **WHEN** 兩個版本被設成同一個路徑設定 key
- **THEN** 測試失敗，因為那會讓其中一個版本靜默指到別人的權重目錄

#### Scenario: Unknown variant in a saved config
- **WHEN** 設定檔裡的版本名稱不在表內（舊設定或拼錯）
- **THEN** 解析退回原檔版本，而不是讓本機模型服務起不來

### Requirement: Runtime convention is detected from the checkpoint
啟動本機模型服務時，ccb MUST 依 checkpoint 自身的權重判斷該用哪一種 RMSNorm 慣例，
MUST NOT 依模型名稱或路徑判斷。判斷不出來時 MUST 沿用上游行為而不是猜。

#### Scenario: Checkpoint stores un-centered norm weights
- **WHEN** checkpoint 的 RMSNorm weight 平均值接近 1（未 zero-center）
- **THEN** 啟動器改用不加 1 的算式，並在啟動輸出說明它做了什麼

#### Scenario: Checkpoint stores zero-centered norm weights
- **WHEN** checkpoint 的 RMSNorm weight 平均值接近 0
- **THEN** 沿用上游的 `(1 + w)` 算式，不做任何 patch

#### Scenario: Another architecture is being launched
- **WHEN** 啟動的是 `qwen3_5` 等其他架構
- **THEN** 偵測直接略過，該架構的行為完全不受影響

#### Scenario: Detection cannot be completed
- **WHEN** 讀不到 config、讀不到權重索引，或執行環境沒有 mlx
- **THEN** 啟動照常進行且不套用任何 patch，失敗原因寫到啟動輸出

### Requirement: Displayed model name follows the selected variant
每個會向使用者顯示本機模型名稱的位置 MUST 反映目前選用的權重版本，且 MUST 從單一
權威來源取得該名稱。任何位置 MUST NOT 寫死特定模型名稱。每個版本 MUST 有彼此相異的
顯示名稱。

#### Scenario: A different variant is selected
- **WHEN** 使用者切換權重版本後查看狀態列、模型選單、載入提示、網頁面板或 CLI 狀態
- **THEN** 每一處顯示的都是新選版本的名稱，使用者看得出切換已經生效

#### Scenario: The variant is a different model entirely
- **WHEN** 選用的版本不是基礎模型的量化，而是另一顆模型
- **THEN** 顯示名稱不得包含基礎模型的名字，避免被誤讀成基礎模型的某個量化版本

#### Scenario: Diagnostics check the selected variant
- **WHEN** CLI 狀態輸出報告本機後端是否可用
- **THEN** 它檢查的是目前版本的權重路徑與對應的執行環境，而不是固定檢查原檔那一份

### Requirement: The selected variant reaches the code that loads it
本機後端若只收到設定的子集，該子集 MUST 包含權重版本以及每個版本的路徑。任何依設定
子集決定要載入哪份權重的路徑 MUST 解析出使用者選用的版本，MUST NOT 退回預設版本。
同一份權重 MUST 同時用於推論與 token 計數。

#### Scenario: Backend receives a filtered config
- **WHEN** 使用者選了非預設的權重版本並送出一回合
- **THEN** 後端收到的設定足以解析出該版本與它的權重路徑，載入的就是使用者選的那一份

#### Scenario: Token accounting follows the same weights
- **WHEN** 計算上下文用量
- **THEN** 使用的 tokenizer 來自實際會載入的那份權重，而不是固定的預設版本

#### Scenario: A new variant is added later
- **WHEN** 權重版本表新增一個版本
- **THEN** 傳給後端的設定自動包含它的路徑，不需要再去同步任何一份清單

### Requirement: The model menu can switch weight variants
本機後端在模型選單裡列出的項目 MUST 是可選用的權重版本本身，而不是單一唯讀的現況
顯示。選單 MUST 標示目前選用的是哪一個，也 MUST 標示哪些版本的權重尚未就緒。從選單
選取一個版本 MUST 與設定面板走同一條寫入路徑，包含該版本的上下文上限與告知。

#### Scenario: Every variant is reachable from the menu
- **WHEN** 使用者打開模型選單
- **THEN** 每一個權重版本都在列表上、目前選用的那個有標示，權重不存在的也標示出來

#### Scenario: Switching from the menu
- **WHEN** 使用者從選單選了另一個權重版本
- **THEN** 設定被寫入、該版本的上下文上限一併套用並告知，效果與從設定面板切換相同

#### Scenario: A variant is not a model name
- **WHEN** 使用者從選單選了一個權重版本
- **THEN** 版本識別字不會被當成模型名稱記進 UI 狀態，狀態列顯示的仍是該版本的名稱

#### Scenario: Cloud backends are unaffected
- **WHEN** 使用者從選單選了雲端後端的某個模型
- **THEN** 該模型名稱照舊記錄成目前模型，本機後端的特例不影響它

### Requirement: The selected variant fully determines the budgets it manages
「受權重版本管轄的預算鍵」MUST 定義為所有版本宣告過的鍵的聯集。選用一個版本時，
ccb MUST 把這一整組鍵寫成該版本對應的值——版本有宣告的用宣告值，沒有宣告的還原成
預設值——並 MUST 告知使用者這組值變成什麼。MUST NOT 只寫該版本宣告的子集。寫入
版本以外的設定 MUST NOT 動到這組鍵。

（本需求取代原本的「Oversized variants carry their own context budget」。原需求的
「切回沒有宣告上限的版本 → 使用者自己的上下文設定保持不變」已被推翻：那些鍵是被
版本寫進去的，留著它們等於讓上一顆模型的枷鎖鎖在新版本上。）

#### Scenario: Switching to a variant with declared limits
- **WHEN** 使用者在 TUI 或網頁把權重版本切到有宣告上限的版本
- **THEN** 整組受管轄的預算寫入設定，且介面明確說明改了什麼與原因

#### Scenario: Switching between two limited variants
- **WHEN** 使用者從一個有上限的版本切到另一個有上限的版本，而後者沒有宣告前者宣告過的某個鍵
- **THEN** 那個鍵還原成預設值，MUST NOT 保留前一個版本的值

#### Scenario: Switching back to a variant without limits
- **WHEN** 使用者切回沒有宣告上限的版本
- **THEN** 每一個受管轄的預算還原成預設值，且介面說出「已還原成預設值」

#### Scenario: A setting other than the weight variant is written
- **WHEN** 使用者只改了取向、權限或任何其他設定
- **THEN** 受版本管轄的預算完全不動

#### Scenario: Web request supplies a conflicting context window
- **WHEN** 同一次網頁設定請求同時送出有上限的版本與一個更大的上下文視窗
- **THEN** 該版本的上限勝出，因為超出裝置記憶體會讓整個模型服務中止，而不只是這次請求失敗

#### Scenario: Budgets that accumulate into one request
- **WHEN** 一個版本宣告了上下文上限
- **THEN** 每一個會累積進單次請求的預算都一起被收緊——對話歷史、單輪上下文、工具結果總量、單次工具輸出與輪數上限——而不是只收其中一項

#### Scenario: An unbounded iteration count
- **WHEN** 使用者原本把輪數設成「不限」
- **THEN** 切到有上限的版本時輪數被改成有限值，因為不限輪數等於不限累積量

#### Scenario: Tooling does not fit in what is left
- **WHEN** 一個版本的權重佔用讓剩餘記憶體放不下工具 schema 與其產生的上下文
- **THEN** 工具與可寫 worker 一併關閉，並明確告知使用者關了什麼、以及放寬的後果

#### Scenario: Limits reach configurations saved before this rule
- **WHEN** 使用者的設定在上限規則變更之前就已經選用了該版本
- **THEN** 新的上限直接套用到現有設定，不等待使用者下一次切換

#### Scenario: A generation limit above the global default
- **WHEN** 一個版本的餘裕放得下比全域預設更大的生成上限
- **THEN** 允許它宣告更大的值，但「視窗＋一次生成」MUST 落在該版本實測的安全點之內

### Requirement: Switch notifications carry the selected variant's own measurements
切換權重版本的告知 MUST 由被選中版本自己的實測數字產生，MUST NOT 寫死任何一個版本
的數字或後果描述。每個有宣告上限的版本 MUST 有對應的實測記錄。TUI 與網頁 MUST 從
同一份來源取得措辭。記憶體事實 MUST NOT 與會被寫進設定檔的預算放在同一份資料裡。

#### Scenario: Switching to a variant with a smaller footprint
- **WHEN** 使用者切到一個常駐量較小、工具仍然開著的版本
- **THEN** 告知說的是這個版本的常駐量與餘裕，且不宣稱工具被關掉

#### Scenario: A variant declares limits without measurements
- **WHEN** 有人新增一個有上限的版本卻沒有填實測記錄
- **THEN** 測試失敗，因為切換告知會變成沒有數字的空話

#### Scenario: Measurement fields would reach the config file
- **WHEN** 有人把常駐量之類的欄位放進會被寫入設定的那份預算資料
- **THEN** 測試失敗，因為那會在使用者的設定檔裡多出一筆假設定

