## Why

目前 Qwen 圖片工具能做高品質語意改圖，但整圖 denoising 容易讓未指定區域漂移；長時間生圖與改圖也只顯示數字進度，使用者要等到終態才知道構圖是否走偏。替既有 Qwen Image Edit 加入逐步 latent mask 約束與逐步預覽，能同時提高局部修改的可控性和長任務的可觀測性，且不必下載另一套大型模型。

## What Changes

- 新增 Qwen 遮罩局部重繪：以既有 Qwen Image Edit 權重、原圖、二值遮罩與 prompt 執行 edit；每個 denoising step 都以相同 sigma 的原圖 latent 鎖住黑區，最後再做逐像素 preservation fence。
- 擴充 Qwen `generate_image` 工具，使帶有來源圖與 `mask_image_index` 的請求進入 masked-edit fill job，而非退回文生圖、只在輸出端裁貼，或要求使用者改用不存在的工具。
- 以 opt-in 設定讓 generate、edit、fill runner 產生 stepwise images，驗證後將最新預覽發布到 image-job snapshot；預覽失敗不得改變最終推論結果。
- 在 TUI/Web 圖片工作介面顯示最新逐步預覽，並維持既有 FIFO、取消、安全圖片服務與終態落盤契約。
- 增加不跑真模型的 command、mask 驗證、preview 單調更新、API/UI 與完成證據回歸測試。

## Capabilities

### New Capabilities

- `masked-image-editing`: Qwen latent-mask 局部重繪的輸入契約、runner 選擇、遮罩語意與失敗行為。

### Modified Capabilities

- `image-job-control`: 新增 fill mode、逐步預覽欄位、preview lifecycle 與 TUI/Web 顯示行為。
- `qwen-agent-tools`: `generate_image` 接受遮罩並只在 fill artifact 真正存在時滿足圖片效果。
- `qwen-agent-evaluation`: 固定回歸集涵蓋遮罩重繪與逐步預覽且不下載／執行真模型。
- `tui-commands`: 圖片工作清單與遮罩重繪命令公開 fill mode 和最新預覽。

## Impact

- 影響 `ccb/imagegen.py`、`ccb/imagejobs.py`、Qwen agent image bridge、TUI controller/commands、Web server/static client、設定與文件。
- 使用現有 mflux 0.19 的 Qwen Image Edit 實作與已設定的 Qwen Edit / Lightning 權重；repo-owned bridge 補上逐步 latent blending，不下載或呼叫 FLUX.1-Fill。
- Web 只服務複製進既有 conversation image store 邊界內的預覽，不暴露任意本機路徑。
- 不改變既有 generate/edit 呼叫語意；未提供 mask 的改圖仍使用 Qwen-Image-Edit。
