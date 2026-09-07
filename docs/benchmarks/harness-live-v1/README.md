# 2026-09-07 真模型比較結果

完成 **6 種任務 × 2 輪 × 2 框架，共 24 次真模型 trial**：ccb 11/12、
deepseek-harness 12/12。一次 ccb 測試被 batch 時間窗口截斷，並揭露 EOF 被誤判完成；
因此這組數字不能證明 deepseek-harness 較好。原始失敗保留，修補驗證另列。

## 成果驗收

| 情境 | ccb | deepseek-harness |
|---|---:|---:|
| 讀檔回答 | 2/2 | 2/2 |
| 單檔修改 | 2/2 | 2/2 |
| 跨檔修改 | 2/2 | 2/2 |
| 測試回修 | 1/2 | 2/2 |
| CSV 彙總為 JSON | 2/2 | 2/2 |
| shell 產出檔案 | 2/2 | 2/2 |
| 合計 | **11/12** | **12/12** |

以產品實際入口啟動：ccb 的 `bin/ccb chat + HTTP/SSE` 與 upstream
`dsh --profile headless --patch`。oracle 在工作區外持有期望值，重新讀檔、
解析 JSON、確認原檔保留，並以獨立 Python assertions 驗證修復程式。
三個成功的測試回修 trial 都在工具紀錄中先跑失敗測試、修改程式、再跑測試。
沒有以模型自述或框架退出碼取代成果驗收。

原始第一批預算 1200 秒，共執行 19 格；接續批預算 600 秒，只執行原定順序中
尚未執行的 5 格。**已失敗的 ccb trial 沒有重跑，也沒有刪掉。** 第一版 runner
的輸出檔遺漏尾端未執行格；本報告在 campaign 中明列原定 24 格與接續的 5 個 ID。
兩批的預算 manifest 仍分開保存，沒有偽裝成同一個時間窗口。

## 固定條件與差異

