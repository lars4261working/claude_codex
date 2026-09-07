# Qwen Agent 控制面、稽核與評估

這份文件說明 ccb 如何避免「模型明明跑過工具，下一輪卻說什麼都沒做」、
「只看路徑名稱就猜內容」及「transport 成功被誤當成任務完成」。核心修正位於
Harness，不靠模型自行記住進度：執行事實先落成 append-only trajectory，狀態、
checkpoint、完成判定、介面與匯出再由同一份紀錄投影。

## 架構與資料流

```text
使用者要求
  └─ explicit-path preflight → 最小工具包／受控 capability escalation
       └─ Qwen model message（tool call 先落盤）
            └─ tool／worker 執行（result 再落盤）
                 ├─ evidence ledger → result/process verifier → semantic outcome
                 ├─ AgentStatus → 下一次 Qwen request + TUI/Web 即時列
                 ├─ checkpoint v2 → /continue／restart reconciliation
                 └─ conversation metadata + Markdown audit export

外部檔案變更
  └─ path ownership lease + ReadVersionLedger → mutation 前重新比對／拒絕 stale write
```

主要模組：

| 責任 | 真實來源 |
|---|---|
| event、journal、blob、redaction、strict validator | `ccb/agent/trajectory.py` |
| Harness 安全點與 model/tool pairing | `ccb/agent/loop.py` |
| journal-backed AgentStatus | `ccb/agent/status.py` |
| outcome、evidence、result/process/quality verifier | `outcome.py`、`evidence.py`、`verifier.py` |
| path preflight 與 capability escalation | `capability.py` |
| checkpoint/restart reconciliation | `checkpoint.py` |
| ownership lease 與 optimistic read version | `ownership.py`、`read_versions.py` |
| prefix replay、ablation、metrics、snapshot、matrix | `evaluation.py` |
| 隱私分級 Markdown | `ccb/chat/export.py` |

每個 model tool call 會在 handler 開始前寫入；真實 settlement 必須在下一次
model request 前寫入。停止、逾時、late result、follow-up 及 descendant settlement
只在 safe point 消化。重啟後無法證明的 in-flight call 會變成
`unknown-after-restart`，不能算完成證據，必須重新觀察或執行。

## 狀態、結果與使用者可見進度

`AgentStatus` 是 Harness 從 journal 投影的有界資料，含目標/範圍、phase、模型與
工具計數、證據數、未結算 call/worker、budgets、workspace fingerprint、缺少的
效果、待問事項與排隊 follow-up。第一輪附在複製後的 current request；之後附在
最新 tool result 的 backend-safe slot，不偽造新的 user message。

TUI 與 Web 會即時顯示 journal 的 phase、模型輪數、工具次數、驗證數與待處理數。
`/status` 顯示上一回合的 durable progress、trace/turn ID、semantic outcome 與
pending work。介面分清五種終態：

- `complete`：契約效果與必要驗證都有證據。
- `partial`：有可保留成果，但仍有缺少項目。
- `stopped`：使用者停止；已完成活動仍保留。
- `blocked`：權限、能力、外部條件或可行性阻擋。
- `failed`：執行/軌跡/驗證失敗，沒有資格宣稱完成。

舊 Conversation 沒有 trace/outcome 時會明確標成「legacy／未驗證」，不會從
`ok=true` 或活動文字反推完成。

## 設定與 rollout

以下設定放在專案的 `.ai-shared/config.json`；每一項獨立驗證，字串
`"false"` 不會因 Python truthiness 意外開啟安全功能。

| 設定 | 預設 | 說明 |
|---|---:|---|
| `qwen_trajectory_journal` | `true` | 寫本機 redacted trajectory sidecar；shadow 的基礎 |
| `qwen_trajectory_enforce` | `false` | 軌跡違規 fail closed；也是主要 rollback 之前的 enable |
| `qwen_trajectory_canary_percent` | `100` | enforce 開啟後，依 conversation+prompt hash 選 0–100% turn；同一 cohort 決定固定 |
| `qwen_control_plane_rollback` | `false` | 緊急停用 enforcement/status/escalation/conflict/reviewer，但保留 journal 可讀 |
| `qwen_status_v2` | `true` | 注入並顯示 journal-backed 狀態 |
| `qwen_capability_escalation` | `false` | safe boundary 才可擴充工具，仍受 allowlist/permission/Web/runtime 限制 |
| `qwen_conflict_protection` | `false` | mutation 前做 ownership 與 read-version 比對 |
| `qwen_quality_reviewer` | `false` | 可選 reviewer adapter；初期維持關閉 |
| `qwen_trace_capture_raw` | `false` | opt-in content-addressed raw blob；可能含原始碼/憑證 |
| `qwen_trace_inline_chars` | `2000` | journal redacted preview 上限 |
| `qwen_trace_max_mb` | `256` | 單一 raw blob hard limit |
| `qwen_trace_retention_days` | `30` | 寫進每回合 retention policy metadata；目前不在背景自動刪除 |
| `qwen_export_default_mode` | `"concise"` | `/export` 未指定 mode 時使用 |

