## Why

目前 Qwen 圖片工具只能做整圖文字條件改圖，無法限制模型只重繪指定區域；長時間生圖與改圖也只顯示數字進度，使用者要等到終態才知道構圖是否走偏。加入原生 mask-conditioned fill 與逐步預覽，能同時提高局部修改的可控性和長任務的可觀測性。

## What Changes

- 新增真正的遮罩局部重繪：以原圖、二值遮罩與 prompt 呼叫專用 FLUX.1-Fill runner；白色區域重繪、黑色區域保留，缺少或無效遮罩時明確失敗。
- 擴充 Qwen `generate_image` 工具，使帶有來源圖與 `mask_image_index` 的請求進入 fill job，而非用整圖 edit 或結果合成冒充 inpainting。
- 以 opt-in 設定讓 generate、edit、fill runner 產生 stepwise images，驗證後將最新預覽發布到 image-job snapshot；預覽失敗不得改變最終推論結果。
- 在 TUI/Web 圖片工作介面顯示最新逐步預覽，並維持既有 FIFO、取消、安全圖片服務與終態落盤契約。
- 增加不跑真模型的 command、mask 驗證、preview 單調更新、API/UI 與完成證據回歸測試。

## Capabilities

### New Capabilities

- `masked-image-editing`: 真正 mask-conditioned 局部重繪的輸入契約、runner 選擇、遮罩語意與失敗行為。

### Modified Capabilities

- `image-job-control`: 新增 fill mode、逐步預覽欄位、preview lifecycle 與 TUI/Web 顯示行為。
- `qwen-agent-tools`: `generate_image` 接受遮罩並只在 fill artifact 真正存在時滿足圖片效果。
- `qwen-agent-evaluation`: 固定回歸集涵蓋遮罩重繪與逐步預覽且不下載／執行真模型。
- `tui-commands`: 圖片工作清單與遮罩重繪命令公開 fill mode 和最新預覽。

## Impact

- 影響 `ccb/imagegen.py`、`ccb/imagejobs.py`、Qwen agent image bridge、TUI controller/commands、Web server/static client、設定與文件。
- 使用現有 mflux 0.19 的 `mflux-generate-fill` 與 `--stepwise-image-output-dir`；首次真正 fill 推論需要額外下載 FLUX.1-Fill-dev 權重。
- Web 只服務複製進既有 conversation image store 邊界內的預覽，不暴露任意本機路徑。
- 不改變既有 generate/edit 呼叫語意；未提供 mask 的改圖仍使用 Qwen-Image-Edit。
