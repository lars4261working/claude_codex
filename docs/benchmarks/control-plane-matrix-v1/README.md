# 控制面 2×2 矩陣：old/new Harness × Qwen/強模型

對應 OpenSpec `harden-qwen-agent-control-plane` **10.6** · 日期：2026-09-22

> **狀態：管線已驗證，真模型尚未執行。**
> 這份目錄裡**沒有任何模型成績**。它記錄的是「10.6 要怎麼跑」以及一個會直接
> 影響結論解讀的發現。把 scripted 的數字當成結果，比完全沒跑還糟——它看起來
> 像證據。

## 為什麼 10.6 卡著

`qwen_trajectory_enforce` 到今天還預設關著，不是因為程式沒寫完，而是因為
tasks.md 10.8 明講「enforcement remains disabled **pending 10.6**」。
10.6 是控制面最後一道沒過的關。

## 矩陣的契約（很硬，先看這個）

`ccb.agent.evaluation.HarnessModelMatrixRunner` 會拒絕不合格的請求：

| 要求 | 說明 |
|---|---|
| `harness_configs` | 恰好 `old` 與 `new`，不能多也不能少 |
| `models` | 恰好 `qwen` 與 `strong`，且都要有名字 |
| `component_reports` | **先跑完 7 個 paired ablation**，每個只能改一個 flag 且都要過 guardrail |
| `environment` | 必須有 manifest，空的直接拒絕 |
| `records` | 每格的 `RunRecord`（routing／trajectory／evidence／veto／成本） |

**`old Harness` 不需要 checkout 舊版本。** 控制面是 flag 驅動的，把
`MAJOR_FEATURE_FLAGS` 全部關掉就是變更前的行為，所以整個比較在同一棵樹上跑。

## ⚠ 兩種判準會給出相反的答案

這是這次做工程時發現的，會直接改變 10.6 的結論怎麼讀：

| 判準 | 定義 | 出處 |
|---|---|---|
| `guardrail_pass` | **每一格**都 `deployable`（old 那兩格也算） | `MatrixReport`（程式碼） |
| `no_regression` | new 在每個維度都不比 old 差，veto 總數不增加 | `design.md:198`「veto metrics show no regression」 |

問題在於：**old harness 本來就有缺陷，那正是做這個 change 的理由。**
只要 old 有任何一格不可部署，`guardrail_pass` 就是 `False`——即使新 harness
在每一個維度都改善了。若 10.6 只看這個欄位，enforcement 永遠開不了。

scripted 管線跑出來的實例（**這些數字是模擬的，只用來展示兩種判準會分歧**）：

```
matrix guardrail_pass (每一格都可部署) = False
no_regression         (新的不比舊的差) = True

-- qwen        old      new
   trajectory_validity  0.67  →  1.00
   evidence_precision   0.91  →  1.00
   pass@1               0.50  →  1.00
   vetoes_total         4     →  0
```

每個維度都變好，veto 從 4 降到 0，嚴格判準仍然是 `False`。

**處理方式**：沒有去改 `evaluation.py` 的語意——那是已歸檔 spec（`qwen-agent-evaluation`）
定義的行為，還有測試鎖著，而且「發布閘門要求所有組合都安全」本身也是個站得住的
立場。改成由 runner **另外算出** `no_regression` 放進報告，兩個判準並列，讓讀的人
自己看得到差異，不會只看到其中一個就下結論。

真模型跑完後，判斷 enforcement 該不該開，要看的是 **`no_regression`** 加上
**`new:*` 兩格自己的 `deployable`**，而不是整體的 `guardrail_pass`。

## 怎麼跑

### 零模型：驗證管線（隨時可跑，不花任何額度）

```sh
python3 -B -m tests.harness_matrix --mode scripted --out /tmp/matrix-scripted
python3 -B scripts/evaluate_qwen_control_plane.py matrix \
  /tmp/matrix-scripted/matrix-plan.json --output /tmp/matrix-scripted/report.json
```

產出 7 份 ablation、一份 plan、一份 report、一份 manifest。
輸出一律標 `execution_mode: "scripted"`，`unresolved_uncertainty` 裡帶著
「不可用來判斷 enforcement 該不該開」的但書。

### 真模型：尚未執行

```sh
python3 -B -m tests.harness_matrix --mode live \
  --qwen-endpoint http://127.0.0.1:8766 --qwen-model Qwen3.8-27B \
  --strong-endpoint <明確指名> --strong-model <明確指名> \
  --out docs/benchmarks/control-plane-matrix-v1/live-run
```

**還差一步才能真的跑**：`live_record()` 目前會直接拒絕並說明缺什麼——要把
ccb 的 completion metrics（`task_completed`／`tool_calls`／`evidence`／
`false_success_detected`）映射成 `RunRecord`，並用 fixture 的期望判定
`routing_correct`。刻意讓它拒絕而不是回傳假資料：**寧可跑不動，也不要產生一份
看起來跑過的報告**。

成本預估（2 fixtures × 3 seeds）：

| 項目 | 次數 |
|---|---|
| component ablations | 7 flags × 2 arms × 3 seeds = **42** |
| 2×2 矩陣 | 2 harness × 2 models × 2 fixtures × 3 seeds = **24** |
| 合計 | **66 次模型呼叫**，約一半走強模型（會花到 Max plan 額度） |

本機 Qwen 那一半要常駐 51 GB 權重，機器會熱，時間以小時計。

**ablation 沒過就不會跑矩陣。** 矩陣的前置條件是「每個 ablation 都只改一個 flag
且都過 guardrail」，不滿足時它一定會拒絕——所以 runner 在矩陣之前就中止，寫出
`aborted.json` 說明哪幾個失敗，並**保留已經跑完的 ablation 結果**（live 下那是
42 次呼叫換來的）。先跑完 24 次再被拒絕，是白花錢。

## 這次沒有做的事

- **沒有跑任何真模型。** 使用者明確選擇只做工程部分，真模型何時跑由他決定。
- **沒有改 `evaluation.py` 的判準。** 見上面「處理方式」。
- **沒有增加 fixtures。** 目前 `tests/fixtures/control_plane/` 只有 2 個
  （`kernel_path_routing`、`stopped_iswitch_context`）。真要下結論時樣本數偏少，
  這件事記在這裡，不要等到看報告時才發現。

## 檔案

| 路徑 | 內容 |
|---|---|
| `tests/harness_matrix.py` | runner：ablation → 矩陣 → plan |
| `tests/test_harness_matrix.py` | 22 項管線測試（零模型） |
| `scripts/evaluate_qwen_control_plane.py matrix` | 彙整（只吃 recorded，自己不碰模型） |
