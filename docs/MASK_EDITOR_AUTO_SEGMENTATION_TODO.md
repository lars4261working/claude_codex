# TUI／Web 遮罩繪製與自動分割實作代辦

> 狀態：規劃完成，尚未實作
>
> 現況基準：2026-08-25，`main` @ `b5ade2a`
>
> 範圍：ccb Web、ccb TUI、遮罩草稿、Qwen 遮罩改圖銜接與自動分割
>
> 不包含：FLUX.1-Fill、替換既有 Qwen Image Edit runner、雲端圖片服務

這份文件把「已有的遮罩執行能力」和「尚未開發的遮罩製作能力」分開，並將後者拆成可實作、可測試、可驗收的工作項目。

## 1. 最終成果

完成後，使用者可以：

1. 在 Web 直接選取對話中的圖片或上傳本機圖片。
2. 用筆刷、橡皮擦、縮放、平移、復原與重做繪製遮罩。
3. 要求本機自動分割人物、衣物，或依點選／框選產生初始遮罩。
4. 在真正開始 Qwen 改圖前檢查及修正自動遮罩。
5. 從 TUI 用 `/mask` 進入同一套遮罩編輯流程，不必先在別的軟體準備黑白 PNG。
6. 按下「開始改圖」後，沿用現有 serial image job、取消、進度與 stepwise preview。
7. 得到的最終圖仍遵守既有契約：遮罩白區可重繪，黑區與原圖逐像素相同。

## 2. 先釐清：目前有什麼、缺什麼

```text
來源圖
  │
  ├─ [尚缺] 手動畫遮罩（Web canvas／TUI 入口）
  ├─ [尚缺] 自動分割後產生初始遮罩
  │
  ▼
同尺寸二值遮罩（白改、黑留）
  │
  ├─ [已有] EXIF 方向正規化
  ├─ [已有] 128 門檻二值化
  ├─ [已有] 右／下補邊到 16 的倍數
  ├─ [已有] Qwen 每步 latent mask
  └─ [已有] final pixel fence
  │
  ▼
Qwen-Image-Edit-2511 遮罩改圖輸出
```

| 能力 | 現況 | 真實來源 |
|---|---|---|
| 讀取外部黑白 mask | 已有 | `ccb/image_mask.py::prepare` |
| 每步 latent mask | 已有 | `ccb/qwen_masked_edit_runner.py` |
| 黑區逐像素保留 | 已有 | `ccb/image_mask.py::composite` |
| TUI `/inpaint source mask -- prompt` | 已有 | `ccb/chat/commands.py`、`ccb/chat/controller.py` |
| Qwen 工具用 `mask_image_index` 指定遮罩附件 | 已有 | `ccb/agent/loop.py` |
| 圖片 FIFO、取消、step 與 preview | 已有 | `ccb/imagejobs.py`、`ccb/imagegen.py` |
| Web 直接提交文生圖工作 | 已有 | `POST /api/image/jobs` |
| Web 直接提交遮罩改圖工作 | **尚缺** | 目前沒有 fill job API |
| Web 遮罩畫布 | **尚缺** | 目前沒有 canvas editor |
| TUI 建立／編輯遮罩入口 | **尚缺** | 目前只能提供既有 mask 路徑 |
| 遮罩草稿儲存與 revision | **尚缺** | 目前沒有 draft store |
| 人物／衣物自動分割 | **尚缺** | 目前沒有 segmentation backend |

重點是：Qwen-Image-Edit 不需要「看懂一張塗色示意圖」才會局部改圖。ccb 會把正式二值 mask 直接放進每一步去噪流程。畫布與自動分割只負責產生這張 mask；真正的改圖仍由既有 Qwen runner 執行。

## 3. 產品與技術決策

### 3.1 遮罩契約維持不變

- 原圖與遮罩經 EXIF 方向正規化後尺寸必須相同。
- 遮罩輸出必須是 lossless PNG，不接受 JPEG mask。
- 灰階值 `>= 128` 視為白色重繪區，`< 128` 視為黑色保留區。
- 全黑遮罩沒有任何可重繪像素，必須在載入模型前拒絕。
- 全白遮罩允許執行，等同整圖可重繪，但 UI 必須顯示警告。
- 第一版不提供 soft mask／feather 語意；畫面 overlay 可以半透明，但輸出的 mask 仍是硬邊二值圖。
- final pixel fence 繼續作為正確性底線，不得因加入編輯器或分割器而移除。

