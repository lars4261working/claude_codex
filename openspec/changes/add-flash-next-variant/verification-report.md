# 驗證報告

環境：M5 Max／128 GiB／macOS 25.4，MLX 0.32.1，mlx-vlm 0.6.17（本次從 0.6.15 升上去）。
模型：`Sawfwair/Qwen3.8-Flash-Next-MLX-4bit`，131 個分片、97.55 GiB payload。

## 自動測試

`python3 tests/run_all.py`：**1087 項全綠**（`OK (skipped=1)`，148.807 秒）。
本次新增 26 項，變更前基線為 1061 項。

## 根因是怎麼定位的

按這個順序排除，每一步都留了證據，因為前三項全部指向錯誤方向：

1. **不是下載損毀。**抽驗 4 個分片（含最大與最末）的 sha256 與 byte_count，全部相符。
2. **不是記憶體不足。**載入只花 15.4 秒、active 96.2 GiB，失敗發生在 0 秒內、記憶體
   完全沒動。
3. **不是 chat template。**改用會套 template 的 CLI 路徑重跑，輸出一字不差地同樣是亂碼。
4. **不是權重沒載到。**攔截 `load_weights` 比對 key 集合：`strict=True`、3743 個
   key 一一對應、0 missing／0 unused。
5. **不是 n-gram hash seed。**`TextConfig.seed` 預設 1234 而 checkpoint 沒有 `seed`
   欄位，看起來很可疑，但把它改成 0 之後輸出**完全相同**——因為
   `layer_multipliers` 是從 checkpoint 載入的參數，seed 只是重算時的預設值。
6. **是 RMSNorm 慣例。**實測 checkpoint 的語言層 norm weight：
   `layers.0.linear_attn.norm.weight` mean=+0.9668、`layers.1` mean=+1.0031、
   `attn_hyper_connection.hc_norm` mean=+0.9364——全部接近 1，未 zero-center。
   而上游算的是 `y * (1 + w)`，等於每層放大約 1.97 倍。把該行改成 `y * w` 之後，
   同一份權重立刻回到正常輸出。

## 修復前後

同一個 prompt（`用一句話說明什麼是混合專家模型(MoE)。`）：

- 修復前：`|aWhat a，Markdown使用ROT与|用户文章`
- 修復後：`混合專家模型（MoE）是一種將大型神經網絡拆分為多個專門化的「專家」子網絡，
  並透過路由機制動態選擇少數幾個專家來處理每個輸入，從而以較低的計算成本實現更大
  模型容量與效率的架構。`

另外兩題也確認正常：費氏數列題回出結構化 Markdown 與正確的迭代實作，
「台灣的首都」回「台北」。

## 記憶體曲線

| context | 峰值 | 結果 |
|---|---:|---|
| 4,011 tokens | 102.46 GiB | 可行 |
| 8,010 tokens | 106.14 GiB | 可行，距 Metal 上限僅 1.4 GiB |
| 16,000 tokens | — | Metal OOM（`kIOGPUCommandBufferCallbackErrorOutOfMemory`） |
| 32,000 tokens | — | Metal OOM |

`VARIANT_LIMITS` 因此取 6,000／2,048：最壞約 8,048 tokens，落在實測可行的那一點。

## 端到端

用 `backends.py` 真正組出來的那條指令啟動：

- launcher 輸出 `[ccb] 這份 checkpoint 的 norm weight 未 zero-center，已改用 y*w`
- server 15.0 秒就緒，`/v1/chat/completions` 回出正確中文，SIGTERM 關閉乾淨
- decode 約 31 tok/s（比 27B MLX 6-bit 的 23.7 快，因為每 token 只啟用 512 experts 中的 10 個）

## 回歸

- 同一支 launcher 跑 Qwen3.8-27B MLX 6-bit：6.0 秒就緒、輸出正常，且 launcher
  **完全沒有輸出任何 patch 訊息**，確認 `qwen3_5` 架構不受影響。
- 升級 mlx-vlm 前先在隔離 venv 用 0.6.17 跑過 27B MLX 6-bit，確認無回歸才升級 ccb 的
  venv；mlx 維持 0.32.1 未動。

## 顯示層（使用者回報後補的一輪）

使用者回報「設定裡選了 Flash-Next，但畫面到處還是 27B，Ctrl+P 也只有 27B」。
查證後確認**設定其實一直是成功的**——`~/Desktop/ttest/.ai-shared/config.json` 有
`"qwen_model_variant": "flash_next"`、`"context_window_tokens": 6000`、
`"qwen_final_max_tokens": 2048`，路徑也解析到真實存在的 Flash-Next 目錄。問題全部
在顯示層：五個地方各自寫死 `Qwen3.8-27B`。

最嚴重的一處是載入提示：原本的分支是「`original` 就印 27B BF16，否則印
`Qwen3.8-27B MLX {8-bit or 6-bit}`」，`flash_next` 會掉進 else 並被判成 `6-bit`，
於是一顆 98 GB 的 MoE 模型被顯示成「Qwen3.8-27B MLX 6-bit」。

修正後以使用者的真實設定驗證：

```
$ ccb status
預設模型          claude=CLI 預設  codex=CLI 預設  qwen=Qwen3.8-Flash-Next MLX 4-bit
Qwen 本機後端     可用  版本=flash_next
                  model=/Users/lars/Desktop/LLM類/LLM/Qwen3.8-Flash-Next-MLX-4bit
                  python=/Users/lars/Desktop/LLM類/mlx-vlm/bin/python
```

