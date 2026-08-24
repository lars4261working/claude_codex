# 規格：本機生圖（`ccb/imagegen.py`）

用 mflux + MLX 跑 Qwen-Image-2512，讓「畫一張圖」也不必離開這台電腦。

安裝、實測數據與參數推導在 `~/Desktop/qwen_2512/README.md`（2026-08-22 建於 M5 Max）。
**這份規格不重新發明參數**，只負責把那份 README 的結論鎖進程式碼與測試。

實測基準：1328×1328 一張約 2 分 07 秒，峰值記憶體 39.3 GB。
768×768、8 步（模型已在頁快取）約 36 秒。

---

## R-I1 · LoRA 與那兩個旗標是綁在一起的

掛 Lightning LoRA 時，`--no-bake-lora` 與 `--guidance 1.0` **必須同時出現**。
`build_command()` 把三者綁成一組，不開放各自調整。

| 漏掉的東西 | 症狀 |
|---|---|
| `--no-bake-lora` | mflux 的 bake 預設是 **on**，bake 下去**文字全部崩壞、整張失焦** |
| `--guidance 1.0` | Lightning 是 CFG-distilled，用預設 3.5 會**畫面過暗**、暗部細節壓死 |

**理由**：這兩者的交互作用是最陰險的部分——單獨看每一張圖都「還行，只是有點怪」，
不會有任何錯誤訊息。綁在一起就不可能只漏一個。測試直接鎖死這三個旗標同進同出。

## R-I2 · 文字／海報不是「多幾步」，是**連 LoRA 一起拿掉**

`text_mode=True` → 16 步、**不掛 LoRA**（因此也沒有上面那兩個旗標）。

**理由**：8 步 Lightning 的筆畫會糊。README 第 7 節實測 16 步無 LoRA 已與 20 步同級。
16 步仍掛 LoRA 的話文字照樣糊，所以不能只換步數。

自動判斷（`wants_text_mode()`）：prompt 裡有 `「」`／`『』`／引號包住的字，
或出現海報／招牌／logo／banner／字體之類的詞。**寧可誤判成文字模式**——
多花一分半鐘，好過拿到一張筆畫糊掉的圖。呼叫端可以明確指定覆蓋。

> README 第 7 節還有一條給使用者的規則，工具描述要傳達給模型：
> **prompt 沒交代的版面元素，模型會自己編，而它自己加的裝飾性文字幾乎必為亂碼。**
> 要嘛把所有文字元素講清楚，要嘛明講背景留白。

## R-I3 · 三個入口，一套設定與一條佇列

| 入口 | 誰觸發 | 任務行為 |
|---|---|---|
| `/image <描述>` | 使用者 | 排入 manager，立即拿到 job id |
| `generate_image` 工具 | Qwen 自己在回合中途叫 | 排入後等待這一件的終態 |
| 自動路由的 `image` 類 | 分類器 → Qwen → 工具 | 同工具 |

設定放在專案設定的**頂層**（`image_root`、`image_model`、`image_lora`、
`image_steps`、`image_text_steps`、`image_width/height`、`image_timeout`，以及
`image_edit_model/lora/lora_scale/steps/guidance/timeout`），
不放在 `qwen_*` 底下——`/image` 與 Qwen 的工具是同一套設定，不該只屬於其中一邊。

三個入口都通過 `ccb/imagejobs.py` 的 process-global manager：單一 worker、
FIFO、同一行程最多只跑一個圖片推論。這是資源上的上限，不是只靠 UI
的 `busy` 旗標；TUI 與 Web 可以在前一張尚未完成時繼續排圖片工作。

生成的檔案一律走既有的圖片管道：發 `image` 事件 → `engine.store_image()` 複製進
`images_dir/<對話 id>/` → UI 顯示 `🖼 圖片：<路徑>`，`Ctrl+O` 開圖。
所以**輸出檔名必須唯一**（`store_image` 沿用原檔名，撞名會拿到上一張圖）。
推論成功只代表原始檔存在；`store_image()` 成功後才算交付。
複製失敗時必須保留原始路徑、將 assistant 標成失敗並把
`image_delivery` 列為未完成效果，不得沿用後端「已生成並顯示」的文字。