### 3.2 Web 使用真正的像素畫布

Web 編輯器以「來源圖層＋遮罩圖層＋顯示 overlay」組成。遮罩圖層的 backing resolution 永遠等於正規化後的來源圖尺寸；縮放只改顯示 transform，不能把低解析度畫布放大後當正式 mask。

### 3.3 TUI 不在 curses 字元格裡做精細像素筆刷

終端字元格的解析度、色彩與滑鼠事件不足以精準圈選衣物。建議的正式流程是：

```text
TUI `/mask <source> -- <prompt>`
  → TUI 在同一行程內懶啟動 loopback editor server
  → ccb 建立遮罩草稿
  → 開啟同一個 loopback Web canvas
  → 使用者畫好／自動分割／確認
  → Web 提交既有 image job
  → TUI 繼續顯示 job id、step、preview、取消與終態
```

這仍是 TUI 功能入口與同一份 TUI 對話，只把需要像素精度的操作交給瀏覽器。TUI 不可把工作送到另一個已在執行的 `ccb chat` process，因為圖片 manager 與 conversation controller 都是 process-local；它要在自己的 process 內懶啟動最小 editor server，讓 editor 的提交直接回到同一個 TUI controller。若瀏覽器無法開啟，TUI 要顯示可複製的本機 URL，並保留既有 `/inpaint` 作為完全不依賴 Web 的退路。

### 3.4 自動分割只產生「可編輯草稿」

- 自動分割不得直接開始 8-step Qwen 改圖。
- 使用者一定先看到 overlay，並可增補或擦除錯誤區域。
- 模型不可用、逾時或記憶體不足時，手動畫筆仍必須可用。
- 人物、衣物、點選、框選等能力由 adapter 宣告；UI 不得假設每個 backend 都支援文字類別。
- 自動分割模型與授權尚未選定，必須先完成本文件的選型 benchmark gate，不能因名稱熱門就直接寫死。

### 3.5 不使用 FLUX.1-Fill

新功能只產生遮罩並呼叫既有 `imagegen.fill()`。不得下載、切換或靜默 fallback 到 FLUX，也不得把整圖改完後裁貼冒充遮罩推論。

## 4. 使用流程

### 4.1 Web 手動遮罩

1. 使用者在圖片上選「局部改圖」，或從編輯器上傳來源圖。
2. 伺服器正規化來源圖並建立 opaque draft id。
3. 編輯器顯示來源圖與空白遮罩。
4. 使用者用筆刷圈出要修改的裙子，可用橡皮擦修邊。
5. 使用者輸入「只把裙子改成黑色寬腿褲，其他不變」。
6. 按下「開始改圖」時，前端先儲存 mask revision，再以該 immutable revision 建立 fill job。
7. 編輯器關閉，主畫面顯示 job 卡、步數、preview 與取消按鈕。
8. 完成後由現有 conversation finalization 保存 user／assistant pair 與最終圖片。

### 4.2 Web 自動分割後修正

1. 使用者選「自動選取」。
2. 選擇「人物」、「衣物」，或用正點／負點與方框提示。
3. 分割器產生候選遮罩與信心／能力資訊。
4. 使用者檢查紅色 overlay，必要時用筆刷補選、橡皮擦排除。
5. 只有使用者按下「使用這個遮罩」或「開始改圖」後才保存正式 revision。

### 4.3 TUI

建議新增：

```text
/mask <原圖路徑> [-- <修改描述>]
/mask <對話圖片相對路徑> [-- <修改描述>]
/inpaint-draft <draft-id> -- <修改描述>
```

- `/mask` 建立 draft、開啟編輯器並回報 URL。
- prompt 可先提供，也可在 Web 編輯器補上。
- 使用者在 Web 按「開始改圖」後，不需要回 TUI 再送一次；同一個 process-local manager 直接建立 fill job。
- 若只按「儲存遮罩」，TUI 顯示 draft id 及可接續的 `/inpaint-draft` 指令。
- 既有 `/inpaint <source> <mask> -- <prompt>` 保留，確保腳本與無瀏覽器環境不退化。

