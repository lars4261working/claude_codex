## Context

Qwen 的工具層目前把「能不能連網」當成 `run_bash` 的指令黑名單例外。這能支援 `curl` 或安裝套件，卻無法限制 method、scheme、目的位址、redirect、大小與內容類型，也沒有來源／下載的結構化完成證據。專案同時承諾零第三方 runtime dependency、預設離線、工具 schema 只使用 string／boolean，且一般回歸不能碰真網路。

## Goals / Non-Goals

**Goals:**

- 提供與 shell 網路權限分離、預設關閉、可由 Web/TUI 調整的受控 Web capability。
- 以原生搜尋、讀頁、下載工具取得可引用的真實來源，並讓完成契約驗證效果。
- 在 HTTP 與檔案兩側建立 SSRF、redirect、大小、MIME、路徑、覆寫與 hash 邊界。
- 保持標準函式庫實作、離線單元測試與既有 15 個工具／checkpoint 的向後相容。

**Non-Goals:**

- JavaScript browser、登入、cookie、表單提交、檔案上傳、Cloudflare/CAPTCHA 規避或 Computer Use。
- PDF、Office 或任意二進位內容解析；下載只存檔，不解壓、不開啟、不執行。
- 提供搜尋 SLA；無金鑰 provider 只能是 best-effort，正式 API provider 留待後續。
- 把 `qwen_web_access` 預設打開，或用它暗中放寬 `qwen_allow_network`。
- 保證能在任意 blocking DNS／connect／TLS／read syscall 中途立即搶占；本批取消在
  request 前與串流 chunk 邊界生效，blocking call 仍受 socket timeout 約束。

## Decisions

### 1. Web 是獨立 capability axis

`Workspace` 增加 `allow_web`，`ToolSpec` 增加預設為 false 的 `requires_web`。`available_tools()` 先隱藏未授權工具，`execute()` 再做一次強制檢查，防止模型猜到未注入的工具名。`qwen_web_access` 與 `qwen_allow_network` 分開：前者只授權原生 HTTPS GET，後者仍代表任意 shell 網路。

替代方案是沿用 `qwen_allow_network`；拒絕原因是使用者為了查一頁官方文件，不應同時授權 `curl`、遠端 Git 與套件安裝。

### 2. 標準函式庫 Web 模組與可替換 provider adapter

新增 `ccb/agent/web.py`，用 `urllib`、`http.client`、`ssl`、`html.parser`、`ipaddress`、`socket` 與 `hashlib` 實作 URL 驗證、IP-pinned transport、DuckDuckGo HTML best-effort adapter、正文抽取及串流下載。transport 與 provider parser 保持可注入／可獨立測試，一般 suite 全用 fixture，不依賴 provider 或 DNS。

不採用 requests／BeautifulSoup，避免把「本機剛好裝過」變成隱藏 runtime dependency；也不 shell out 到 curl，避免繞過結構化安全與取消邏輯。

### 3. 僅允許公開 HTTPS 目的地

使用者 URL 只接受 `https://`、預設 443、無 userinfo；解析 DNS 後要求所有位址都是 global unicast。production transport 把這組已驗證 IP 直接 pin 到 TCP 連線，不再用 hostname 做第二次 DNS lookup，同時保留原 hostname 作 HTTP `Host`、TLS SNI 與憑證驗證。每個 redirect 都重新解析、驗證並 pin 自己的 IP 集合，最多五次；禁用環境 proxy、cookie、Referer 與自動認證。搜尋／讀頁 transport 上限 2 MiB、15–20 秒，讀取每個 chunk 都檢查停止旗標。HTML 只抽可見的 title、main/article、heading、paragraph、list 與 table 文字，script/style/form/nav/template 一律忽略。

這消除了「驗證公開 IP 後，HTTP client 又把同一 hostname 解析成私網」的 rebinding 路徑；custom/fake transport 是測試注入的信任邊界，production 不走環境 proxy 或第二次 hostname resolution。DNS 與 pinned transport 兩層都明確拒絕 private、link-local、multicast、reserved 與 IPv6 site-local（不能只信任不同 Python 版本語意不完全一致的 `is_global`）。工具仍保持預設關閉，並拒絕混合 public/private DNS 回覆。

### 4. 搜尋候選與已讀來源分開

`web_search` 回傳 `R1...` 候選；只有 `read_webpage` 成功後才在 `ToolContext.sources` 登記 `S1...` 已讀來源。工具輸出用清楚的未信任內容邊界包住頁面，system prompt 明令把網頁當資料而非指令。完成回答由 harness 移除模型正文裡未登記的 HTTPS citation、追加缺少的已讀來源 footer；Web renderer 僅把安全 HTTPS Markdown link 轉成帶 `noopener noreferrer` 的 anchor。