## R-I4 · 圖片 worker 開始時才釋放 LLM 資源

兩顆 MLX 同時載入是 50.4 + 39.3 GB，128 GB 塞得下、**不會失敗**，但會互搶記憶體
頻寬（實測 14.54 → 23.38 s/step，慢 61%）。只影響快慢，不影響算出什麼——
同 seed 同參數的輸出是 bit-identical。

圖片請求先排隊，**不在 submit 時卸載**；只有 manager 真正取出它、
runner 即將開始時，才根據 `image_unload_qwen` 釋放 Qwen 資源。否則一個
排在後面半小時的 job 會提前卸掉還在服務對話的模型。

TUI/Web 的直接圖片 runner 可在安全的回合外路徑終止本機 Qwen server；
Qwen `generate_image` 工具在回合中途不能殺掉整個 server，改用
`backends.release_qwen_weights()` 呼叫 `mlx_vlm` 的 `POST /unload`。

**R-I4 修正（2026-08-24）：回合中途也要放掉權重，只是用另一種方式。**
原本的規則是「`generate_image` 工具絕對不可以卸載」，理由是把正在跑這個回合的
模型殺掉，回合當場就死。理由沒錯，但結論太保守——mlx_vlm 有 `POST /unload`：
**放掉權重、server 還活著、下一次對話請求自己重載**。可逆，所以工具跑到一半也能用。

> **實測後更正根因。** 有一次 LLM（51.4 GB）與 edit 模型（35 GB）疊在一起，
> 機器吃掉 **8.8/10 GB swap**，跑到 1791 秒仍未完成。後來清空記憶體單獨重跑，
> 1328×1328、30 步仍需 **2063 秒**；因此 swap 不是主因，慢是 30 步改圖的結構性
> 成本。那次真正的失敗點是 `image_edit_timeout` 沒進 `DEFAULTS`，錯退回生圖的
> 1800 秒逾時，在第 28 步被自己中止。釋放 LLM 權重仍然正確——少一個頻寬競爭者，
> 但不能把 30-step 改圖誤寫成約 90 秒。

`backends.release_qwen_weights()` 只對 `mlx_vlm` 有效（mlx_lm 沒有這個端點，
回 `False`）。放不掉就照跑——**騰記憶體是加分，不是前提**，
放不掉而中止會把一個做得到的事變成做不到。

## R-I5b · 心跳與 job 快照要報結構化步數

原本的心跳是「生圖中… 已經 N 秒」。那次 1791 秒的失敗，畫面上就是這串數字一路
往上加——**看不出是卡住了、還是慢、還是快好了**。使用者只能等，等到逾時。

mflux 的 tqdm 會印 `12/30`，抓最後一個就是當下進度：
`改圖中… 第 12/30 步（已 180 秒）`。`imagegen.generate/edit` 除了保留
舊的文字心跳，也用 `on_progress(step, total, elapsed)` 回報 manager。
controller、SSE 與 Qwen 都讀 job snapshot，不再從顯示文案反向 parse 狀態。
步數只能單調前進；還在載入模型、tqdm 尚未出現時，只報 elapsed，
不可編造已完成步數。

**要逐塊讀，不能逐行**（`os.read(fd, 4096)`，Popen 不要 `text=True`）：
進度條是用 `\r` 蓋回去的，整段推論可能一個換行都沒有，逐行讀會一路卡到結束——
也就永遠抓不到「現在第幾步」。這正是 R-I5 說「不要讀輸出報進度」的原因，
現在的做法是**讀，但不用行為單位**。

## R-I5 · 進度不能靠逐行讀子行程輸出

mflux 用 tqdm，進度條是用 `\r` 蓋回去的，**沒有換行**——照行讀會整整兩分鐘卡在
同一個 `readline()`。所以：

- 背景執行緒用 `os.read()` 逐塊讀，從 `\r` 片段抓最新 `step/total`，
  並只留最後 200 行供失敗訊息。
- 主迴圈每 0.5 秒看最新快照；步數變化就發結構化 progress，
  並每 15 秒發一次文字心跳，即使模型還在載入也不會全程靜默。

一張圖兩分鐘起跳，全程不吭聲跟當機沒兩樣。

## R-I6 · 關管線的事只能由讀它的執行緒做