## 5. 遮罩草稿資料模型

建議新增 `ccb/maskdrafts.py`，以一個小型、可測試的 store 管理草稿。

### 5.1 儲存位置

```text
.ai-shared/chat/masks/<conversation-id>/<draft-id>/
  meta.json
  source.png
  mask-r0001.png
  mask-r0002.png
```

`draft-id` 使用不可猜的隨機 opaque id，例如 `mask-` 加至少 128-bit randomness。API 與 SSE 只傳 id、revision、尺寸與狀態，永遠不傳絕對路徑。

### 5.2 `meta.json` 建議欄位

```json
{
  "version": 1,
  "id": "mask-<opaque>",
  "conversation_id": "<conversation-id>",
  "width": 1328,
  "height": 1328,
  "revision": 2,
  "source_sha256": "<hex>",
  "mask_sha256": "<hex>",
  "created_at": 0,
  "updated_at": 0,
  "submitted_job_id": null
}
```

### 5.3 一致性規則

- `source.png` 建立後不可原地替換；換來源圖就建立新 draft。
- 每次儲存 mask 都建立新 revision，使用 temporary file＋atomic replace。
- fill job 必須記住提交當下的 revision 與 SHA-256；後續畫筆修改不得改變已排隊工作的輸入。
- draft 只能由建立它的 conversation 使用。
- active／queued job 所引用的 revision 不可被清理。
- 對話刪除時要有明確資料保留策略；第一版建議同步刪除未被 active job 使用的 draft。
- 未提交草稿預設保留 7 天，每個 conversation 最多 50 份；上限與保留天數做成設定。

## 6. 建議 API

以下是待實作介面，不是目前已存在的 API。

| 方法與路徑 | 輸入 | 輸出／用途 |
|---|---|---|
| `POST /api/mask-drafts/from-image` | `{image: "cid/file.png"}` | 從對話圖片建立 draft |
| `POST /api/mask-drafts/upload` | 原始圖片 bytes＋受限 MIME | 上傳、正規化並建立 draft |
| `GET /api/mask-drafts/<id>` | 無 | draft metadata、revision、可用 segmentation modes |
| `GET /api/mask-drafts/<id>/source?v=<hash>` | 無 | `no-store` 的正規化來源 PNG |
| `GET /api/mask-drafts/<id>/mask?v=<revision>` | 無 | 指定 revision 的二值 PNG |
| `PUT /api/mask-drafts/<id>/mask` | PNG bytes＋`If-Match` revision | 驗證尺寸、二值化、原子新增 revision |
| `POST /api/mask-drafts/<id>/segment` | mode、target、points／box | 回 `202` 與 opaque segmentation job id |
| `POST /api/mask-drafts/<id>/inpaint` | prompt、mask revision | 以 immutable mask revision 建立 fill image job |
| `DELETE /api/mask-drafts/<id>` | 無 | 刪除未被 active job 引用的草稿 |

### 6.1 API 邊界

- 保留既有 Host／Origin loopback 驗證。
- binary body 使用獨立 reader，不可放寬既有 JSON `_read_body()`。
- 上傳預設限制 32 MiB、40 megapixels、單 frame；拒絕空檔、截斷檔、動畫與不支援格式。
- 只接受經內容簽章與實際 decode 驗證的 PNG／JPEG／WebP 來源；mask endpoint 只接受 PNG。
- 不使用瀏覽器傳來的 filename 組路徑。
- 所有 draft path 都要 resolve 後確認仍在 store root，拒絕 symlink 與 path traversal。
- `If-Match` revision 不符回 `409`，避免兩個分頁靜默覆寫彼此遮罩。
- segmentation job 透過 SSE 發布 queued／running／succeeded／failed／cancelled；事件只含 opaque id、進度與 revision。
- 回應不包含 source path、mask path、output path 或 segmentation model cache path。
- draft source／mask 回應加 `Cache-Control: no-store` 與 `X-Content-Type-Options: nosniff`。

## 7. Web 遮罩編輯器工作項目

