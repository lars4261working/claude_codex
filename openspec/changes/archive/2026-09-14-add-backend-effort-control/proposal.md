## Why

三個後端都有「思考強度」這個旋鈕，但 ccb 只讓使用者調得到其中一個。

- **Qwen**：`qwen_reasoning_effort`（low／medium／xhigh）在 TUI 設定浮層與網頁設定
  面板都調得到。
- **Claude**：`claude` CLI 2.1.251 有 `--effort <low|medium|high|xhigh|max>`，
  ccb 從來沒有帶過這個旗標。
- **Codex**：`codex exec` 吃 `-c model_reasoning_effort=…`，ccb 也沒有帶過，所以永遠
  沿用 `~/.codex/config.toml` 的值（這台機器上是 `xhigh`）——同一個問題在 ccb 裡
  問，跟在原生 codex 裡問，成本與延遲差好幾倍，而使用者在 ccb 裡看不到、也改不了。

結果是：想讓 Claude 快一點回答、或讓 Codex 只在難題上開 xhigh，都得離開 ccb 去改
各家 CLI 的設定檔。這次把三個後端的強度收成同一組設定，TUI、網頁與斜線指令三邊
都調得到。

## What Changes

- 新增 `claude_effort` 與 `codex_effort` 兩個設定，預設空字串＝**不干預**，維持各家
  CLI 自己的預設值（升級 ccb 不會偷偷改變既有行為）。
- 合法值集中在 `config.py`：`CLAUDE_EFFORTS`、`CODEX_EFFORTS`、`QWEN_EFFORTS`，
  後端組指令、TUI 設定浮層、網頁白名單都讀同一份，不再各自寫死清單。
- `ClaudeBackend` 有值時加 `--effort <level>`；`CodexBackend` 有值時在 `resume`
  子指令之前加 `-c model_reasoning_effort="<level>"`。值一律先過白名單，設定檔被
  手改成奇怪內容時退回「不帶旗標」，不會把任意字串塞進 argv。
- TUI 設定浮層新增「Claude 思考強度」「Codex 思考強度」，原本的「思考強度」改名為
  「Qwen 思考強度」（三個並排時不寫後端名稱看不出是誰的）。
- 新增 `/effort` 指令：不帶參數列出三個後端目前的強度，帶參數改**目前這個後端**的
  強度，和 `/perm`、`/sandbox`、`/qperm` 同一個系列。
- 啟動畫面的 🤖 AI 那行，claude 與 codex 模式各自顯示目前強度。
- 網頁設定面板加上對應的兩個下拉選單。

## Capabilities

### New Capabilities

- `backend-effort`：三個後端的思考強度設定——合法值的單一來源、如何轉成各家 CLI
  的指令參數、以及在 TUI／網頁／斜線指令三邊的一致呈現。

## Out of Scope

- 不改 `/compact`、`/recap` 摘要器那條路。摘要要的是忠實不是推理，維持不帶強度旗標
  （沿用該 CLI 預設）比較省，也不該被主對話的設定連動。
- 不驗證「這個模型支不支援這個強度」。Claude 端的合法值由 CLI 決定、Codex 端由 API
  決定（送錯值是 400，訊息會原樣顯示在錯誤裡），ccb 只保證不送出白名單以外的字串。
- 不動 Qwen 的三個值。那是 chat template 寫死的（`xhigh`／`medium`／`low`，其他值
  會 `raise_exception`），不是 ccb 選的。
