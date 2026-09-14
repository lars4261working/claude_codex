## 1. 受版本管轄的預算（`ccb/config.py`）

- [x] 1.1 `flash_next_reap` 補上 `qwen_max_tokens: 4096`，並在註解寫明它為什麼比全域
      預設大（工具輪與末輪共用同一個記憶體上限，壓小不省峰值只會讓思考吃光配額）。
- [x] 1.2 `VARIANT_LIMIT_KEYS` = 所有版本宣告過的鍵的聯集。
- [x] 1.3 `variant_settings(variant)` 回傳整組聯集：宣告值優先，其餘取 `DEFAULTS`。
      docstring 寫下踩過的坑與「這幾個鍵是版本的財產」這個取捨。
- [x] 1.4 `variant_limits()` 語意不動（該版本宣告了什麼），但不再是寫入路徑用的那個。

## 2. 記憶體事實與告知（`ccb/config.py`）

- [x] 2.1 `METAL_BUDGET_GIB = 107.5` 與 `VARIANT_PROFILES`（常駐量、實測安全點），
      與 `VARIANT_LIMITS` 分開放，因為後者會被原封不動寫進設定檔。
- [x] 2.2 `variant_profile(variant)`。
- [x] 2.3 `variant_change_notes(variant)` 產生切換告知：數字全部由 1.3／2.1 算出來，
      餘裕由 `METAL_BUDGET_GIB` 減常駐量得到，工具那句只在該版本真的關掉時才出現。
- [x] 2.4 沒有宣告上限的版本回「每一項預算已還原成預設值」——切回去會改動設定，
      沉默才是意外。

## 3. 兩條寫入路徑

- [x] 3.1 `ccb/chat/controller.py` `_write_setting()` 改用 `variant_settings()` 寫入、
      `variant_change_notes()` 告知，刪掉寫死的字串。
- [x] 3.2 `ccb/chat/server.py` `/api/settings` 同上，並加上「只有這次請求真的換了版本
      才動這組鍵」的守衛——`variant_settings()` 回完整聯集，少了守衛會讓「只改取向」
      的請求把預算全部重設。
- [x] 3.3 確認 `variant_limits` 在 `ccb/` 底下只剩 `config.py` 自己引用。

## 4. 測試

- [x] 4.1 `test_qwen_vision.py`：累積型預算仍必須嚴格小於預設；生成長度改由 envelope
      約束（`視窗 + max(末輪, 單輪) ≤ safe_request_tokens`）。
- [x] 4.2 `test_qwen_vision.py`：每個有上限的版本都要有實測記錄；PROFILES 的欄位不得
      出現在 `VARIANT_LIMIT_KEYS` 或 `DEFAULTS`。
- [x] 4.3 `test_qwen_vision.py`：`variant_settings()` 對每個版本（含拼錯與 None）都回
      完整聯集；REAP 的 `qwen_max_tokens` 不是 1024；27B 的三個版本全等於預設。
- [x] 4.4 `test_qwen_vision.py`：告知裡的數字屬於被選中的版本，REAP 不出現 96.2、
      不宣稱關掉工具；無上限版本的告知說「預設值」且不提 GiB。
- [x] 4.5 `test_prompts.py`：兩個有上限的版本互切不留殘值（直接以 1024 當回歸點）。
- [x] 4.6 `test_prompts.py`：切回 27B 每一個受管轄的鍵都回到預設，且有講。
- [x] 4.7 `test_prompts.py`：告知數字跟著選中的版本走（比對 `96.2` 而不是 `96`，
      後者會被 `4,096` 誤中）。
- [x] 4.8 `test_prompts.py`：改別的設定不動預算。
- [x] 4.9 `test_server.py`：網頁換版本寫入整組預算、告知帶該版本的數字；不含版本的
      請求不動預算；同一次請求送更大的視窗時版本的上限勝出。

## 5. 使用者現有設定

- [x] 5.1 直接修掉 `~/Desktop/ttest/.ai-shared/config.json` 殘留的
      `qwen_max_tokens: 1024`——不等使用者下一次切換，那個值下一則訊息就會再咬一次
      （沿用 `1d8f212` 對同類問題的做法）。

## 6. 結果

- [x] 6.1 全套件：`python3 tests/run_all.py` → **1144 項全綠**（`OK (skipped=1)`，
      146.981 秒），較分支點的 1130 項多 14 項。
- [x] 6.2 使用者的 `~/Desktop/ttest/.ai-shared/config.json` 已就地修正：
      `qwen_max_tokens` 1024 → 4096，其餘受管轄的鍵原本就已經是 REAP 的值。
- [x] 6.3 真機旁證（不在自動測試內）：繞過 ccb 直接打本機服務，非串流與串流拿到
      同一段文字，確認提早 EOS 與簡繁混雜是 REAP-288 4-bit 權重本身的行為，
      本變更修的是預算交接，不是模型輸出品質。
