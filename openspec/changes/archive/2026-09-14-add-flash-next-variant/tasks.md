## 1. 權重版本清單收斂成單一來源

- [x] 1.1 在 `backends.py` 建立 `MODEL_VARIANTS`（版本 → 路徑設定 key），`_model_variant()` 的白名單與 `_qwen_model_path()` 的查表都改讀它。
- [x] 1.2 `config.py` 新增 `qwen_flash_next_path`，並把 `qwen_model_variant` 的註解補上第四個選項與「預算要另外收緊」的理由。
- [x] 1.3 `server.py` 的 `qwen_model_variants` 改用 `MODEL_VARIANTS` 產生，刪掉本地重複的 `variant_paths`；`_ENUMS` 加入 `flash_next`。
- [x] 1.4 `controller.py` 的 `_SETTINGS`／`_VALUE_LABEL` 加入 `flash_next`，並把「尚未找到模型目錄」的判斷從寫死的兩個版本改成查 `MODEL_VARIANTS`。
- [x] 1.5 `static/index.html` 的權重下拉加入對應選項。
- [x] 1.6 測試：每個版本都解析到自己的路徑 key、沒有兩個版本共用同一個 key、每個 key 都有預設值。

## 2. 依 checkpoint 偵測 RMSNorm 慣例

- [x] 2.1 新增 `ccb/chat/vlm_launcher.py`：解析 `--model`、讀 config 判斷架構、抽樣 norm weight 取中位數、必要時 monkeypatch `Qwen4ExpRMSNorm`，其餘參數原樣轉發給 `mlx_vlm.server`。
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
- [x] 5.8 測試：每個版本都有唯一的顯示名稱、`flash_next` 不含「27B」、未知版本退回 original 的名稱。既有斷言改成與 `variant_model_name()` 比對，不再寫死字串。

## 6. Ctrl+P 直接切換權重版本

5.4 把選單改成只顯示目前版本，使用者立刻回報「其他的怎麼刪了、不能用了」。那是對的
——選單被改成唯讀，等於少了一個入口。原本那兩項（「Qwen · 預設」「Qwen · Qwen3.8-27B」）
其實也切不了版本（兩項都指向同一份設定），所以正確的修法不是還原，是讓選單真的能選。

- [x] 6.1 `model_choices()` 的 Qwen 段列出**全部**權重版本，每項帶顯示名稱與磁碟量，目前選用的標 `●`，權重目錄不存在的標「尚未下載」。
- [x] 6.2 `apply_choice()` 收到 Qwen 版本時直接寫設定而不是塞進 `self.model`：權重版本不是模型名稱，塞進去會污染狀態列與對話檔記住的 UI 狀態。
- [x] 6.3 把設定寫入與通知抽成 `_write_setting()`，設定浮層（`cycle_setting`）與 Ctrl+P 共用同一條路，上下文上限的套用與告知不會有兩套行為。
- [x] 6.4 Claude／Codex 的既有行為不受影響：它們的 `model` 欄位仍然是模型名稱。
- [x] 6.5 測試：選單列出每一個版本、只有一項被標 `●` 且與實際載入的一致、權重缺席時標「尚未下載」、從選單選版本會連帶套用上下文上限且 `self.model` 保持空、選雲端模型仍照舊設定模型名稱。

## 7. 後端其實一直載入原檔（最嚴重的一個）

使用者追問「切到 Qwen 要顯示是哪一個模型」時，狀態面板露出 `Qwen 模型：.../Qwen3.8-27B`
——版本明明是 `flash_next`。查下去發現**後端拿到的不是完整設定，而是一份明確列舉的
key 白名單**，`qwen_model_variant` 與三個版本路徑全都不在裡面。於是後端只看得到
`original`，不管 UI 選了什麼都載入原檔。第 1～6 節做的全部只影響顯示，實際載入的權重
從頭到尾沒變過。先前的端到端驗證直接呼叫 launcher，剛好繞過了這條路。

- [x] 7.1 `engine.py`、`router.py`、`compact.py` 三處白名單改成展開 `"qwen_model_variant", *MODEL_VARIANTS.values()`，未來新增版本不會再漏。
- [x] 7.2 `backends.py` 送給 mlx_vlm 的 `model` 欄位改用 `_qwen_model_path(cfg)`；原本寫死 `qwen_model_path`，等於請求裡指回原檔。
- [x] 7.3 `tokens.py` 的 tokenizer 路徑改用目前版本：不同版本的 chat template 不一定相同，用原檔的 tokenizer 去數別的模型會讓 context 預算失準。
- [x] 7.4 狀態面板的「Qwen 模型」改顯示版本名稱與該版本的實際路徑。
- [x] 7.5 切換到 Qwen 時要講出載入的是哪一顆：`/qwen`（`set_mode`）與 Ctrl+P（`apply_choice`）都帶上版本名稱與磁碟量；`/model` 在 Qwen 模式下改為說明「模型由權重版本決定」而不是默默設一個沒有作用的名稱。
- [x] 7.6 測試：實際送出一回合，斷言後端收到的 options 解析出來的版本與權重路徑就是使用者選的那一個——這是唯一能擋住白名單再漏的測法。