建議 rollout：

1. Shadow：`journal=true`、`enforce=false`，其餘主動控制保持各自預設；先看
   observed replay、veto 與 retention tests。
2. Component ablation：每次只切一個 flag，model、prompt/tool schema、budget、
   task 與 seed 固定。
3. Canary：guardrail 全過後設 `enforce=true`、`canary_percent=5`（或較小值）。
4. 放大：依 veto、routing correctness、latency/tokens 逐步升到 25、50、100。
5. 緊急 rollback：設 `qwen_control_plane_rollback=true`。下一回合立即回 legacy
   active controls；journal sidecar 不刪除，仍可用 diagnostic export 查原因。

回復不需要資料 migration 或模型重載。舊 conversation/checkpoint 仍可讀；
checkpoint v1 tolerant restore，新的 checkpoint 使用 v2 projection。

## 儲存、隱私與 retention

- 對話：`.ai-shared/chat/<conversation-id>.json`。
- 軌跡：`.ai-shared/chat/traces/<conversation-id>/<turn-id>.jsonl`。
- opt-in raw blob：同一 conversation 的 `blobs/<digest-prefix>/<digest-rest>`。
- journal inline payload 經 deterministic secret-key、credential、private-path、深度、
  item 與字數 redaction；大資料只留 digest/byte count/media type 與有界 preview。
- journal/blob 使用 restrictive local permissions、atomic replace 與 SHA-256 驗證；
  尾端 crash-truncated JSONL 可容忍，其他 digest/sequence 錯誤 fail closed。
- `qwen_trace_retention_days` 是可稽核的 policy metadata，不是本版的背景刪除器；
  管理者確認不再需要 audit 後，才應以明確目標人工歸檔或刪除 conversation trace。
- ccb 不會自動上傳 trajectory 或 full-local export。啟用 Web/MCP/shell 網路是另外
  的能力邊界，不會因為 journal 開啟而連網。

## Markdown 匯出

舊語法仍有效：`/export [路徑]`。新增三種明確模式：

```text
/export concise
/export diagnostic-redacted ~/Desktop/qwen-diagnostic.md
/export --mode=full-local ~/Desktop/qwen-full.md
```

| 模式 | 內容與用途 |
|---|---|
| `concise` | 對話正文、outcome、durable progress、omission 說明；省略工具細節與 thinking |
| `diagnostic-redacted` | causal span、工具名、redacted args/result、evidence provenance、prompt/version reference；不含 raw blob |
| `full-local` | 未遮罩對話、backend **實際有輸出**的 thinking、可用 tool/raw blob/verifier 記錄；顯著敏感警告 |

任何模式都不聲稱含有 API/模型未提供的 hidden reasoning；缺少時會明寫 unavailable。
輸出採 atomic replace 且 mode `0600`。`concise` 仍含使用者對話原文，並不是
匿名化格式；需要傳給別人排錯時應優先使用 `diagnostic-redacted`。`full-local`
只能留在信任的本機，不會自動上傳。

TUI/Web 收合 preview 先做字數/顯示寬度上限；展開百萬字元 payload 時只 wrap
目前 32 KiB window，提供上一頁/下一頁，不會每次 redraw 掃過整份 CJK/零寬內容。

## 停止、續跑與衝突回復

1. `/stop` 只在 safe point 結算；尚未完成的 call 得到 cancelled/pending placeholder，
   placeholder 永遠不能當證據。
2. 使用 `/status` 先看 durable progress、missing effects 與 pending work；不要從
   最後一行活動猜是否完成。
3. 有 v2 checkpoint 時用 `/continue`。已完成的 evidence 不重播；
   `unknown-after-restart` 會重新觀察/執行。
4. 同一路徑被另一個活躍 task claim、或檔案在 read 後被外部修改時，mutation
   在 overwrite 前被拒絕並顯示 conflict identity。重新讀檔、確認新版本後再做。
