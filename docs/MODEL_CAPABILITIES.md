# 模型能力與派送契約

`ccb/model_profiles.py` 分開模型宣告、傳輸層能力、本機資源預算與 immutable 回合快照。`legacy` 是預設；新能力 metadata 不修改 Claude/Codex 原生設定、登入或 session，也不下載或載入模型來探測能力。

每個 fact 保留 `verified`、`declared` 或 `unknown`、來源與單位。雲端模型 context、圖片能力及目前 runtime version 沒有證據時保持 unknown；既有 effort 白名單代表 ccb 原有 CLI 介面，不能證明任意雲端模型都接受該值。原生 default 省略 override；Qwen thinking 關閉時省略 reasoning_effort。

本機 context token cap 取模型、runtime、本機安全 request budget 的交集，先預留單次 output。字元預算獨立保留，不轉成假精確 token。Flash-Next 關閉 tools/worker，REAP 與 original 的切换重設完整 `VARIANT_LIMIT_KEYS`。記憶體數字來自既有 M5 Max / 128 GiB profile，並非本次新 benchmark；沒有數字的版本保持 unknown。

## 安全 metadata

`model_capability_metadata` 可指定絕對路徑的 JSON regular file，最多 64 KiB、128 條；不接受 symlink、未知版本、import、argv、env 或未知欄位。無效資料有可見原因並沿用既有介面預設。

```json
{"schema_version":1,"models":[
  {"backend":"codex","model":"my-model","efforts":["","low","high"],
   "source":"local declaration"}
]}
```

允許的欄位：backend/model、variant/runtime、efforts、image_input/tools、context_tokens/output_tokens、runtime_fingerprint/weights_fingerprint、source/declared_at。自訂資料只能縮限後端既有 effort 集合，不能擴張傳輸層不支援的功能。可選 fingerprint 不吻合時不採用舊條目。資料永遠標 declared，不能自行宣告 verified。

權重 fingerprint 使用小型 metadata hash 與最多 256 份 safetensors 的檔案 stat；不讀取數十 GB 權重，不宣稱完整內容校驗。tokenizer/template/runtime identity 分別記錄；修改模板或 runtime 會產生不同 revision。Python venv 路徑保留，不解析成失去套件環境的底層 executable。

## M1 相容基線

`tests/fixtures/model-profiles-v1.json` 保存 S foundation `d1d08ea` 的 28 組原生 argv（含 resume）、16 組 LM/VLM template wire 與五種版本完整預算。SHA-256：`4387755ea41c872bb9e01cffa0da1a324a460ec13fed722d1a0cd618443bc93a`。

盤點時本機 `claude --version` 為 2.1.263，`codex --version` 為 0.153.4；僅確認介面版本，不等同逐模型能力或品質驗證。所有相容測試使用本機假 CLI/HTTP；沒有真模型推論。
