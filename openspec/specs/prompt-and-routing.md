# 規格：提示詞設定檔與自動路由取向（`ccb/prompts.py`、`ccb/chat/router.py`）

這兩件事的共同原則：**行為由 `.ai-shared/config.json` 與 `.ai-shared/prompts/` 決定，
程式碼裡不寫死任何類別、關鍵字或取向文字。**

---

## R-P1 · 取向存成檔案，不是設定字串

一份取向＝`.ai-shared/prompts/<名稱>.md` 一個檔案，`prompt_profile` 只存名稱。

**理由**：取向指示動輒好幾段。塞進 JSON 要跳脫換行、難讀難改，也沒辦法當獨立檔案
版控。存成 Markdown 之後可以用任何編輯器改、可以進 git、可以備好幾份切換。

上限 `MAX_PROFILE_CHARS = 20_000`。**不是技術限制，是設計限制**——提示詞越長越稀釋
重點，對本機小模型尤其明顯（教材 ch2/ch4 的一致結論）。

## R-P2 · 名稱要當檔名用，必須先正規化

`normalise_name()` 拒絕：空白、含 `/` 或 `\`、`.`／`..`、非「中英文數字底線空白點減號」、
超過 59 字。會自動去掉結尾的 `.md`。

**理由**：名稱直接變成檔名，放行 `../` 等於可以寫到專案外。

## R-P3 · 三個後端的生效路徑與時機不同，且必須講清楚

| 後端 | 走哪條路 | 何時生效 |
|---|---|---|
| Qwen | 併進系統提示詞（`engine` 把它接在 `qwen_system_prompt` 前面） | **下一則訊息** |
| Claude | 寫進 `CLAUDE.md` 的 `<!-- ccb:prompt:begin -->` 受管區塊 | **它下一個新 session** |
| Codex | 寫進 `AGENTS.md` 的同名區塊 | 同上 |

**理由**：Claude/Codex 的 harness 在它們自己的 CLI 裡，ccb 沒有插手其系統提示詞的
管道；而 `CLAUDE.md` / `AGENTS.md` 正是官方設計給「專案層指示」的地方。
這個時間差**一定要在 UI 與文件裡明講**，否則使用者會以為切換沒生效。

`ccb prompt use` 與 `/prompt` 都會同時做兩件事：寫 config、重寫兩個記憶檔。

## R-P4 · 取向區塊與交接區塊必須各自獨立

`<!-- ccb:begin -->`（交接指示，`ccb init` 管）與 `<!-- ccb:prompt:begin -->`
（使用者取向，`ccb prompt` 管）是兩個獨立區塊。換取向不得動到交接指示，反之亦然。

清空取向時要**移除整個區塊**；若記憶檔本來就不存在，不得為了清空而生出空檔案。

## R-P5 · 取向讀不到就等於沒有取向

`active_text()` 在設定檔遺失／讀取失敗時回空字串，**絕不拋例外**。
使用者手動刪掉 `.md` 檔只該讓取向失效，不該讓送訊息整個掛掉。

## R-P6 · 路由的每個類別自帶「描述」與「關鍵字」

```json
"routes": {
  "local": {"backend": "qwen", "model": "",
            "description": "明確要求用本機模型／離線處理，或內容敏感不想送出這台電腦",
            "keywords": ["本機", "離線", "隱私", "local", "offline"]}
}
```

- `description` → `build_prompt()` 用它組出分類提示詞。**改描述就改變分類取向。**
- `keywords` → 分類器不可用／逾時時的 fallback。順序即優先序（依 config 排列）。

**新增一個類別只要加一個 key**，分類提示詞與關鍵字表都會自動跟上——
程式碼裡不得再出現寫死的類別清單。

預設含 `local → qwen`，所以自動模式現在真的會用到本機模型
（這是 R-U4 那個「我明明開 Qwen 卻是 Claude 回話」事件的後續補強）。

## R-P7 · 誰來分類是可選的

`router_backend`：

| 值 | 行為 | 代價 |
|---|---|---|
| `claude`（預設） | 用 `router_model`（haiku）分類 | 每則訊息都打一次雲端 |
| `qwen` | 用本機模型分類 | **只在服務已載入時才用**；沒載入就退回關鍵字 |
| `keyword` | 完全不呼叫模型 | 最快最省、完全離線，準度較低 |

`qwen` 不得為了分類去載入 52 GB 權重——那是本末倒置。

## R-P8 · `route_bias` 套在路由結果之上，不改路由表

| 取向 | 行為 |
|---|---|
| `balanced` | 照 `routes` 表 |
| `local` | 一律改用 Qwen，**但 `image` 類別除外**（本機沒有生圖能力） |
| `quality` / `fast` | **維持路由決定的後端**，只把模型換成 `bias_models` 指定的 |

`quality`/`fast` 只換模型不換後端，是為了保留 routes 表裡「哪一類該給誰做」的判斷；
使用者調的是「用力程度」，不是「換人做」。

取向若造成改變，`reason` 要帶出來（例如「關鍵字 → code（取向 local → 改用本機 Qwen）」），
讓使用者在畫面上看得到為什麼被路由到那裡。

## R-P9 · 設定寫壞不得讓對話停擺

`_routes()` 會逐項檢查：非物件的類別略過、未知 backend 退回 `claude`、
`keywords` 非清單視為空。全部壞掉時給一個保底的 `general → claude`。
`classify()` 對外承諾**永不拋例外**。

## R-P10 · 網頁設定面板：只開白名單，且每個值都要驗

`POST /api/settings` 是**唯一一條讓瀏覽器改 `config.json` 的路徑**，所以：

1. **白名單**：只接受 `_ENUMS`（route_bias / router_backend / qwen_permission /
   claude_permission / codex_sandbox）、`_BOOLS`（qwen_tools / qwen_allow_network /
   qwen_project_memory）、`qwen_max_iterations`、`prompt_profile`。
   其他 key 一律回 400。**不得**做成「把 body 直接 update 進 config」——
   那等於讓網頁能改 `qwen_python`、`qwen_model_path` 這種**會被拿去執行**的路徑。
2. **列舉值逐一比對**，數值夾在 1–40，`prompt_profile` 先確認讀得到才寫。
3. 改 `prompt_profile` 時要順帶重寫記憶檔，並在回應訊息裡講出 R-P3 的時間差
   （「Qwen 下一則就生效，Claude／Codex 要等它們開新 session」）。

面板本身：側欄「＋ 新對話」下方的 `⚙ 設定` 按鈕開啟。改動即時套用（每個
select 的 onchange 各發一次 PATCH），不做「儲存」按鈕——少一個會忘記按的步驟。
成功／失敗訊息顯示在面板底部；`full-access` 與「允許網路」會顯示紅色警告。

多分頁一致性：套用成功後 broadcast `settings_changed`，其他分頁若正開著面板就重抓。


## R-P11 · 每個介面都要有「調得到」的入口，不是只看得到

三個介面的設定入口：

| 介面 | 入口 |
|---|---|
| CLI | `ccb prompt` / `ccb route` |
| TUI | 啟動畫面的 `⚙ 調整設定…`，或隨時 `/settings`（`/set`、`/config`） |
| 網頁 | 側欄「＋ 新對話」下方的 `⚙ 設定` 按鈕 |

**這條規則是踩過兩次才補的。** 第一版只做了 CLI 與 TUI 指令，網頁完全沒有設定 UI；
補完網頁之後，TUI 的啟動畫面雖然**顯示**了取向與權限，卻沒有任何地方可以**改**——
使用者兩次都問「設定在哪裡」。

推論：把狀態顯示出來會讓人想調它。**顯示了什麼，就要在同一個地方能調什麼。**

TUI 浮層的互動：`↑↓` 選、**Enter 就地切到下一個值、不關閉**（調設定通常要連調好幾項）、
Esc 關閉。權限／沙箱／滑鼠這類會影響當下工作階段的項目，除了寫設定檔也要立刻套用
（例如切換滑鼠要同步改終端機的回報模式）。

前後端的可調項目必須一致：`ChatServer._BOOLS` 白名單開了什麼，網頁面板與 TUI 清單
就要有對應的控制項，否則會出現「API 改得了、介面上找不到」的落差。


## R-P12 · Token 用量要看得到，而且要自動壓縮

**為什麼不用真正的 tokenizer**：ccb 只用標準函式庫，而唯一有 Qwen3 tokenizer
的 `mlx_lm` 在另一個 venv 裡，載不進來。硬要載就得讓 ccb 依賴 mlx-lm，
違反「零相依」的前提。

**替代做法（`ccb/chat/tokens.py`）**：每次回覆都會拿到**真實的** `prompt_tokens`，
而後端知道自己送了多少字元（`usage["input_chars"]`）——兩者相除就是這個專案、
這種語言混合下的真實比例。用 EMA（新樣本佔三成）收斂，存在
`conv.ui["chars_per_token"]`。異常樣本（比例落在 0.5–8.0 之外、除數為零）直接忽略。

預設 1.6 是中英混合的保守值（純中文約 1.0–1.3、純英文約 3.5–4）。

**顯示**：底部統計列 `🧮 52.3k/120k (43%)`，達門檻加 `⚠`。`/context` 給完整數字
與目前的校準比例。使用者撞過記憶體牆，沒有數字就不知道離牆多遠。

**自動壓縮**：`engine.run_turn` 在組 prompt **之前**呼叫 `maybe_auto_compact()`
（壓完才有意義，不然這回合照樣送整份）。達 `auto_compact_at`（預設 0.75）
乘上 `context_window_tokens`（預設 120,000）就壓一次。

三個必要條件：
1. **要講出來**——壓縮會呼叫一次模型，是有感的延遲，不講使用者會以為卡住了
2. **失敗不可以動到對話**——摘要器掛了就照原樣送出，只留一則說明
3. 沿用 `/compact` 的機制，所以**壓縮前一樣會備份**（R-U5）

注意這跟 R-H14 的 microcompact 是**兩個不同層次**：
microcompact 是「一個回合內」清工具結果（不呼叫模型），
auto-compact 是「跨回合」把舊訊息換成摘要（要呼叫模型）。兩個都需要。
