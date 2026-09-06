# Harness 真入口 v4 整合驗收

v4 保留原 12 類情境，將 PTY 案例擴充為真正輸入訊息、等待 scripted 模型派送、
讀取保存的對話後退出。oracle digest 也包含 PTY 邏輯；舊 v1–v3 receipt 原樣保存。
這批報告對基準和候選使用同一 v4 fixture，不跨版本直接比較分數。

| 報告 | 結果 |
|---|---|
| `baseline.json` | 基準 3687166：10 passed、2 known_gap；MCP 設定未到 backend、shell 取消未輪詢。gate=false，沒有把缺口改成成功 |
| `observe.json` | 候選 J/T/M observe：12 passed，gate=true |
| `jtm-enforce.json` | 候選 J/T/M enforce：12 passed，gate=true |
| `sandbox-admission-drill.json` | S required 實際拒絕、SSE 五軸報告與 Job policy 關聯；停服務後旧 T 版回讀並只執行一次明確 legacy shell。11 checks 全通過 |
| `sandbox-admission-experiment.json` | S drill 接同一 E manifest／RunRecord aggregator；只證明拒絕與回退，不表示 native sandbox 可 release |
| `hashes.json` | 原始報告 SHA-256 |

M 的五 variant／回退 receipt 使用同一封套，位於[模型驗收目錄](../model-capabilities-v1/README.md)。
全部 model_trials=0，未跑真模型；每情境各一筆，不報 p95 或框架優劣排名。
候選 manifest 保留當時 M1 commit、dirty=true 與實際 production tree digest。

S 原生證據另見[隔離驗收目錄](../process-sandbox-v1/README.md)：macOS hardlink race
已有失敗證據，Linux／Windows 原生 lane 未執行。dsh provider/protocol/live adapter
尚未完成，也沒有明確模型與預算，因此外部比較及 live gate 保持未執行。

```sh
python3 -B scripts/evaluate_qwen_control_plane.py entrypoints \
  --job-mode enforce --registry-mode enforce --capabilities-mode enforce \
  --output entrypoints-v4-002.json
python3 -B -m tests.harness_sandbox --legacy-source /path/to/t-checkout \
  --output sandbox-drill-002.json --experiment-output sandbox-experiment-002.json
python3 -B scripts/evaluate_qwen_control_plane.py experiment-metrics sandbox-experiment-002.json
```

已用既有 experiment-metrics 分別重新驗證 S 及 M observe/enforce 的共用報告。
報告有未知 time/token 值時保持 null；scripted cost=0 只表示未呼叫付費模型。