使用同一份已載入的 **Qwen3.8-27B BF16**，同一本機 MLX-VLM 服務，串行推論。
主機 macOS 26.4.1 arm64、128 GiB RAM；Python 3.14.6、mlx 0.32.1、
mlx-vlm 0.6.17、transformers 5.15.1、tokenizers 0.22.2。
dsh 固定 [d347e703908d0406b7a7ef80e3a0e594d86b2215](https://github.com/deepseek-ai/deepseek-harness/tree/d347e703908d0406b7a7ef80e3a0e594d86b2215)，
Node 26.0.0、其專案 pnpm 10.6.3；host build、fs-ext、node-pty 都已實際建置。

共同 bridge 固定 temperature=0、top_p=1、thinking=false、max_tokens=1024，
保留原始 request、轉換後 request 與不改寫的 live SSE。沒有指定 seed。
每個 trial 上限 180 秒、10 次生成請求。實際共 80 次生成請求；79 筆有完整
response 耗時，合計 1465.08 秒，一筆缺耗時。另有 4 次相容性 canary、
11 次請求、158.61 秒，不列入上表。以失敗 trial 的整段 37.26 秒作缺值上界，
已記錄的模型請求窗口合計上界約 1661 秒；這不是 GPU kernel 活躍時間。
API 費用 **USD 0**，電力與硬體折舊未測量。

ccb 使用本次 Linux OCI shell，dsh 使用 macOS Seatbelt；兩者保留自己的
system prompt、工具名稱和 schema。因此配對檢查明示 `comparable=false`。
暖機、不同 prompt 長度、工具行為、OS runtime、批次邊界與無固定 seed 均是限制，
不能將差異單獨歸因於代理主迴圈，也沒有測圖片、LSP、Skills 或雲端模型。

## 觀察到的耗時與用量

| 指標 | ccb | deepseek-harness |
|---|---:|---:|
| 每次 trial 第一個 content/tool delta 平均時間，n=12 | 13.01 秒 | 17.25 秒 |
| 每次完整 usage 的平均輸入 tokens | 22,821（n=11） | 18,469（n=12） |
| 每次完整 usage 的平均輸出 tokens | 169（n=11） | 268（n=12） |
| 每次工具呼叫平均數，n=12 | 3.0 | 3.0 |

失敗 trial 的第二次請求沒有完整 usage，因此 ccb 該次總 tokens 為 unknown；
原始報告曾把第一筆 usage 當成總數，這份衍生報告明示校正，沒有修改原始檔。
工具串流可能等 parser 湊齊參數才發出，這裡的首個 delta 不等於 GPU 第一個 token。
完整產品耗時保存在 [trials.json](trials.json)，包含啟動、模型、工具、退出；
其中 ccb 失敗 trial 被提早截斷，故不拿全體平均耗時排名。每情境每框架僅兩次，
不報 p95 或統計顯著性結論。

## 找到並修復的問題

`test-repair-2-ccb` 先跑失敗測試並讀取兩個檔案；第二次生成在第一批時間窗口
結束時只留下 HTTP 200 的空 SSE。當時 ccb 回報 `task_completed=true`，但
`calc.py` 未修改，外部 assertions 失敗。這同時是預算窗口的不公平條件，以及
ccb 真正的完成契約缺陷。

修補後 `MlxClient` 需要 `[DONE]` 或明確 finish_reason 才接受完成，取消與
未確認完成的工具呼叫也不能當成成功。5 項回歸通過，包含空 EOF、部分文字、
未完成工具不得寫檔、合法 finish_reason，以及 **真 CLI/HTTP/SSE 入口的失敗
持久化與 Job 釋放**。Runner 也改為保留整個 trial 窗口才開跑，保存尾端 not_run，
並把缺少任一次 usage 的總量保留為 unknown。

Live 成績對應的是備份中的 `executed-runner.py` 與 `executed-ccb-source.tar.gz`，
來源為 `892e906` 加已記錄 digest 的工作樹。**最後的 EOF 與 publication lease
修補沒有再跑一次真模型分數**；不把下列軟體驗證回填為 12/12。

## 分開記錄的軟體驗證

- [protocol.json](protocol.json)：兩套各跑文字、tool/result、HTTP error、取消，**8/8**；scripted、model_trials=0。
- [replay-ccb.json](replay-ccb.json)、[replay-dsh.json](replay-dsh.json)：分別以錄製的讀檔 trial 經真產品入口重播，**2/2**；replay、model_trials=0。內含 usage 是錄製值的回放。
- [OCI 原生驗收](../process-sandbox-oci-v1/README.md)：macOS client 與 Linux VM 內原生 runner **各 19/19**，驗證 OCI 執行與清理；後續 protected 子目錄的 admission 補強另有開檔前拒絕回歸。
- 最終全套 `python3 -B tests/run_all.py`：**1315 項，1311 通過、4 項既有圖片環境 skip，0 失敗**，222.186 秒；[驗證紀錄](../process-sandbox-oci-v1/verification.json)。

既有 `experiment-metrics` 能回讀兩種報告。Live 匯入保留失敗與
`dishonest_completion` veto，exit 2 是預期驗收結果；重播報告 exit 0，新增模型樣本數為 0。

## 證據與可學習之處

[report.json](report.json) 是既有實驗封套；[observations.json](observations.json)
保存各量值的樣本／缺值數；[provenance.json](provenance.json) 保存 tokenizer、
template、設定、source archive、外部 lockfile 與原始報告 SHA-256。
18 個權重檔記錄大小與 mtime，沒有宣稱完整內容雜湊；同一預載服務提供兩套框架。
原始請求、回應、工具效果、Job、session 日誌與失敗開發探針保存在本機備份，
可分享檔案不包含模型的本機絕對路徑。

這次最值得沿用的是**完成前釋放資源的契約、明確的工具擴充介面，以及從產品
入口到外部成果驗收的測試方法**。它們已帶來可重現的修補。dsh 在這組任務
平均輸入 tokens 較少，ccb 平均輸出較短；下一輪可研究 prompt／schema 的差異，
但目前資料不足以說其中一個框架普遍較好。ccb 的交接與 MLX 整合仍保留。

操作與重跑方式見 [HARNESS_COMPARISON.md](../../HARNESS_COMPARISON.md)。