建議把大型編輯器從目前單一 `index.html` 拆成 allowlist 靜態資源：

```text
ccb/chat/static/mask-editor.js
ccb/chat/static/mask-editor.css
```

伺服器只服務這兩個固定檔名，不增加任意 static path resolver。

### 7.1 必要操作

- 筆刷：新增白色選區。
- 橡皮擦：移除選區並恢復黑色。
- 筆刷大小：滑桿＋鍵盤快捷鍵。
- 縮放：滾輪／觸控手勢，以游標位置為中心。
- 平移：Space＋拖曳、觸控雙指，或獨立平移工具。
- 復原／重做：至少 30 個動作，並設總記憶體上限。
- 清除、全選、反相。
- overlay opacity。
- 邊界擴張／縮減：至少提供「向外擴 1、2、4、8 px」，協助涵蓋舊衣物的 anti-aliased 外緣。
- 原圖／overlay 切換預覽。
- 儲存遮罩、開始改圖、取消離開。

### 7.2 座標與畫質

- 使用 source-resolution offscreen mask canvas。
- pointer 座標必須經目前 zoom／pan transform 的反矩陣轉回 source pixel。
- CSS display size、device pixel ratio 與 source resolution 分開處理。
- 每個 stroke 使用 `setPointerCapture()`，游標離開 canvas 仍要完成筆畫。
- 畫筆輸出硬邊 0／255；若顯示層抗鋸齒，正式 export 前仍要二值化。
- undo history 儲存 stroke bounding box 的前後 patch，不可每次複製整張 40 MP ImageData。
- 大圖顯示可用縮圖，但正式 mask、座標與 export 必須保留原尺寸。

### 7.3 可用性與無障礙

- 工具按鈕有文字、title、`aria-pressed` 與可見 focus ring。
- 顯示「白色會改、黑色保留」，不要只依賴紅色 overlay 傳達語意。
- 儲存中、分割中、提交中分開顯示，不共用模糊的「處理中」。
- 關閉有未儲存修改的 editor 前要確認。
- 手機／觸控至少能畫、擦、縮放與提交；桌面快捷鍵不能是唯一入口。
- 全白 mask 顯示明確警告；全黑 mask 禁止提交並聚焦到畫布說明。

## 8. TUI 工作項目

- 在 `ccb/chat/commands.py` 註冊 `/mask` 與 `/inpaint-draft`，加入 help、補全與語法錯誤提示。
- 在 `ccb/chat/controller.py` 建立 draft、啟動 loopback editor URL，並把 draft id 保存在目前對話狀態。
- 把 editor routes 與 draft service 抽成可由 `ccb chat` 和 `ccb tui` 共用的元件；TUI 第一次 `/mask` 時才綁定 `127.0.0.1:0` 的 ephemeral port。
- TUI editor session 使用高熵、短效 capability token；建議放在 URL fragment，再由 JS 透過 header 傳回，避免 token 出現在 HTTP request log。
- 不依賴 `webbrowser.open()` 成功；永遠同時顯示可複製 URL。
- editor 開啟期間 TUI 不標成模型 busy，使用者仍可打字、切換畫面或取消草稿。
- Web 從 TUI draft 建立 fill job 後，TUI 必須收到同一 manager 的 update，顯示 job id、排隊位置、step、preview 與 `/cancel`。
- 使用者只儲存遮罩時，TUI 顯示 revision 與可接續指令，不自動跑模型。
- ccb 關閉或 conversation 切換時，不得讓仍開著的 editor 把工作提交到錯誤對話。
- 無 GUI／瀏覽器環境回退到既有 `/inpaint source mask -- prompt`。

## 9. 自動分割架構

建議新增 `ccb/segmentation.py`，核心 ccb 只負責 process control、能力宣告、驗證與錯誤轉譯；實際模型放在獨立 image／segmentation venv，避免破壞 ccb 的 stdlib-only 安裝。

### 9.1 Adapter 契約

```text
probe() -> availability + supported modes + model/version
segment(source, request, output, progress, should_stop) -> binary mask metadata
```

`request` 至少能表示：

