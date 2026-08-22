# 規格：斜線指令、對話壓縮與介面狀態（`ccb/chat/commands.py`、`compact.py`、`tui.py`）

---

## R-U1 · 指令只有一份真相

所有指令定義在 `commands.COMMANDS`（`Command` dataclass：name / group / summary /
handler / arg_hint / aliases）。`help_lines()`、`suggest()`（Tab 補全與提示列）、
`did_you_mean()`（錯字建議）、`dispatch()` 全部由這份清單導出。

**加指令＝加一筆 `Command`**，不需要動說明文字、補全或分派邏輯。
反過來說：**不得**在 controller 或 tui 裡直接寫 `if cmd == "/xxx"`。

## R-U2 · 補全要顯示使用者實際打的那個名字

`suggest()` 回傳 `Suggestion(name, command)`，`name` 是**比對到的名稱**，可能是別名。

理由：打 `/cl` 命中的是 `/new`（別名 `/clear`）。若提示列顯示「/new」，使用者
會看不懂為什麼打 `/cl` 冒出 `/new`。顯示 `/clear`、並在說明後面補「（＝/new）」才對得起來。

Tab 的行為對齊 shell：唯一候選就補完，多個候選補到共同前綴為止，候選清單交給提示列。

## R-U3 · controller 不碰終端機，view 不碰業務邏輯

只有檢視層做得到的事（開浮層、把文字填回輸入框、切換終端機滑鼠回報），
由 controller 用 `request_view(kind, payload)` 排隊，view 在處理完輸入後用
`take_view_requests()` 執行。目前的 kind：`overlay` / `input` / `mouse`。

理由：`commands.py` 的 handler 只拿得到 controller。若讓它直接碰 curses，
`tests/test_commands.py` 就得起一個真的終端機才能測。

## R-U4 · 後端選擇是**對話的屬性**，必須持久化

`conv.ui = {"mode": ..., "model": ...}`，由 `remember_ui()` / `recall_ui()` 存取，
隨對話 JSON 一起存檔。三個時機要恢復：TUI 啟動載入最近對話、`select_conversation()`
切換對話、網頁 `renderState()` 收到 `current.ui`。`/new` 開新對話**沿用**目前的後端。

> **這條規則是為了修一個真實的 bug。** 舊版 `TuiController.__init__` 寫死
> `self.mode = "auto"`、網頁寫死 `let backend = "auto"`，重開 ccb 後選擇就悄悄消失；
> 而預設 `routes` 表裡沒有任何類別會選到 `qwen`，所以使用者「明明開了 Qwen」
> 卻總是 Claude 在回話，而且畫面上當時也沒把後端放在標題列（`_draw_header` 算了
> `mode` 卻沒用，是死碼）。三個問題疊在一起才讓它這麼難察覺。
>
> 對應措施：持久化（本條）＋ 標題列顯示 `[Qwen 本機]`（R-U7）＋ `/route` 明講
> 「目前沒有任何類別會路由到 Qwen」。

## R-U5 · 壓縮必須可逆、可見、且修正水位線

`/compact` 的三個硬性要求：

1. **先備份**：`compact.archive()` 把壓縮前的完整對話寫到 `chat/archive/<cid>-<ts>.json`。
   摘要爛掉或使用者反悔時救得回來。
2. **看得見**：舊訊息換成一則 `role="summary"` 的訊息（帶 `covers=N`），
   四個渲染層各自明確標示「這裡壓縮過」——
   `build_messages` 放 user 位置並加「（先前 N 則對話的摘要）」前綴、
   `_format_gap` 用 `【先前 N 則對話的摘要】`、`tuiview` 用 `✻` meta 樣式、
   網頁用 `.msg.summary`。
3. **修正水位線**：`backends[*].seen` 是**訊息索引**，壓縮後整串前移，
   必須改成 `min(len(new), max(0, seen - cut + 1))`（`seen == 0` 維持 0）。
   不修正的話下一次交接會算出錯誤的缺口，把不該重送的內容再送一次或漏送。

`/recap` 走同一個摘要器但**不修改對話**，只顯示。

## R-U6 · ccb 自己發的請求要帶 `<ccb-internal>`

摘要 prompt 以 `markers.CCB_INTERNAL_MARKER` 開頭，`claude_source.py` 與
`codex_source.py` 的 `_SKIP_MARKERS` 會把整筆丟掉。

理由：摘要走的是真的 Claude/Codex CLI，會被記進它們的 session 紀錄，
而 `ccb sync` 又會收割那些紀錄——不擋的話 HANDOFF.md 會被摘要 prompt 洗版。

## R-U7 · 目前用哪個 AI 要出現在最顯眼的地方

標題列格式：`ccb tui · [模式·模型] 📁 對話標題`。底部統計列也有一份，但標題列是主要的。

## R-U8 · 滑鼠回報預設關閉

`?1000h`（X11 滑鼠回報）會讓終端機的左鍵按下/放開被程式收走，
使用者就**無法框選複製**。對聊天工具來說「複製 AI 的回覆」比滾輪重要，
所以 `tui_mouse` 預設 `false`，滾輪由 `/mouse` 自行開啟。

替代方案要在 `/help` 講清楚：捲動用 PgUp/PgDn；複製用 `/copy`（比框選可靠，
不會把行號和邊框一起框進去）；滾輪開著時想框選可按住 Option（iTerm2）/
Fn（macOS 內建終端機）/ Shift（多數 Linux 終端機）。

## R-U9 · 會花時間的指令走 `_run_background`

`/compact`、`/recap`、`/sync` 會呼叫模型或掃檔案，一律透過
`controller._run_background(status, work)` 執行：跟送訊息共用同一把 `busy_lock`，
所以不會跟回覆撞在一起，也能被 `/stop` 中斷。