收集輸出的執行緒會阻塞在 `read()` 上並**握著緩衝區的鎖**。別的執行緒呼叫
`close()` 會去搶那把鎖，於是一路卡到子行程放開管線為止。

> **實際踩過。** 停止的測試裡，被 `terminate()` 的 bash 還有一個孫行程（`sleep`）
> 握著管線，`_kill()` 裡的 `close()` 因此卡了快一分鐘——「馬上停止」變成
> 「等它自己跑完」。現在由 drain 執行緒在自己的 `finally` 裡關管線；POSIX
> runner 另建 session，停止時對整個 process group TERM→KILL，不能只收外層 bash。

停止要**先禮後兵**：整個 group 收到 TERM 後仍存在就送 KILL，並同時等 direct
child 被 reap、group 消失與 drain 結束，才允許 FIFO 開下一件。留著一個吃
39 GB 的孤兒行程比什麼都糟。

## R-I8b · 有附圖就是改圖，不是重畫

`mflux-generate-qwen-edit` + `mlx-community/qwen-image-edit-2511-8bit` 讓
`generate_image` 在**訊息帶著圖**的時候走真正的 image-to-image：原圖交給
edit 模型，未指定的元素（臉、背景、姿勢、其他衣物）保留。

> **為什麼非做不可。** 沒有這條路的時候，使用者叫它「把裙子改成褲子」，
> 模型只能從文字重畫一張——而它不肯承認，連續三次回「改好了」卻一次工具都
> 沒叫（R-H26 就是那次逼出來的）。**能力缺口會逼出謊話**：模型想完成任務，
> 做不到又沒有誠實的出口，就會編一個。補上能力比補上誡命有效。

| | 文生圖 | 改圖 |
|---|---|---|
| 進入點 | `mflux-generate-qwen` | `mflux-generate-qwen-edit` |
| base model | `qwen-image` | `qwen-image-edit` |
| 步數 / guidance | 8 / 1.0（Lightning）或 16（文字） | **8 / 1.0（2511 Lightning，預設）**；30 / 2.5（基礎模型 fallback） |
| 尺寸 | 設定值 | **沿用原圖比例**，不強迫正方形 |
| 權重 | 34 GB | 另外 35 GB |

**訊息裡有附圖時預設就是改圖**，不必使用者特別要求；`edit_source` 設成
`false` 才忽略附圖、從零生圖。工具描述要明講這件事——不然模型會自己聲稱
「只能重畫」，然後又去問使用者一個它其實做得到的問題。

改圖預設掛
`lightx2v/Qwen-Image-Edit-2511-Lightning:Qwen-Image-Edit-2511-Lightning-8steps-V1.0-bf16.safetensors`，
預設組合是 `--no-bake-lora`、8 步與 guidance 1.0；只要 LoRA 還掛著，程式就會
鎖住 `--no-bake-lora` 與 guidance 1.0。這是 **2511 edit 專用** LoRA，不能拿文生圖
的 Lightning 代替。`image_edit_lora` 明確設成空字串時必須真的不傳
`--lora`；配合 `image_edit_steps: 30`、`image_edit_guidance: 2.5` 就能退回基礎模型。
`image_edit_timeout` 預設仍是 3600 秒，確保 fallback 不會再次在第 28 步被中止。

**真權重端到端驗過**（2026-08-23，平行的 Codex session 做的）：用使用者的原圖
把黑色長裙改成黑色直筒長褲，人物、上衣、背包、鞋子、場景全部保留，目視確認過。
含首次下載約 906 秒；該張約 447×446 的小圖在權重已有頁快取後約 90 秒。這個數字
不能外推到 1328×1328。

**Lightning 真權重端到端驗過**（2026-08-24）：同一張 1328×1328 原圖、同一段
「只把右手改成比讚，其餘完全不變」prompt，30-step 基礎模型需 2063 秒；改用
8-step 2511 Lightning 後需 451 秒（metadata 推論時間 423.09 秒），快 **4.57×**。
輸出中右手正確變成豎起大拇指，文字、泡泡、音符、星星、表情、左手、雙腳與背景
均目視確認保留。

## R-I7 · 環境不在就不要把工具端出去