- `person`：整個人物前景。
- `garment`：衣物目標；只有 backend 宣告支援語意類別時顯示。
- `points`：正點選取、負點排除。
- `box`：方框提示。

### 9.2 模型選型 gate

在鎖定 backend 前，要用官方文件與實機 benchmark 完成以下比較；結果寫進 `docs/benchmarks/`，不能只記「跑得動」。

| 項目 | 最低要求 |
|---|---|
| 授權 | 可清楚記錄並符合專案散布／使用方式 |
| 離線 | 權重安裝完成後推論不連網 |
| Apple Silicon | 能在目標 Mac 執行，不依賴 NVIDIA CUDA |
| 能力 | 至少 points 或 box；人物／衣物能力分開標示 |
| 啟動 | 缺權重時回可操作錯誤，不在使用者按分割後偷偷下載 |
| 取消 | 可終止整個 process group，不留下模型子行程 |
| 輸出 | 與來源同尺寸的 lossless mask，可轉成既有 0／255 契約 |
| 品質 | 在固定本機資料集記錄 IoU、漏選率、外溢率與人工修正時間 |
| 效能 | 記錄 cold／warm latency、peak RSS、Metal memory 與與 Qwen LLM 共存行為 |

建議 rollout gate：

- points／box 模式的 median IoU 至少 `0.85`。
- 語意衣物模式的 median IoU 至少 `0.75`；未達標只能標為實驗功能。
- 1328×1328 warm segmentation 目標 `<= 10 秒`、cold 目標 `<= 30 秒`；超過仍可使用，但 UI 必須顯示真實進度與實測預估。
- 自動 mask 經人工修正後跑既有 Qwen 真機案例，黑區 `max_abs_diff` 必須仍為 `0`。

### 9.3 記憶體與生命週期

- segmentation 使用獨立的輕量 job state，不觸發 conversation image terminal finalization；它和 Qwen image inference 共用同一個高記憶體資源閘門，第一版不可同時跑。
- 分割器可在互動修 mask 期間短暫常駐，但開始 Qwen image job 前要依 benchmark 決定是否卸載。
- `/stop`、Web 取消、ccb 關閉都要終止分割器 process group。
- segmentation 進度與 image job 進度使用不同 mode／label，避免 UI 顯示「0/8 步」卻其實還在分割。

## 10. 詳細實作清單

### M0 — 契約與可測試骨架

- [ ] **M0.1** 在 `image_mask.py` 增加「正規化來源圖」與「驗證／儲存 browser mask」子命令；沿用 EXIF、尺寸、binary 與 atomic save 規則。
- [ ] **M0.2** 定義 draft id、revision、metadata schema、retention 與 active-job pinning。
- [ ] **M0.3** 定義 segmentation adapter、capability schema、job states 與共享高記憶體資源閘門，不先綁特定模型。
- [ ] **M0.4** 補設定預設值與驗證：manual editor、auto segmentation、timeout、retention、draft limit。
- [ ] **M0.5** 決定 Web upload 支援格式、bytes／pixels 上限與錯誤碼。

完成條件：所有 public contract 都有單元測試；尚未載模型也能建立、儲存、讀回一份 draft。

### M1 — 遮罩草稿 store

- [ ] **M1.1** 新增 `ccb/maskdrafts.py` 與 atomic metadata writes。
- [ ] **M1.2** 實作從對話圖片、本機 TUI path、Web upload 建立正規化 draft。
- [ ] **M1.3** 實作 immutable mask revision、SHA-256 與 optimistic concurrency。
- [ ] **M1.4** 實作 conversation ownership、path containment、symlink rejection。
- [ ] **M1.5** 實作 retention pruning；active job revision 必須 pin 住。
- [ ] **M1.6** 實作 conversation delete／ccb shutdown 的 cleanup 行為。

完成條件：並發儲存不覆寫、舊 revision 可重現、錯誤輸入不留下半份 draft。

### M2 — Web API 與畫布