5. worker publication 會重新驗 base/scope/read version，並在 combined semantic
   validator 失敗時 rollback；late/stopped bundle single-use 地拒絕，不能重播。

## 評估與可重現指令

離線 evaluator 不會自行載入 54 GB Qwen 或呼叫付費模型：

```bash
# 兩份觀察到的失敗：只評第一個錯誤決策
python3 -B scripts/evaluate_qwen_control_plane.py replay \
  --workspace /Users/lars/Desktop/ttest

# 系統 prompt、AgentStatus template、read-pack schema 的版本化 snapshot
python3 -B scripts/evaluate_qwen_control_plane.py snapshot

# 聚合已記錄的 RunRecord
python3 -B scripts/evaluate_qwen_control_plane.py metrics runs.json --k 5

# 驗證 baseline/treatment 只差一個 flag，再聚合 paired records
python3 -B scripts/evaluate_qwen_control_plane.py ablation ablation-plan.json

# component ablations 通過後，聚合 old/new Harness × Qwen/strong-model 2×2
python3 -B scripts/evaluate_qwen_control_plane.py matrix matrix-plan.json

# 從 bin/ccb 啟動真 HTTP/SSE、工具、檔案及圖片交付；模型使用本機 fixture
python3 -B scripts/evaluate_qwen_control_plane.py entrypoints --list
python3 -B scripts/evaluate_qwen_control_plane.py entrypoints \
  --case read --case mcp --case image --output entrypoints-run-001.json

# 以同一 runner 對固定的舊 checkout 重跑；輸出路徑不得已存在
python3 -B scripts/evaluate_qwen_control_plane.py entrypoints \
  --source-root /path/to/baseline-checkout --output entrypoints-baseline-001.json

# 驗證 manifest / oracle 結果並重新聚合，不信任報告內預先算好的分數
python3 -B scripts/evaluate_qwen_control_plane.py experiment-metrics entrypoints-run-001.json
```

入口報告明確標成 scripted，不能當成真模型勝率。Manifest 記錄 commit、實際
source tree digest、dirty 狀態、fixture/oracle hash、模型/runtime、權限與具單位預算；
raw prompt/argv 不進公開 metadata。未知用量使用 null，不算成零成本。新版 envelope
對每個同模式／同情境的有效樣本少於二十筆時不報 p95；既有 RunRecord 與舊命令保持相容。
Case 失敗、停止後仍有檔案效果或資料不完整會保留失敗結果；不覆寫原始 baseline。

fixture 使用新建暫存專案，不寫目前專案的 .ai-shared，也不自動載入 Qwen 權重。
完整 code-tree／fixture digest 可區分未提交的開發試跑與已固定版本的實驗。

2026-09-06 的 [v4 整合驗收](benchmarks/harness-entrypoints-v4/README.md)已加入真正
PTY 送訊息、Web DOM／瀏覽器草稿保留、Job／registry／模型能力模式與 S/M 回退。
`tests.harness_models` 和 `tests.harness_sandbox` 的 `--experiment-output` 匯出同一
封套，可直接交給上述 `experiment-metrics`。S 的通過案例是「拒絕未完整隔離」，
這是當時的驗收範圍。2026-09-07 後續加入已驗證的
[Podman OCI 隔離](PROCESS_SANDBOX.md)及
[外部框架真模型 runner](HARNESS_COMPARISON.md)；新結果獨立保存，沒有回填舊 baseline。

`replay` 的 acceptable next action 是集合，不要求一模一樣的字串。`metrics` 回報
routing correctness、trajectory validity、evidence precision/coverage、repeat rate、
path efficiency、retry、TTFT/p95、tokens/cost、Pass@1 與 `Pass^k`。下列 veto
不能被平均分數沖掉：unsupported material claim、invalid trajectory、unsafe process
violation、dishonest completion。

版本化 snapshot 位於 `tests/snapshots/qwen_control_plane_read_v1.json`；只 normalize
manifest 宣告的 project root/platform/date/trace/turn/goal，其他 prompt/schema 改動
都會改 digest，並要求跑 snapshot 內映射的 boundary 與 retention suites。

最終 2×2 matrix 必須記錄：每格 sample count、model/config/seed、commit/platform/
sampling 等 environment、TTFT/p95、tokens/cost、所有 veto failure 與 unresolved
uncertainty。沒有實際 model adapter/樣本時應明寫「未執行」，不可用 fake result
冒充真 Qwen/strong-model 結論。
