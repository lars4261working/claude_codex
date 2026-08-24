## Why

本機 8-step 改圖仍需約 451 秒，30-step fallback 約 2063 秒；目前這段時間只有一個無 job id 的全域 busy 回合，不能排下一張、查結構化狀態或精準取消指定工作。既有 subprocess 取消已可靠，現在應把它提升為可觀測的單工佇列，而不是讓長任務看起來像卡住。

## What Changes

- 新增 process-local、single-worker FIFO 圖片 job manager 與穩定 job id／狀態模型：`queued → running → succeeded|failed|cancelled`。
- 把文生圖與 image-to-image 都接到同一佇列；最多一個 MLX image job 同時執行，避免兩組 35–39 GB 權重競爭。
- 加入結構化 step／total／elapsed progress、queued/running 精準取消、timeout／runner failure／missing output 的終態。
- Qwen 的 `generate_image` 工具改為 submit-and-wait，仍只有在 job 成功且 artifact 存在後才滿足圖片完成契約。
- TUI 新增 `/jobs`、`/cancel [job-id|latest]`，`/image` 回報 job id 與順位；Web 新增 job submit/list/cancel API、SSE 狀態事件與工作卡片。
- 在有附圖時同時檢查 edit runner，避免把必定失敗的改圖能力交給模型。
- 保留現有同步 `imagegen.generate/edit` API 作為相容層，並讓既有 `/stop` 取消目前 running job。

## Capabilities

### New Capabilities

- `image-job-control`: 圖片 FIFO 佇列、狀態、結構化進度、等待、取消、API 與 UI 行為。

### Modified Capabilities

- `qwen-agent-tools`: 圖片效果只能由成功 job 的現存 artifact 滿足，排隊或取消不能冒充完成。
- `qwen-agent-evaluation`: 增加 job 狀態、FIFO、取消與 artifact gate 的 deterministic 回歸。
- `tui-commands`: 新增 `/jobs` 與 `/cancel`，並調整 `/image`／`/stop` 的 job 行為。

## Impact

- 新增 `ccb/imagejobs.py`，調整 `imagegen.py`、Qwen agent loop/backend、controller/commands/server/Web UI 與相關文件。
- job 只在目前 ccb process 存活；程式退出會取消 queued/running 工作，不宣稱可跨重啟續跑 denoising。
- 本 change 不平行跑多個圖片模型，也不預設開啟 stepwise preview。
- 本機 mflux Qwen-Image-Edit 目前沒有 mask conditioning；原生遮罩 inpainting 另開 `add-masked-image-edit-backend`，本 change 不用事後 compositing 冒充真正 masked inference。