`ccb status` 的本機後端檢查原本固定看 `qwen_model_path` 與 `qwen_python`，切到
別的版本之後等於沒檢查；現在看目前版本的路徑，runtime 也跟著 `qwen_server` 走
（上面的輸出正確指向 mlx-vlm 的 python 而不是 mlx-lm 的）。

## 後端一直載入原檔（追問時才發現）

使用者追問「切到 Qwen 要顯示是哪一個模型」，狀態面板露出 `Qwen 模型：.../Qwen3.8-27B`
——但設定裡的版本是 `flash_next`。追下去才發現**前面幾輪修的全部只是顯示層**：後端拿到
的不是完整設定，而是 `engine.py`／`router.py`／`compact.py` 各自明確列舉的 key 白名單，
而 `qwen_model_variant` 與三個版本路徑都不在裡面。後端於是只看得到 `original`，不管 UI
選了什麼都載入原檔。

先前那次「端到端」驗證是直接呼叫 launcher 的，剛好繞過 engine 這條路，所以沒抓到。

三處白名單改成展開 `"qwen_model_variant", *MODEL_VARIANTS.values()`，另外兩處同源問題
一併修掉：送給 mlx_vlm 的 `model` 欄位、以及 `tokens.py` 的 tokenizer 路徑，兩者原本都
寫死 `qwen_model_path`。tokenizer 那個尤其隱蔽——不同版本的 chat template 不一定相同，
用原檔的 tokenizer 去數別的模型會讓 context 預算失準，而且不會有任何錯誤。

以使用者的真實設定驗證（當時已切到 `mlx_8bit`）：

```
後端收到的 variant : mlx_8bit
後端解析的權重路徑 : /Users/lars/Desktop/LLM類/LLM/Qwen3.8-27B-MLX-8bit（存在）
tokenizer 權重     : /Users/lars/Desktop/LLM類/LLM/Qwen3.8-27B-MLX-8bit
兩者一致           : True
```

擋住再漏的測法只有一種：實際送出一回合，斷言後端收到的 options 解析出來的版本與權重
路徑就是使用者選的那一個。靜態檢查 key 清單擋不住這類問題。

## 把使用者的機器 OOM 到重開機

權重終於載對之後，使用者跟 Qwen 說了一句話，**整台機器失去回應並重開**。

原因是上限收得不完整。`context_window_tokens` 只管自動壓縮的觸發點（對話歷史），
但 agent 迴圈另外吃 `qwen_context_chars`（預設 80,000 字元）、工具結果吃
`qwen_tool_budget_chars`（預設 400,000 字元），而該使用者的 `qwen_max_iterations`
是 0——「不限輪數」。單次請求實際塞進模型的量遠超那個 6,000 的視窗。

事發後該專案的設定實測值：

```
qwen_context_chars     = 80000     ← 沒收
qwen_tool_budget_chars = 400000    ← 沒收
qwen_tool_output_chars = 20000     ← 沒收
qwen_max_iterations    = 0         ← 不限輪數
qwen_tools             = True      ← 工具 schema 本身就吃掉僅剩的空間
context_window_tokens  = 6000      ← 只有這一個收了
```

`VARIANT_LIMITS` 現在涵蓋每一個會累積進單次請求的預算，並關閉工具與可寫 worker；
使用者現有的設定也直接套上新上限，不等他下次切換。

這件事的教訓寫進測試：不只斷言個別數值，而是斷言「每一個會累積進請求的預算鍵都在
limits 裡」、「輪數不得為 0」、「每個收緊值都真的小於預設值」。單看某一個鍵有沒有被
收，擋不住這類問題。

## REAP-288 驗收（2026-08-30）

下載 69.23 GiB／131 分片，重試 5 次自動接回。五關驗收：

| 關卡 | 結果 |
|---|---|
| 完整性 | 131/131 分片、68.5 GiB，清掉 780 MB 中斷殘骸 |
| n-gram 命名 | 已對上模組路徑（0 個舊的 `shard_N`） |
| RMSNorm 慣例 | 帶號 mean **-0.0892** → 已 zero-center，不需 patch |
| 載入 | **5.3 秒，常駐 68.46 GiB，餘裕 39.1 GiB** |
| 輸出 | 正常（完整版在這關是亂碼） |

記憶體曲線（Metal 上限 107.5 GiB）：

| context | 峰值 | decode |
|---:|---:|---:|
| 4,007 | 74.88 GiB | 29.9 tok/s |
| 8,006 | 78.63 GiB | 29.2 |
| 16,004 | 86.47 GiB | 27.7 |
| 32,000 | 104.30 GiB | 只剩 3 GiB，不採用 |

端到端（ccb 真正會下的啟動指令）：server 9.0 秒就緒、回應 2.8 秒、輸出正常，
**launcher 正確判定不需 patch**（stderr 沒有任何 `[ccb]` 訊息）。

對照完整版：同樣的 16K context 在完整版是直接 Metal OOM，這裡只用 86.47 GiB。

## 已知限制

- **完整版**在 128 GiB 的機器上只能當短對話模型用，不能開工具（REAP-288 沒有這個問題）。權重佔 96.2 GiB，
  剩下約 11 GiB 要同時容納 KV cache 與 activation；工具 schema 加系統提示就吃光了。
  切到這個版本時工具會被自動關閉，這是唯一安全的預設。
- `qwen4_exp` 至今沒有進入任何 mlx-lm 發行版，`qwen_server` 設成 `mlx_lm` 時這個版本
  仍然起不來。
- 只驗過 `Sawfwair` 這一份轉換版。慣例偵測是照權重判斷的，理論上通吃 `Vontra`／
  `pipenetwork` 等版本，但沒有下載實測過，不宣稱支援。
