## 1. 權重版本清單收斂成單一來源

- [x] 1.1 在 `backends.py` 建立 `MODEL_VARIANTS`（版本 → 路徑設定 key），`_model_variant()` 的白名單與 `_qwen_model_path()` 的查表都改讀它。
- [x] 1.2 `config.py` 新增 `qwen_flash_next_path`，並把 `qwen_model_variant` 的註解補上第四個選項與「預算要另外收緊」的理由。
- [x] 1.3 `server.py` 的 `qwen_model_variants` 改用 `MODEL_VARIANTS` 產生，刪掉本地重複的 `variant_paths`；`_ENUMS` 加入 `flash_next`。
- [x] 1.4 `controller.py` 的 `_SETTINGS`／`_VALUE_LABEL` 加入 `flash_next`，並把「尚未找到模型目錄」的判斷從寫死的兩個版本改成查 `MODEL_VARIANTS`。
- [x] 1.5 `static/index.html` 的權重下拉加入對應選項。
- [x] 1.6 測試：每個版本都解析到自己的路徑 key、沒有兩個版本共用同一個 key、每個 key 都有預設值。

## 2. 依 checkpoint 偵測 RMSNorm 慣例

- [x] 2.1 新增 `ccb/chat/vlm_launcher.py`：解析 `--model`、讀 config 判斷架構、抽樣 norm weight 取 |mean| 中位數、必要時 monkeypatch `Qwen4ExpRMSNorm`，其餘參數原樣轉發給 `mlx_vlm.server`。
- [x] 2.2 只讀 index 指到的那一個分片，不把整個模型讀進來；取樣上限 8 個張量。
- [x] 2.3 讀不到 config／權重／沒有 mlx 時一律回 None 並沿用上游行為，錯誤寫到 stderr 不擋啟動。
- [x] 2.4 `backends.py` 的 mlx_vlm 啟動指令改走 launcher，並在註解說明為什麼不直接 `-m mlx_vlm.server`。
- [x] 2.5 測試：`--model` 的三種形式（空白分隔、等號、缺少）與尾端懸空不 IndexError；非 `qwen4_exp` 架構直接略過；config 缺失或壞掉不算錯誤；門檻值落在兩種慣例之間。

## 3. 過大版本的上下文預算

- [x] 3.1 `config.py` 新增 `VARIANT_LIMITS` 與 `variant_limits()`，把 6,000／2,048 這兩個數字的實測依據寫進註解。
- [x] 3.2 `controller.cycle_setting()` 切換版本時一併套用上限，並用第二則通知說明改了什麼與原因。
- [x] 3.3 `server.update_settings()` 同樣套用，且刻意覆蓋同一次請求裡衝突的 `context_window_tokens`。
- [x] 3.4 測試：切到 `flash_next` 會寫入兩個上限且有告知；切到 27B 的版本完全不動使用者的 `context_window_tokens`。

## 4. 真機驗證

- [x] 4.1 量測記憶體曲線：4,011 tokens／102.46 GiB、8,010 tokens／106.14 GiB、16,000 與 32,000 tokens 皆 Metal OOM。
- [x] 4.2 確認 mlx-vlm 0.6.17 對現有 Qwen3.8-27B MLX 6-bit 沒有回歸後，才把 ccb 的 mlx-vlm 從 0.6.15 升上去（mlx 維持 0.32.1）。
- [x] 4.3 端到端跑 ccb 真正會下的那條啟動指令：launcher 正確判定未 zero-center 並套用 patch、server 15 秒就緒、請求回出正確中文、關閉乾淨。
- [x] 4.4 補上模型目錄 `config.json` 的 128 個 `shards.N` 量化別名（原檔備份為 `config.json.orig`）。
- [ ] 4.5 未做：`Vontra`／`pipenetwork` 等其他 Flash-Next 轉換版沒有下載實測，不宣稱支援。

## 5. 顯示層跟著權重版本走

使用者回報「設定裡選了 Flash-Next，但畫面到處還是 27B，Ctrl+P 也只有 27B」。查下去
設定其實寫入成功（`qwen_model_variant=flash_next`、視窗已收到 6000），**是顯示層五個
地方各自寫死 `Qwen3.8-27B`**。最糟的是載入提示：`flash_next` 會掉進 `bits = "6-bit"`
的分支，被顯示成「Qwen3.8-27B MLX 6-bit」——那是另一顆模型的名字。

- [x] 5.1 `backends.py` 新增 `VARIANT_DISPLAY`（版本 → 顯示名稱＋磁碟量）與 `variant_display()`／`variant_model_name()`，作為 UI 顯示名稱的唯一來源。
- [x] 5.2 載入提示改用它，不再依 `variant == "original"` 分兩支寫死字串。
- [x] 5.3 TUI 狀態列（`controller.py`）改用它，不再讀 `qwen_model`。
- [x] 5.4 Ctrl+P 模型選單：`_MODELS` 移除寫死的 `"qwen": ["Qwen3.8-27B"]`，改由 `model_choices()` 動態產生一項，標示目前版本與磁碟量並指路到 `/settings`。
- [x] 5.5 網頁 `default_models.qwen`（`server.py`）與 `ccb status`（`cli.py`）同樣改用它。
- [x] 5.6 `ccb status` 的本機後端檢查改看目前版本的路徑與對應 runtime，不再永遠檢查 `qwen_model_path` 與 `qwen_python`——切到別的版本後那等於沒檢查。
- [x] 5.7 `engine.py` 送出的 model 欄位改用它，UI 顯示與實際權重不一致的洞在這裡也補上。
- [x] 5.8 測試：每個版本都有唯一的顯示名稱、`flash_next` 不含「27B」、未知版本退回 original 的名稱；模型選單反映目前版本且切換後跟著變。既有斷言改成與 `variant_model_name()` 比對，不再寫死字串。