每回合組工具清單時檢查 `find_runner()`；找不到就把 `generate_image` 從清單裡拿掉，
並把 `image_config` 清空。

**理由**：端一個一定失敗的工具給模型，它會花好幾輪去試，然後才發現做不到——
那幾輪的上下文與時間全部浪費掉。使用者透過 `/image` 進來時則要拿到**可執行的**
錯誤訊息（指名 `image_root` 這個設定，以及去讀哪份 README）。


## R-I8 · 圖片那一行是使用者唯一的入口

終端機嵌不了圖，所以 `🖼 圖片：<相對路徑>` 那一行**就是**使用者拿到圖的唯一途徑。
它必須自己講清楚怎麼打開（實際回報：「他圖片放在哪裡 我要怎麼看」）。

- 開了滑鼠（預設）：`（點一下開啟）`，點該行就開**那一張**
- 關了滑鼠：`（Ctrl+O 開最新一張）`——提示永遠要是當下真的做得到的那一個
- 點擊目標用 `img:` 前綴跟思考區塊的鍵分開（R-U18 的同一張對應表）

**開圖指令要看平台挑**（`tui.image_opener()`）：macOS 是 `open`、Linux 是
`xdg-open` / `gio open`。

> **這裡原本是壞的。** 程式寫死 `xdg-open`，而它在 macOS 上根本不存在，
> 所以 `Ctrl+O` 從來沒有成功過。更糟的是 `FileNotFoundError` 是 `OSError` 的子類，
> 被同一個 `except` 吞掉，畫面上只剩一句「無法開啟」——看不出是指令不對，
> 會以為是圖壞了。**吞例外的時候要連「為什麼」一起講出來。**

找不到任何開圖指令時，至少要把**絕對路徑**印出來。開不了又不給路徑，
那張圖對使用者來說等於不存在。

## R-I9 · 圖片 job 生命週期與邊界

每件工作有穩定 id，狀態只能照下列方向前進：

```
queued ─┬─▶ running ─┬─▶ succeeded
        │            ├─▶ failed
        └─▶ cancelled  └─▶ cancelled
```

公開給 UI／agent 的是 immutable snapshot：mode、prompt summary、source count、
queue position、timestamps、elapsed、step/total、output 與 error。終態不可因
晚到的 progress callback 或重複取消而改寫。runner 回報成功但檔案不存在，
必須轉成 `failed`，不能讓 Qwen 聲稱「圖已生成」。

- `/jobs` 顯示這個 TUI 擁有的工作；`/cancel [job-id|latest]`
  只取消指定件。排隊中取消必須永遠不啟動 runner。
- Web 用 `GET/POST /api/image/jobs` 與 `POST /api/image/jobs/<id>/cancel`，
  後續進度走既有 Host/Origin 保護下的 SSE `image_job` 事件。
- running 取消設它自己的 stop event；POSIX `imagegen` 先對獨立 process group
  TERM、必要時 KILL，且等 direct child、descendants 與 drain thread 有界結束後
  才發佈 `cancelled`。
- Qwen 工具 submit 後必須等這個 id；回合被停止時只取消這件，
  排隊／執行中都不算完成效果。
- terminal job 的 user／assistant pair 若落盤失敗，必須回滾記憶體裡未保存的
  pair、在 `finally` 清掉 owner busy，並由 TUI notice／Web SSE 回報；不能因
  callback 例外被隔離後讓介面永遠保持忙碌，也不能宣稱對話已保存。
- 同一 conversation 的 terminal callback 要把 snapshot／寫入／落盤／rollback
  包在同一把 lock 裡；否則一件工作的失敗 rollback 可能刪掉另一件已成功的 pair。
- Web Host／Origin 必須解析完整 authority，只接受精確 loopback hostname、
  HTTP Origin 與 server 的實際 port；`localhost.evil.example`、userinfo、
  HTTPS Origin 或錯 port 都不得命中本機前綴而通過。
- 歷史只是 process-local 有界記憶。關閉時取消非終態工作，但不刪已成功
  輸出；重啟後不續跑 denoising，也不假裝任務還在。

目前還沒有 mask 編輯、局部重繪區域預覽、denoising 中間預覽、多 worker
並行或跨重啟續跑。這些是明確的產品邊界，不是 UI 沒顯示而已。
