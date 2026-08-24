## Context

`imagegen.generate/edit` 已有成熟的 subprocess timeout、15 秒 heartbeat、step parser 與 terminate→kill 取消路徑；`/image` 也已在背景 thread 執行。但 controller/server 只知道一個全域 busy，Qwen tool 則同步卡在函式內，兩邊都沒有可查詢的 job identity。長達 7–34 分鐘的改圖因此不能排隊、指定取消或向 UI 提供結構化狀態。

本機一次 image inference 會使用約 35–39 GB；即使多執行緒可建立多個 subprocess，也不應同時跑兩個 MLX image model。Qwen-Image-Edit runner 支援 `--stepwise-image-output-dir`，但每步額外 VAE decode／寫檔有成本，且目前完全沒有 mask conditioning flag。

## Goals / Non-Goals

**Goals:**

- 在單一 ccb process 內提供 FIFO、job id、狀態、進度、等待與指定取消。
- 讓 TUI、Web `/image`/API 與 Qwen `generate_image` 共用同一個 single-worker 排程器。
- 保持既有同步 imagegen API、artifact 完成契約、timeout 與立即停止語意。
- 對 queued/running/succeeded/failed/cancelled 提供 deterministic 離線測試。

**Non-Goals:**

- 跨 process／重啟恢復 denoising state 或重新接手孤兒 subprocess。
- 同時執行多個 image inference，或承諾 FIFO 能縮短單張推論時間。
- 預設開啟 stepwise preview；先保留結構化進度，預覽需另做真機 A/B。
- 原生 mask inpainting、masked compositing 或 Web 圖片上傳。

## Decisions

### 1. Process-global single-worker manager

新增 `ccb/imagejobs.py`，由 lazy `default_manager()` 供 controller/server/Qwen loop 共用。`ImageJobManager` 用一個 daemon worker 與 FIFO queue；job 保存 id、mode、prompt 摘要、source count、timestamps、state、step/total、output/error，但實際 runner closure、cancel/done events 與 callback 不出現在 public snapshot。

替代方案是每個入口各自一個 manager；拒絕原因是同一 process 仍可能同時啟動兩個高記憶體 subprocess。另一方案是多 worker；拒絕原因是本批首要目標是可控性，不是拿 128 GB unified memory 冒險。

### 2. 明確且單向的狀態機

唯一合法路徑為 `queued → running → succeeded|failed|cancelled`，queued 也可直接到 cancelled。所有轉移在 lock 內完成，terminal 後 immutable；每次轉移／progress 更新產生 copy snapshot 再通知 callback，callback 例外不影響 worker。

queue 無需物理移除被取消項目；worker 取出後看到 terminal 即跳過，這避免在 `queue.Queue` 內做不安全搜尋／刪除。

### 3. imagegen 維持同步、manager 負責非同步

`imagegen.generate/edit` 增加 optional structured `on_progress(step,total,elapsed)`，但仍回傳 `(path,error)`。manager 的 runner thread 呼叫這個同步 API；因此既有測試與直接呼叫不變，排程、wait、cancel 不滲入推論模組。

`_run_command` 在啟動、step 改變、heartbeat 與 terminal 回報進度；取消由每 0.5 秒的 `should_stop()` 觸發 `_kill()`。POSIX runner 建立獨立 session，`_kill()` 對 process group TERM→KILL，並等待 direct child 與 group 都退出，避免外層 shell 先死但 MLX descendant 繼續佔用資源。回傳「已由使用者停止」時 manager 映射為 cancelled，不是 failed。

### 4. Qwen tool 採 submit-and-wait

`run_image` 建立 job 後立刻回報 id／排隊順位，再 `wait()` 到 terminal。外層 `/stop` 會 cancel 那個 job；只有 `succeeded` 且 output 仍存在才設定 `artifact` event。queued/running 都不能滿足完成契約，也不能讓模型先說圖片完成。

這刻意不讓 agent fire-and-forget：若 tool 只回「已排隊」，現有 completion contract 會在圖片尚不存在時失去可信度，checkpoint 也無法跨 process 接手 job。

### 5. Frontend job ownership與 busy 規則

