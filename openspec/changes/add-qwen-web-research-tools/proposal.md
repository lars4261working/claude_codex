## Why

Qwen 目前只能透過 `run_bash` 放行任意網路指令，既沒有可靠的搜尋／讀頁／引用來源，也無法用完成契約阻止它在「查最新資訊」時直接憑模型記憶作答。下一批應提供一條預設關閉、比 shell 網路更窄且可驗證的原生 Web research 路徑。

## What Changes

- 新增獨立的 `qwen_web_access` 開關；它只授權受控 HTTPS GET，不會同時開放 `curl`、套件安裝或其他 shell 網路能力。
- 新增 `web_search`、`read_webpage` 與 `download_file` 原生工具，維持 Qwen parser 可接受的 string／boolean schema。
- 對 URL、DNS、redirect、回應大小、MIME、逾時、下載路徑及 SHA-256 做結構化驗證；阻擋私網／loopback SSRF、覆寫既有檔案、解壓及執行下載內容。
- 把網頁內容標成不受信任資料，登記實際讀過的來源，並在完成回答中輸出可點擊且經過安全處理的 HTTPS 引用。
- 擴充完成契約、checkpoint 與評測指標：明確搜尋／最新／要求來源的任務必須真的讀過來源；下載任務必須留下存在於工作區的檔案。
- 新增 `web` 與 `coding-web` 動態工具包；能力關閉時明確回報，而不是悄悄改用模型記憶。
- 保留零第三方 runtime dependency，以標準函式庫實作 provider adapter、HTTP 讀取與 HTML 文字抽取。

## Capabilities

### New Capabilities

- `qwen-web-research`: 受控 Web capability、搜尋／讀頁／下載工具、來源登記、引用與網路安全邊界。

### Modified Capabilities

- `qwen-agent-tools`: 工具效果日誌新增網頁來源與下載產物證據。
- `qwen-agent-evaluation`: 完成指標新增已讀來源與下載效果，並加入零真實網路回歸情境。
- `qwen-tool-selection`: 新增 web 與 coding-web pack，並依 capability 可用性保守選擇。
- `qwen-task-checkpoints`: 保存 Web／下載完成契約但不持久化敏感 URL；續跑時重新取得未保存的來源。

## Impact

- 主要影響 `ccb/agent/web.py`（新增）、`sandbox.py`、`tools.py`、`completion.py`、`checkpoint.py`、`prompt.py`、`loop.py`、Qwen backend/config plumbing、TUI/Web 設定介面及 Web Markdown renderer。
- 新增完全離線的 fake transport／HTML fixture 測試；一般 test suite 不會連真網路，另提供 opt-in live smoke。
- `qwen_web_access` 預設為 `false`，所以既有專案的離線與工具行為保持相容；`qwen_allow_network` 仍只代表較高風險的 shell 網路授權。
- 本 change 不包含 JavaScript browser、登入／cookie、Cloudflare 規避、表單提交、PDF／Office 解析、檔案上傳或 Computer Use。