- [ ] **M2.1** 加入 draft create/upload/get/source/mask/save/delete endpoints。
- [ ] **M2.2** 加入 allowlist JS／CSS static routes 與正確 MIME／cache headers。
- [ ] **M2.3** 建立 source-resolution mask canvas 與 overlay renderer。
- [ ] **M2.4** 完成 brush、eraser、zoom、pan、undo、redo、clear、select all、invert。
- [ ] **M2.5** 完成 dilate／erode、overlay opacity、全黑／全白提示。
- [ ] **M2.6** 在每張可用對話圖片加入「局部改圖」入口，另加本機上傳入口。
- [ ] **M2.7** 加入 dirty-state、revision conflict、重新載入與多分頁錯誤處理。

完成條件：使用者可只靠 Web 從來源圖建立正確同尺寸 mask PNG，重開 editor 後筆畫仍存在。

### M3 — Web fill job 銜接

- [ ] **M3.1** 在 server 增加 `submit_inpaint(draft, revision, prompt)`，不得把 `/inpaint` 當一般 LLM 訊息送出。
- [ ] **M3.2** submission 時 snapshot source／mask revision，呼叫既有 `imagegen.fill()`。
- [ ] **M3.3** Web fill job 沿用 owned opaque job id、FIFO、cancel、preview 與 terminal persistence。
- [ ] **M3.4** conversation user message 記錄人類可讀命令，不寫入絕對 mask path；machine metadata 可記 draft id／revision。
- [ ] **M3.5** 完成後可從 output 再按「繼續局部修改」，建立新 draft 而非覆寫舊 draft。

完成條件：Web 手動畫完後能真正跑 Qwen mask runner；黑區 pixel diff 為 0，失敗或取消不宣稱成功。

### M4 — TUI 整合

- [ ] **M4.1** 新增 `/mask` 與 `/inpaint-draft` parser、help、completion 與 quoted path 測試。
- [ ] **M4.2** 抽出可嵌入的 editor HTTP service；TUI 懶啟動同 process、loopback-only、ephemeral-port server。
- [ ] **M4.3** TUI controller 建立 draft、簽發短效 capability token、顯示 editor URL 並嘗試開啟瀏覽器。
- [ ] **M4.4** 建立跨 editor/TUI 的 draft／job event；只有目前 conversation 接收終態。
- [ ] **M4.5** TUI 顯示「等待遮罩確認」、「分割中」、「圖片排隊／執行」三種不同狀態。
- [ ] **M4.6** editor 關閉、token 過期、ccb stop、conversation switch 與 stale draft 都有可恢復行為。
- [ ] **M4.7** 保證既有 `/inpaint source mask -- prompt` 行為與腳本相容。

完成條件：從 TUI 一條 `/mask` 指令可進入 editor、提交 fill job、看進度／preview 並取消。

### M5 — 分割器選型與 adapter

- [ ] **M5.1** 建立不含私人照片、授權清楚的固定評測集與人工 ground-truth masks。
- [ ] **M5.2** 只依官方來源調查候選 backend 的授權、權重、prompt modes 與 Apple Silicon 支援。
- [ ] **M5.3** 對候選跑 cold／warm latency、memory、IoU、漏選、外溢與人工修正時間 benchmark。
- [ ] **M5.4** 將 benchmark JSON／摘要放進 `docs/benchmarks/`，選定第一個 backend 或如實判定不達標。
- [ ] **M5.5** 實作選定 adapter、preflight、progress、timeout、cancel 與乾淨錯誤。
- [ ] **M5.6** 驗證無權重／離線／低記憶體情境仍能回退手動畫筆。

完成條件：選型有可重現證據；沒有達標 backend 時，manual editor 可以獨立發布，自動分割維持關閉。

### M6 — 自動分割 UI

- [ ] **M6.1** editor 依 capability 顯示人物、衣物、points、box，而不是顯示無法使用的按鈕。
- [ ] **M6.2** points 支援正點／負點、刪點、重跑；box 支援重畫。
- [ ] **M6.3** segmentation result 以新 draft revision 或暫存候選呈現，接受前不覆寫手繪內容。
- [ ] **M6.4** 提供 replace／union／subtract 三種套用方式。
- [ ] **M6.5** 顯示 backend、耗時與結果狀態；不得把分割進度誤標成 Qwen 8-step。
- [ ] **M6.6** 自動結果套用後仍可 brush／erase／dilate 修正。