## 8. 只收一個預算不夠——把使用者的機器 OOM 到重開機

修好第 7 節、權重真的載對之後，使用者跟 Qwen 說了一句話，**整台機器失去回應並重開**。

第 3 節只收了 `context_window_tokens`，但那個值只管自動壓縮的觸發點（對話歷史）。
agent 迴圈另外吃 `qwen_context_chars`（預設 80,000 字元）、工具結果吃
`qwen_tool_budget_chars`（預設 400,000 字元），而使用者的 `qwen_max_iterations` 是
0——那是「不限輪數」。三者疊起來，單次請求塞進模型的量遠超那個 6,000 的視窗。

- [x] 8.1 `VARIANT_LIMITS` 補上 `qwen_context_chars`、`qwen_tool_budget_chars`、`qwen_tool_output_chars`、`qwen_max_tokens`、`qwen_max_iterations`（後者不得為 0）。
- [x] 8.2 一併關閉 `qwen_tools` 與 `qwen_writable_workers`：光是工具 schema 加系統提示就吃掉僅剩的空間，扣掉之後這顆模型在 128 GiB 的機器上沒有可用的對話空間。
- [x] 8.3 切換通知改成講清楚關了什麼、以及後果是「拖垮整台機器」而不只是這回合失敗。
- [x] 8.4 立即把使用者現有的設定套上新上限，不等他下次切換——舊設定留在那裡就會再炸一次。
- [x] 8.5 測試：每一個會累積進單次請求的預算鍵都要在 limits 裡、輪數不得為 0、工具必須關閉、每個收緊值都真的小於預設值（否則等於沒收）。

## 9. REAP-288 版本（已下載、已驗收、已取代完整版）

完整版在 128 GiB 上只剩 11 GiB 餘裕、必須關工具，實用性很低。上游有一份 REAP 剪枝版
（`sh0wie/Qwen3.8-Flash-Next-REAP-288-MLX-4bit`，每層 288／512 個 expert，routing 寬度
不變）常駐 68 GiB，餘裕約 39 GiB，工具可以開。它另外**把我們自己挖出來的兩個缺陷都修好
了**：RMSNorm 已 re-center 成 runtime 期待的慣例、n-gram 張量已改名對上模組路徑，所以
stock mlx-vlm 直接載得起來——我們的 launcher 會照權重判定「已 center」而不 patch，正是
依資料判斷的設計要的結果。

- [x] 9.1 註冊 `flash_next_reap` 版本：路徑、顯示名稱、TUI／網頁選項。因為版本清單早已
      收斂成單一來源，只有 `index.html` 的下拉需要手動加一行，測試完全不必改。
- [x] 9.2 先放一組**推算的**上下文上限（見 `VARIANT_LIMITS` 註解），工具不關——68 GiB
      的餘裕放得下工具 schema。
- [x] 9.3 下載完成（69.23 GiB／131 分片）。第一次嘗試卡在 Xet 協商——8 個 chunk 全停在
      0 bytes、8 分鐘只落地 3.6 MB；`HF_HUB_DISABLE_XET=1` 改走 `cdn.hf.co` 的
      bridge 路徑後穩定在 3–5 MB/s。下載器改成 fork+setsid 的 daemon（PPID=1），
      不再掛在 session 底下，中途斷線自動退避重連，實際重試 5 次全部接回。
- [x] 9.4 實測記憶體曲線並取代推算值：常駐 68.46 GiB、餘裕 39.1 GiB；4K/8K/16K/32K
      的峰值為 74.88／78.63／86.47／104.30 GiB。取 16,000 的視窗，工具保持開啟。
- [x] 9.5 驗收與端到端全部通過後刪除完整版的 98 GB。
- [x] 9.6 **launcher 的慣例判斷被這份權重照出兩個錯**：取絕對值平均（zero-centered
      的權重橫跨零點，取絕對值量到的是離散程度不是中心——同一批 tensor 帶號 -0.089、
      絕對值 0.549，後者越過門檻會給好權重套上 patch），以及取樣抓錯 tensor
      （`linear_attn.norm` 是 Gated 版本，兩份權重都是 +1.002，與慣例無關；而真正
      走 `(1+w)` 的 `hc_norm` 反被排除）。改成帶號平均＋八個 suffix 的白名單。
