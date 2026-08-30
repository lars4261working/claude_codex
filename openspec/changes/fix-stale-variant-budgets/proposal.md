## Why

切換本機權重版本時，只有**新版本自己宣告過的**預算鍵會被寫入。沒宣告的鍵原封不動
留著上一個版本的值，而且沒有任何介面看得出來。

2026-08-30 在這台機器上抓到的實例（使用者的 `.ai-shared/config.json`）：

```
qwen_model_variant   = 'flash_next_reap'
qwen_final_max_tokens = 4096      ← REAP 宣告的
qwen_max_tokens       = 1024      ← flash_next 宣告的，換版本時沒人清掉
```

`VARIANT_LIMITS["flash_next"]` 有 `qwen_max_tokens: 1024`，`flash_next_reap` 沒有這個
鍵，於是從前者切到後者時 1024 留了下來。後果不是「設定看起來怪」而已：

- 本機模型服務是以 `--max-tokens 1024` 啟動的（`ccb/chat/backends.py:771` 讀同一個鍵）。
- 開著思考的回合，1,024 tokens 全被思考吃光。軌跡
  `ttest/.ai-shared/chat/traces/ac13e30e7d16/turn-05facfcf7a917b0c58466461b2afa87a.jsonl`
  第二輪：`finish_reason="length"`、`text_chars=0`——一個字都沒寫就撞上限。
- 續寫機制因此接在一個空白開頭後面，模型只能硬掰，寫出整段自我矛盾的程式碼分析
  （「公式完全寫反 ← 錯！」下一行「這其實是對的寫法」）。

反方向更嚴重：切回 27B 時 `variant_limits()` 回空 dict，什麼都不寫，於是 flash_next
的 6,000 視窗、關掉的工具、6 輪上限**全部留著**。使用者以為換回大模型了，實際上還
鎖在另一顆模型的枷鎖裡。現行規格把這個行為寫成刻意設計（「切回沒有宣告上限的版本
→ 使用者自己的上下文設定保持不變」），本變更推翻它：那條規則的前提是「這些鍵屬於
使用者」，但它們實際上是被版本寫的，使用者從來沒有機會擁有它們。

第三件事：切換時的告知文字在 TUI 與網頁各寫死一份，內容是完整版 Flash-Next 的
「96 GiB、只剩約 11 GiB、工具與可寫 worker 關閉」。切到 REAP-288（常駐 68 GiB、
餘裕 39 GiB、工具開著）照樣跳這段——使用者被告知的每一個數字都是錯的。

## What Changes

- 把「受版本管轄的預算鍵」定義成所有版本宣告過的鍵的**聯集**，切換版本時整組寫入：
  有宣告的用宣告值，沒宣告的還原成預設值。
- `flash_next_reap` 補上 `qwen_max_tokens: 4096`，與它的末輪上限一致。
- 版本的記憶體事實（常駐量、實測安全點）搬進 `VARIANT_PROFILES`，與會被寫進設定檔的
  `VARIANT_LIMITS` 分開；切換告知由這兩者算出來，TUI 與網頁共用同一份措辭。
- 生成長度改由「視窗＋一次生成 ≤ 該版本實測安全點」約束，取代原本的「一定要比全域
  預設小」——後者對 REAP 是錯的線，它的餘裕放得下比預設更大的生成上限。
- 網頁設定路徑加上守衛：只有這次請求真的換了版本才動這組鍵。

## Capabilities

### Modified Capabilities

- `qwen-local-weights`：版本切換從「疊加宣告的子集」變成「整組取代」；切換告知從
  寫死字串變成由該版本的實測數字產生。

## Impact

- 程式：`ccb/config.py`（`VARIANT_PROFILES`、`VARIANT_LIMIT_KEYS`、`variant_settings`、
  `variant_profile`、`variant_change_notes`）、`ccb/chat/controller.py`（`_write_setting`）、
  `ccb/chat/server.py`（`/api/settings`）。
- 設定檔：切換版本現在會寫入 9 個鍵而不是 2～8 個。**行為改變**：受版本管轄的鍵不再
  是使用者的財產，繞一趟有上限的版本再切回來會拿回預設值，而不是留著自己調過的值。
  這是刻意的取捨，理由見 design.md。
- `variant_limits()` 保持原語意（該版本宣告了什麼），只是不再是寫入路徑用的那一個。
