## Why

本機 Qwen3.8-27B 已能正確理解程式與圖片，但 agent harness 只檢查「整回合是否完全沒有工具呼叫」，無法阻止模型讀完檔案後、尚未修改或測試就結束。實測同一個修復任務在持續 Thinking 開啟時耗時 286 秒仍未動手，關閉後 130 秒即完成並通過全部可見與隱藏測試，因此現在應優先修正執行控制與可驗證性，而不是更換模型。

## What Changes

- 從使用者的明確行動要求建立回合完成契約，分別追蹤檔案修改、測試成功及圖片輸出等必要效果。
- 將 Qwen 工具任務固定為「理解 → 規劃 → 執行 → 驗證 → 回答」；必要效果尚未完成時不得接受最終成功回答。
- 對需要實際動手的任務自動停用持續 Thinking；規劃、解釋與審查任務仍尊重使用者的 Thinking 設定。
- 在工具層留下結構化效果紀錄，讓 harness 以實際寫檔、指令退出碼和輸出檔存在性驗證結果，而非依模型措辭猜測。
- 建立零真實模型依賴的回歸基準，覆蓋未修改即結束、測試失敗後誤報成功、先測試後再修改、圖片輸出缺失及正常聊天不被誤攔等情境。
- 修正低功能終端不支援游標可見度時的 TUI 啟動崩潰，並重新標示「對話歷史估算」「工作階段累計」「上一回合輸入」三種不同用量。
- 把原生網頁／瀏覽器、Computer Use、Office/PDF、MCP、非同步圖片編輯與真正並行子代理列為後續獨立變更；本變更先提供可量測、可擴充的可靠性基礎。

## Capabilities

### New Capabilities

- `qwen-agent-evaluation`: 定義可重跑的 agent 任務完成與回歸評測契約、指標及測試案例。

### Modified Capabilities

- `qwen-agent-harness`: 從「有呼叫過任意工具」提升為依任務必要效果驗證，並加入明確階段與行動任務 Thinking 策略。
- `qwen-agent-tools`: 工具成功後提供結構化效果紀錄，供完成驗證器判斷實際修改、測試結果與圖片產物。
- `tui-commands`: TUI 必須容忍不支援 `curs_set` 的終端，且不同 token／context 統計必須使用不混淆的標示。

## Impact

- 主要程式：`ccb/agent/loop.py`、`ccb/agent/tools.py`、新增 completion-contract 模組、`ccb/chat/tui.py`。
- 設定：`qwen_enable_thinking` 的全域預設仍為 `false`；若使用者設為 `true`，只在非行動型任務生效。
- 測試：擴充 agent loop、工具層與 TUI 單元測試，新增固定回歸基準與機器可讀結果。
- 相容性：不新增第三方相依、不擴大 Qwen 工具清單、不改動 Claude／Codex 後端協定，也不修改 `.ai-shared/` 執行期資料。