TUI `/image` 第一次提交會把 controller 設為 image-busy，但 worker 在背景執行；此時仍允許 `/image` 追加 FIFO、`/jobs`、`/cancel`、`/stop` 等 slash command，普通聊天與對話切換保持鎖定，避免 conversation 與 MLX 資源競態。job terminal 時以提交時的 conversation id 寫入一組 user/assistant 訊息；所有 owner jobs terminal 才解除 image-busy。

Web 提供 local-origin 保護下的 `POST /api/image/jobs`、`GET /api/image/jobs` 與 `POST /api/image/jobs/<id>/cancel`；SSE `image_job` 只傳 public snapshot。Web UI 的 `/image <prompt>` 快捷路徑走 submit API，job card顯示順位／步數／耗時／取消。普通 `/api/send` 在 image queue active 時仍回 409。

Host 與 Origin 不用字串 prefix 判斷：以 URL authority parser 取得 hostname/port，
只接受精確的 `localhost`、`127.0.0.1`、`::1`，Origin 必須是 HTTP 且與
server 實際綁定 port 一致。這也擋住 `localhost.evil.example`與錯 port 的
惡意網頁請求，而不只是檢查「看起來以 localhost 開頭」。

terminal callback 寫入同一個 conversation 時用專用 lock 序列化
snapshot→add→save→rollback；否則其中一件 save 失敗的 rollback 可能刪掉
另一件已成功加入的訊息。推論成功也不等於 UI 交付成功：
`store_image` 複製失敗必須寫成 failed assistant，保留原始輸出路徑，
不可留下「已顯示」的假成功文字。

### 6. 取消與 shutdown

`cancel(id)` 對 queued 立即 terminal；對 running 設 per-job event，worker 等 imagegen 確認 subprocess 已退出後才標 cancelled。`/stop` 取消目前 running（沒有時取消 latest queued）；`/cancel` 可指定 id。process shutdown 設 manager stop、取消所有非 terminal job 並 bounded join；不影響已成功輸出。

### 7. Edit capability availability

後端在有附圖的 image intent 下必須同時確認 `find_edit_runner()`；缺少時不提供一個必敗的 edit path，並以 activity 說明環境缺口。純文生圖仍只需 generate runner。

### 8. Preview與 mask 明確延後

本批解析 step 但不傳 `--stepwise-image-output-dir`。該旗標每一步額外 decode/write/composite，需先以真權重測量 8-step 與 30-step 成本後再決定實驗設定。Qwen edit API 沒有 mask input，因此任何事後 alpha composite 都只能叫 masked composite，不能宣稱原生 inpainting。

## Risks / Trade-offs

- [Callback 捕獲已切換/關閉的 frontend] → callback 只用 job owner id，例外隔離；busy 期間禁止切換對話，terminal 寫入前重新解析 owner。
- [取消後 subprocess 孫行程仍握管線／佔用模型資源] → POSIX runner 獨立 session，process group TERM→KILL，等待 leader 與 group 消失並 bounded join drain；terminal 只在整棵 runner 收妥後發布。
- [佇列讓使用者一次排很多 34 分鐘任務] → process 上限、prompt/source 數量與歷史 terminal 保留上限；`/jobs` 清楚顯示順位並可逐一取消。
- [全域 manager 污染單元測試] → 測試直接建立 isolated manager 並顯式 shutdown；default singleton 提供 test-only reset hook。
- [普通 chat 與 image queue resource race] → frontend image-busy 持續到 owner queue 清空；Qwen tool 本來就在普通 turn busy 內 submit-and-wait。
- [程式崩潰沒有 durable job state] → 明確標示 process-local；不寫一份實際無法續接模型 tensor 的假 checkpoint。

## Migration Plan

1. 先加入 manager與 imagegen progress callback，保持所有既有入口仍走同步 wrapper。
2. 將 Qwen tool、TUI/controller、server/API/UI 逐一切到 manager，focused tests 每步鎖住 artifact gate。
3. 跑完整 suite、strict OpenSpec 與 fake slow subprocess cancel smoke；真模型只做短路徑或沿用既有 8-step benchmark，不為驗 queue 重跑 34 分鐘。
4. 回滾可把入口切回 `imagegen.generate/edit`；job state 不持久化，無資料遷移。

## Open Questions

- stepwise preview 的效能門檻與 UI replace semantics 留給後續 `add-image-job-previews`。
- 原生 mask backend 應評估 Fibo Edit／Flux Fill，另開 `add-masked-image-edit-backend`。