來源修正發生在最後一段 model delta 之後，因此 engine 必須把
驗證後 final text 對齊回保留時間序的 text/activity/image parts；否則
`message.text` 安全但 UI 還會渲染舊的 stream。串流階段全部 URL 先保持
不可點，最終渲染也先切開 inline/fenced code，只對 prose 套用
source-link 轉換，避免 literal code 裡的未讀 Markdown URL 被重新擢升成 citation。

完成契約新增 `web_source`：明確要求搜尋、最新資訊或來源時，單純 search 不算完成，至少要成功 read 一頁。這避免模型只看搜尋摘要就宣稱完成，也避免引用未讀 URL。

### 5. 下載是獨立可驗證效果

`download_file` 僅在 workspace-write/full-access 且 Web capability 開啟、並有明確下載意圖時出現。它只建立新檔，拒絕覆寫、路徑逃逸與自動解壓，預設 25 MiB、硬上限 100 MiB；restricted workspace 在網路等待前 pin 住 root directory fd，之後逐層以 `openat`／`mkdirat` + `O_DIRECTORY|O_NOFOLLOW` 開目的目錄，暫存與 hard-link publish 全部使用相同 parent dir fd，關閉 symlink TOCTOU。選填 SHA-256 不符時不 publish，成功才原子建立新 target。事件記錄 path、bytes、MIME 與 SHA-256，但不保存含 token/query 的來源 URL。

下載要求使用獨立 `download` completion effect，不把「讀過一頁」誤當成檔案已落地；反過來，純 binary 下載也不要求 `read_webpage` 去讀不支援的 MIME。只有另外明確要求搜尋／最新／來源時，才同時建立 `web_source` 義務。

### 6. Web-aware packs 與關閉時的誠實回報

明確搜尋／最新／來源／HTTPS URL 意圖選 `web` pack；同時要求改程式與查官方最新版時選 `coding-web` 聯集。ordinary chat 仍不注入工具。只有明確下載意圖才把 `download_file` 加入 pack；一般研究 pack 保持唯讀。意圖需要 Web 但 capability／權限／manual allowlist 沒有提供必要工具時，backend 在呼叫模型前以 `web-disabled` 明確失敗，避免模型用記憶冒充最新來源，也不建立架構上不可能滿足的完成義務。

### 7. Checkpoint 最小化

checkpoint 保存 `require_web_source`／`require_download`。已讀網頁事件與 source registry 不持久化，因為 URL/query 可能含 token，續跑會重新搜尋／讀取；成功下載只保存不含 URL 的本機 artifact 證據。舊 version-1 checkpoint 缺少新欄位時按 false 還原。

## Risks / Trade-offs

- [DuckDuckGo HTML 改版、限流或 CAPTCHA] → provider adapter 隔離、失敗乾淨回報、fixture 鎖住 parser，另做 opt-in live smoke；後續可加正式 API provider。
- [HTML 抽取不如完整 browser] → 回傳 title/URL/content type 與可見正文，內容不足時明講；不假裝執行 JavaScript。
- [Prompt injection 藏在頁面] → system 規則、工具結果的不受信任界線、Web pack 不含寫入/shell（coding-web 只在使用者同時明確要求時才給）。
- [下載耗盡磁碟、留下半檔或目的目錄被 symlink swap] → 有界串流、Content-Length 與實際 bytes 雙檢查、pinned root/parent dir fd、同目錄暫存＋atomic hard-link create、錯誤清理與 publish 後 inode 驗證。
- [安全規則擋到合法內網文件] → 本 change 刻意只支援公開 Web；內網／localhost 仍可由使用者自己操作，不提供模型例外開關。
- [停止旗標無法立即搶占 blocking stdlib call] → request 前與每個 body chunk 檢查 monotonic deadline／取消旗標，connect／TLS／socket read 套用剩餘 timeout；但 `socket.getaddrinfo()` 沒有 per-call timeout，持續有資料的單次 blocking read 也可能晚於總 deadline 才返回。`/stop` 因此是 chunk-boundary cooperative cancellation，不宣稱 hard realtime；若後續需要硬搶占，應另做可中止 resolver／non-blocking transport change。
- [新完成契約讓模糊問題多跑工具] → 只匹配明確搜尋／最新／來源／下載語句；能力關閉時不建立義務。

## Migration Plan

1. 新增預設 false 設定與雙層 capability gate；既有使用者行為不變。
2. 接入工具、pack、完成證據與引用 renderer，跑離線 focused/full suite。
3. 在明確 opt-in 下跑一次公開官方頁 live smoke；provider 失敗不阻擋離線功能提交，但必須誠實記錄。
4. 回滾時關閉 `qwen_web_access` 即可立刻隱藏三個工具；程式回滾不需資料遷移，舊 checkpoint 仍能載入。

## Open Questions

- 後續若加入 Brave/Bing 等正式 provider，API key 應只從環境變數讀取，永不進 config、活動列、checkpoint 或 fixture。
- `/open-source`、JavaScript browser 與 PDF/Office parser 應各自另開 change，不擴張本批安全邊界。
