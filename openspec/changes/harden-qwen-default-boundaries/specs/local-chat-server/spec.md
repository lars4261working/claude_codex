## ADDED Requirements

### Requirement: W1 Every request carries the launch secret

`ccb chat` 的本機 HTTP 伺服器 SHALL 在每次啟動時產生只存在記憶體的隨機 secret，並只透過終端顯示與自動開啟的啟動網址提供。所有請求（頁面、`/api/*`、SSE 事件流、圖片與預覽）MUST 持有該 secret：透過啟動網址交換得到、名稱含監聽埠號的 HttpOnly cookie，或 `X-CCB-Token` header。比對 SHALL 使用常數時間比較。缺少或錯誤時伺服器 MUST 回應 401，且不執行任何動作；頁面請求 SHALL 顯示如何重新開啟的說明。啟動網址交換成功後 SHALL 以重新導向移除網址中的 secret，並設定不快取與不送 Referer。既有的 loopback 綁定與 Host/Origin 檢查 MUST 保留，且在 secret 檢查之前執行。

#### Scenario: Local process calls the settings API without the secret

- **WHEN** 同機程序對 `/api/settings` 送出 POST，Host 正確但沒有 cookie 或 header
- **THEN** 伺服器回應 401，設定不變

#### Scenario: User opens the launch URL

- **WHEN** 使用者以終端顯示的 `http://127.0.0.1:<port>/?token=<secret>` 開啟
- **THEN** 伺服器回應重新導向到 `/` 並設定 cookie，之後的 API、SSE 與圖片請求都能正常運作，網址列不再含 secret

#### Scenario: Old tab after a server restart

- **WHEN** 伺服器重新啟動後，使用者在舊分頁重新整理
- **THEN** 頁面顯示 401 說明，指示使用新的終端網址，不洩漏任何對話內容

#### Scenario: Two instances on different ports

- **WHEN** 兩個 `ccb chat` 分別在不同埠執行，使用者在同一瀏覽器開啟兩者
- **THEN** 兩者的 cookie 名稱不同，互不覆蓋，各自正常運作

#### Scenario: Scripted client uses the header

- **WHEN** 測試或腳本以正確的 `X-CCB-Token` header 呼叫 `/api/state`
- **THEN** 請求成功，不需要 cookie

### Requirement: W2 Framing is limited to self and verified editor embedding

伺服器的所有回應 SHALL 帶有 `Content-Security-Policy: frame-ancestors`，預設只允許自身來源。編輯器內嵌 SHALL 只在 `chat_embed_vscode` 為 true 時加入 `vscode-webview:` 來源；該設定的預設值與對應的 cookie 屬性 MUST 依實作時的瀏覽器與 VSCode 驗證結果決定，未通過驗證前 MUST NOT 宣稱支援內嵌。任何其他網站 MUST NOT 能以 iframe 載入已驗證的介面。

#### Scenario: Malicious page frames the chat UI

- **WHEN** 一個外部網站以 iframe 載入 `http://127.0.0.1:<port>/`
- **THEN** 瀏覽器依 `frame-ancestors` 拒絕顯示，或因 cookie 不隨跨站 framing 送出而只得到 401 說明頁，無法操作介面

#### Scenario: VSCode Simple Browser with embedding enabled

- **WHEN** `chat_embed_vscode` 為 true，且驗證 gate 已通過，使用者在 VSCode Simple Browser 貼上啟動網址
- **THEN** 介面可載入並正常收發訊息與事件

### Requirement: W3 Per-turn CLI options are validated

`/api/send` 的 `permission` 與 `sandbox` 值 SHALL 以設定面板使用的同一份列舉驗證（`claude_permission` 與 `codex_sandbox`）；不在列舉內時伺服器 MUST 回應 400 且不啟動任何 CLI 子程序。backend 在組成 `claude`／`codex` argv 前 SHALL 再驗證一次，未知值 MUST 被拒絕而非直接傳遞。

#### Scenario: Unknown permission value

- **WHEN** 請求的 `permission` 是列舉外的字串，或以 `-` 開頭、試圖成為額外旗標
- **THEN** 回應 400，沒有 CLI 子程序被啟動

#### Scenario: Valid values pass through unchanged

- **WHEN** `permission` 為 `acceptEdits`、`sandbox` 為 `workspace-write`
- **THEN** 行為與修改前相同