完成條件：人物與衣物案例都能先自動選取、人工修正、確認，再提交既有 Qwen fill job。

### M7 — 驗證、文件與 rollout

- [ ] **M7.1** 更新 README、USAGE、ARCHITECTURE、功能總覽與測試清單，清楚標示 manual／auto 能力及限制。
- [ ] **M7.2** 加入設定面板開關；manual editor 穩定後可預設開啟，自動分割在模型 gate 通過前預設關閉。
- [ ] **M7.3** 跑 focused tests、完整 unittest、OpenSpec strict validation 與瀏覽器實測。
- [ ] **M7.4** 跑裙子改寬褲真權重案例，記錄 mask、revision、耗時、preview、白區命中與黑區 exact diff。
- [ ] **M7.5** 做兩分頁 revision conflict、取消、伺服器重啟、磁碟滿、壞 PNG 與超大圖的對抗測試。
- [ ] **M7.6** 檢查 Git：不提交私人圖片、模型、token、生成圖、draft 或 segmentation cache。

完成條件：所有 acceptance criteria 通過，功能文件才從「規劃」改為「已實作」。

## 11. 測試矩陣

| 層級 | 建議測試位置 | 必測內容 |
|---|---|---|
| Mask helper | `tests/test_image_mask.py` | EXIF、尺寸、threshold、all-black、all-white warning、PNG export、dilate／erode |
| Draft store | `tests/test_maskdrafts.py` | opaque id、revision、hash、atomic write、ownership、prune、pin、symlink／traversal |
| Segmentation | `tests/test_segmentation.py` | capabilities、command、timeout、cancel、bad output、dimension mismatch、offline failure |
| Image runner | `tests/test_imagegen.py` | draft snapshot 傳入既有 Qwen fill、無 FLUX fallback、preview 與 pixel fence 不退化 |
| Resource／job managers | `tests/test_imagejobs.py`、`tests/test_segmentation.py` | segmentation 與 fill 不並行、進度區分、cancel、terminal immutability；segmentation 不落 conversation 終態 |
| TUI command | `tests/test_commands.py` | `/mask`、`/inpaint-draft`、quoted path、缺 prompt／draft、help／completion |
| TUI controller | `tests/test_controller.py` | 同 process editor server、ephemeral port、短效 token、跨介面事件、status、conversation ownership、fallback |
| HTTP API | `tests/test_server.py` | binary limits、MIME、Origin、revision 409、opaque routes、no path leakage、fill terminal |
| Web DOM | `tests/test_server.py` 或獨立 JS test | 座標轉換、pointer capture、undo/redo、dirty close、capability buttons、job submit |
| 真機 | `docs/benchmarks/`＋測試清單 | segmentation 品質／耗時、Qwen 命中、黑區 exact preservation、preview 順序 |

前端座標至少覆蓋：

- 原尺寸、縮小顯示、放大顯示。
- zoom 0.25×、1×、4×。
- 有 pan、無 pan。
- device pixel ratio 1、2。
- 畫布邊緣、快速拖曳、pointer 離開 canvas、觸控。
- 453×478 等非 16 倍數來源圖。

## 12. 驗收條件

### 12.1 Manual editor

- [ ] Web 不借助外部軟體即可建立和來源圖同尺寸的 mask。
- [ ] TUI `/mask` 可打開同一 editor，失敗時給可複製 URL 與既有 `/inpaint` fallback。
- [ ] zoom／pan 後畫下的像素仍落在正確 source coordinates。
- [ ] undo／redo、清除、反相、dilate 與儲存均可重現。
- [ ] 多分頁用舊 revision 儲存時收到 409，不會靜默蓋掉新遮罩。

### 12.2 Auto segmentation

- [ ] UI 只顯示 backend 真正支援的 modes。
- [ ] 產生的 mask 與正規化來源同尺寸，且最後落成 0／255 PNG。
- [ ] 使用者可在提交前手工修正。
- [ ] 模型缺失、逾時、取消或錯誤輸出不影響 manual editor。
- [ ] benchmark、授權與權重安裝方法有文件，沒有偷偷下載。

### 12.3 Qwen integration

