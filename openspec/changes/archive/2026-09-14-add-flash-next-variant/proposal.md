## Why

Qwen3.8-Flash-Next（MoE，512 experts／每 token 啟用 10 個）的 MLX 4-bit 轉換版已經
下載到本機，但沒有辦法從 ccb 選用它，而且直接指過去會踩到兩個各自靜默失敗的坑。

第一個坑是 **RMSNorm 慣例不一致**。mlx-vlm 0.6.17 的 `Qwen4ExpRMSNorm` 寫死假設
checkpoint 的 norm weight 是 zero-centered（`self.weight = mx.zeros(dim)`），算的是
`y * (1 + w)`。但同一個架構在 Hugging Face 上有兩種轉換慣例，未 zero-center 的那種
（`Sawfwair/Qwen3.8-Flash-Next-MLX-4bit`，2026-08-29 實測 norm weight mean≈0.89~1.00）
套進去會變成每層 `y * 1.97`，48 層累積後輸出全是亂碼——**而且沒有任何錯誤訊息**：
權重以 `strict=True` 完整載入、3743 個 key 一一對應、0 missing／0 unused，
生成速度也正常（31 tok/s），只有內容是垃圾。

第二個坑是 **per-module 量化設定的 key 對不上**。該 checkpoint 的 `config.json` 用
`...ngram_embedding.shard_0` 命名，而 mlx-vlm 的模組路徑是
`...ngram_embedding.shards.0`，128 個條目零交集，於是那張 160 寬的 n-gram 表會退回
全域的 group_size 64，載入直接以 `ValueError: last dimension needs to be divisible by
the quantization group size 64` 失敗。

第三件事是 **它的記憶體量級跟 27B 完全不同**。權重載入就佔 96.2 GiB，而這台機器的
Metal 建議上限是 107.5 GiB。實測 context 4,011 tokens 峰值 102.46 GiB、8,010 tokens
106.14 GiB（只剩 1.4 GiB），16,000 tokens 直接 Metal OOM。ccb 目前預設在 90,000
tokens 才觸發壓縮，沿用那個設定切過去必定撞牆，而 Metal OOM 會讓整個 server 掛掉，
不是這一回合失敗而已。

## What Changes

- 在權重版本清單加入 `flash_next`，TUI 設定浮層與網頁設定面板都選得到，路徑由新的
  `qwen_flash_next_path` 指定。
- 把「權重版本 → 路徑設定 key」收斂成 `backends.MODEL_VARIANTS` 單一來源，TUI 的
  「尚未找到模型目錄」標註與網頁的 `qwen_model_variants` 都改讀它，不再各自寫死清單。
- 新增 `ccb/chat/vlm_launcher.py`：mlx_vlm.server 不再直接啟動，而是經過這支由
  `qwen_vlm_python` 執行的啟動器。它讀 checkpoint 自己的 norm weight 判斷該用哪種
  RMSNorm 慣例，需要時才 monkeypatch，其餘參數原樣轉發。判斷依據是權重而不是模型
  名稱，所以上游之後修正慣例、或換成別人的轉換版，都不需要再改 ccb。
- 新增 `config.VARIANT_LIMITS`：切到會撞牆的權重版本時，一併把上下文視窗收到 6,000
  tokens、末輪生成上限收到 2,048，並在 TUI 與網頁明講改了什麼、為什麼。沒有列在
  表裡的版本完全不動使用者的設定。

## Capabilities

### New Capabilities

- `qwen-local-weights`：本機權重版本的選用、路徑解析、runtime 慣例偵測，以及某些
  版本必須連帶收緊的上下文預算。

## Out of Scope

- 不處理 `Sawfwair` 以外的 Flash-Next 轉換版（`Vontra`、`pipenetwork` 等）。慣例偵測
  是照權重判斷的，理論上通吃，但沒有下載那些權重實測過，不宣稱支援。
- 不調整 mlx-lm 那條路。`qwen4_exp` 至今沒有進入任何 mlx-lm 發行版，`qwen_server`
  設成 `mlx_lm` 時選這個版本仍然起不來。
- 不為這顆模型改 agent 迴圈的工具預算。6,000 tokens 的視窗扣掉工具 schema 之後，
  agent 用途基本上不實用，這是模型尺寸的結果，不是這次要解的問題。
