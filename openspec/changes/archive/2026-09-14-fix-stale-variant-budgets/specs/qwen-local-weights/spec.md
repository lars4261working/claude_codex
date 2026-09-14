## RENAMED Requirements

- FROM: `### Requirement: Oversized variants carry their own context budget`
- TO: `### Requirement: The selected variant fully determines the budgets it manages`

## MODIFIED Requirements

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

## ADDED Requirements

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