- [ ] 所有新入口最後都呼叫 `imagegen.fill()` 與 repo-owned Qwen latent-mask runner。
- [ ] 沒有 FLUX 命令、下載或 fallback。
- [ ] Qwen fill job 維持 serial FIFO，可 `/cancel`，step／preview 單調更新。
- [ ] 成功只在最終 PNG 存在且 conversation 保存成功後宣告。
- [ ] 固定真機案例的黑區 `max_abs_diff=0`。

### 12.4 Security and privacy

- [ ] API 不回傳任何本機絕對路徑。
- [ ] 任意 draft id、conversation id、filename、query 都不能 path traversal。
- [ ] 非 loopback Host／Origin 仍被拒絕。
- [ ] 上傳大小、pixel count、frame count 與 MIME 都有限制。
- [ ] Git／文件不包含私人來源圖、mask、模型 cache 或 credential。

## 13. 建議設定

名稱可在 M0 定稿；預期語意如下：

```json
{
  "mask_editor_enabled": true,
  "mask_draft_retention_days": 7,
  "mask_draft_limit": 50,
  "image_segmentation_enabled": false,
  "image_segmentation_backend": "",
  "image_segmentation_timeout": 120
}
```

- manual editor 不需要新模型，完成安全與回歸後可預設開啟。
- auto segmentation 需要額外權重與實機 gate，第一版預設關閉。
- 不在 config 或文件內保存 Hugging Face token；下載認證只讀使用者既有環境。

## 14. 風險與對策

| 風險 | 對策 |
|---|---|
| 畫布顯示縮放造成 mask 座標偏移 | source-resolution canvas＋transform 反矩陣＋DPR 測試 |
| 衣物邊緣漏選，舊裙子像素被 pixel fence 保留 | 提供 1／2／4／8 px dilation，真機案例檢查邊界 |
| undo 複製整張大圖耗盡記憶體 | 只保存 stroke bounding-box patch，設定 history bytes 上限 |
| 兩個分頁覆寫草稿 | immutable revision＋`If-Match`＋409 conflict |
| 分割模型和 Qwen 同時吃記憶體 | 共用高記憶體閘門，開始 fill 前依 benchmark 卸載分割器 |
| 自動分割選錯衣物 | 結果永遠先顯示為可修草稿，不自動提交 |
| Web API 洩漏任意本機檔 | 建立時複製進 draft store；後續只用 opaque id |
| 新 UI 讓無瀏覽器 TUI 退化 | 保留 `/inpaint source mask -- prompt` |
| 新功能被誤寫成 Qwen-Image-2512 能力 | 文件與 UI 明示：segmentation／canvas 產 mask，Qwen-Image-Edit 執行改圖 |

## 15. 建議實作順序與依賴

```text
M0 契約
 └─ M1 Draft store
     ├─ M2 Web editor
     │   └─ M3 Web fill job
     │       └─ M4 TUI integration
     └─ M5 Segmentation benchmark + adapter
         └─ M6 Auto-seg UI
             └─ M7 Verification + rollout
```

最先交付的可用切片是 **M0 → M1 → M2 → M3**：先讓 Web 手動畫 mask 並真正跑 Qwen。自動分割不應阻擋 manual editor 發布；TUI 入口可在 Web editor 的 draft API 穩定後接上。

## 16. 不在本階段處理

- 原生 curses 像素級自由手繪。
- soft／feather mask 的生成權重語意。
- 多張來源圖共同一份遮罩。
- 雲端 segmentation API。
- FLUX.1-Fill 或其他替代 image edit 模型。
- 跨 ccb 重啟恢復正在執行的 segmentation／image subprocess。
- 把 segmentation model 暴露給 Qwen 當通用 vision tool；第一階段只服務 mask editor。

## 17. 維護原則

- 勾選任何項目前，要有對應程式變更與驗證證據。
- 只完成 UI mockup 不能把「遮罩繪製」標成已完成；必須能輸出正確 mask revision。
- 只產生 segmentation 圖不能把「自動分割」標成已完成；必須可修正、保存並接到 fill job。
- preview 不能當 final artifact，也不能滿足圖片任務完成契約。
- 若最終實作改變這份 API／檔案設計，先更新本文件的決策與理由，再修改現況文件。
