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

## 啟用與實際派送

```sh
ccb chat --model-capabilities observe
ccb tui --job-runtime enforce --tool-registry enforce --model-capabilities enforce
```

啟動參數只影響該次服務，不寫回專案設定。持久設定使用原有 config 管理入口的 `model_capabilities_mode`；合法值為 `legacy`、`observe`、`enforce`，預設仍是 `legacy`。

| 模式 | 真正送出的請求 | 能力與 UI |
|---|---|---|
| legacy | 原設定與既有派送 | 提供能力預覽，保留原選項 |
| observe | 只送原請求一次 | 比較 profile 的 model/effort/template/tokenizer/output；保留原選項 |
| enforce | 依回合凍結的 profile 派送 | 限制已知不支援的選项，顯示舊設定回退原因 |

engine 在路由確定後、壓縮和 backend 啟動前凍結設定與 profile。回合中改設定只影響下一回合；token helper 與模型請求共用權重、runtime 和 template identity。Claude/Codex 仍由原生 CLI 管理認證、session/resume，拒絕參數時回報原錯誤，不偷偷重試另一模型。

Web `/api/capabilities`、設定頁、model/effort 選單與 TUI `/effort`、Ctrl+P、`/settings`、`/status` 共用 catalog。`ccb status`、`ccb tools` 也提供能力來源。UI 會分開顯示當前回合 revision 與下一回合設定；未知原生模型的安全 enum 保留為「支援未驗證」，default 是省略 override，並非關閉思考。

Qwen thinking-off 與最後回答不送 `reasoning_effort`。實作時發現基準版摘要其實可能繼承 thinking-on，因此在 enforce 明確將 summary/classifier profile 設為 thinking-off；observe 保留原請求並回報此差異。摘要有獨立 profile，不沿用主回答的目的與輸出限制。

已知圖片不支援會在載入模型前拒絕；已知工具限制也在派送前處理。已知 exact token 超過有效輸入上限時拒絕；缺精確計數時仍標示原有字元估算。這次沒有更換 token 算法、圖片歷史計數或 vision digest，因此不能把文字 template 計數稱為完整視覺 token 保證。模型宣告 context、本機安全 request 上限與歷史 RAM 數字分開顯示。

observer 只記錄允許欄位的差異名稱與 hash，最多保留 32 則回合診斷；不把 prompt、憑證或完整 argv 寫進可分享結果。能力 metadata 及 template 以有界 regular-file reader 讀取，FIFO、symlink 與超限檔案不能阻塞讀取。

## 驗收與回退

M2 全套回歸：1285 tests，1281 passed，4 skipped，216.187 秒。另以真正 `bin/ccb`、HTTP/SSE、PTY 和瀏覽器操作驗證五種 Qwen variant、原生模型 effort 選項、草稿保留及手機寬度；模型端全部使用假 CLI/HTTP，不計真模型試驗。

五種 variant 的 observe/enforce 演練都核對實際 wire、revision、設定完整重設與 Job 釋放，再停服務，用從 S foundation bundle 還原的舊版讀取同一對話並成功派送。原生相容驗證另核對 28 組 argv/resume 基線；沒有遷移 native config/session 或權重。

回退前先讓 active turn 完成或取消並清理，再以 `--model-capabilities legacy` 重啟。完整程式回退可從 `checkpoint/harness-m1-20260906` 或 `checkpoint/harness-s-foundation-20260906` 建立另一個 checkout，不需清除現有工作。完整步驟见[回退手冊](plans/harness-evolution-20260906/rollback.md)，證據见[模型驗收紀錄](benchmarks/model-capabilities-v1/README.md)。

## M1 相容基線

`tests/fixtures/model-profiles-v1.json` 保存 S foundation `d1d08ea` 的 28 組原生 argv（含 resume）、16 組 LM/VLM template wire 與五種版本完整預算。SHA-256：`4387755ea41c872bb9e01cffa0da1a324a460ec13fed722d1a0cd618443bc93a`。

盤點時本機 `claude --version` 為 2.1.263，`codex --version` 為 0.153.4；僅確認介面版本，不等同逐模型能力或品質驗證。所有相容測試使用本機假 CLI/HTTP；沒有真模型推論。
