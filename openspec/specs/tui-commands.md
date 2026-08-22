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

## R-U7 · 標題列的欄位重要性

```
 ccb tui · [Qwen 本機·Qwen3.8-27B] · 📁 mlx-lm · 💬 對話標題   一次性提示
           └─ 用哪個 AI ─┘          └ 資料夾 ┘   └ 標題 ┘     └ 提示 ┘
```

由高到低：**用哪個 AI ＞ 在哪個資料夾 ＞ 一次性的提示 ＞ 對話標題**。

- **AI**：實際發生過「以為在跟 Qwen 講話、其實是 Claude 在回」（見 R-U4）
- **資料夾**：使用者會在不同專案間開 ccb（claude_codex、mlx-lm…），
  只顯示對話標題的話看不出自己現在在哪裡動手
- **提示排在標題前面**：提示只出現一次，標題隨時看得到

排版邏輯抽在 `build_header(cols, tag, folder, title, trailer)`，
`_draw_header` 與測試共用同一支——**不可以在測試裡複製一份**，
複製的話實作改了測試也抓不到。

寬度預算：`head ＋（" · 💬 " 6 欄 ＋ 標題）＋（"   " 3 欄 ＋ 提示）`。
資料夾名稱本身可能很長，最多吃掉剩餘寬度的一半。極窄畫面下依序犧牲
標題 → 提示 → 資料夾（裁短），最後還有一道硬裁保險。
測試鎖住「任何寬度下都不超出」這個不變式。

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

## R-U10 · 啟動畫面：先讓人看清楚狀況再開始

`ccb tui` 啟動時先開一個 `kind="startup"` 的浮層，顯示四件事：

| 欄位 | 內容 |
|---|---|
| 📁 專案 | 目前作用在哪個資料夾（過長時保留**尾端**，見下） |
| 🤖 AI | 目前後端與模型；並依模式顯示對應細節——claude 顯示權限、codex 顯示沙箱、qwen 顯示工具層與離線狀態、auto 列出路由表並在沒有 qwen 時警告 |
| 💬 對話 | 共幾個、最近一個是哪個（幾則、多久前） |
| 💾 交接檔 | 大小與最後更新時間 |

選項：繼續上次對話 / 開一個新對話 / 選擇其他對話 / 切換 AI。
Esc 等於「用目前的對話直接開始」。可用 `tui_startup: false` 或
`ccb tui --no-splash` 關掉。

**理由**：舊版一開就靜默載入最近的對話，什麼都不問——很容易在不知情的情況下
接續一段不相干的舊對話，而且當時連目前用哪個後端都沒顯示（見 R-U4 的 bug 記錄）。

三個實作細節不可省略：

1. **啟動畫面要獨佔版面**：`draw()` 在 startup 浮層開著時跳過 `_draw_conversation()`。
   否則舊對話會從浮層兩側露出來，而這一刻使用者還沒決定要不要接續它。
2. **長路徑保留尾端**：`_shorten_path()` 從後往前收，輸出 `…/父目錄/專案名`。
   直接截尾會把最重要的專案名切掉。
3. **截斷一律依顯示寬度**：CJK 是雙寬字元，用 `len()` 算會讓「（4 則 · 5 分鐘前）」
   這種關鍵資訊被擠掉。`_clip_w()` 依 `display_width` 截；`_addstr()` 被截斷時補「…」，
   讓使用者知道後面還有東西。
4. **空白對話的特例**：目前對話沒有訊息時，第一個選項改成「繼續最近的對話」
   （指向最近一個有內容的），第二個改成「使用目前的空白對話」。
   否則剛開完新對話再進來，等於沒得選。

## R-U11 · `/scope`：專案外的目錄只放寬「讀取」

`Workspace(extra_roots=[...])` 定義額外的**唯讀**根目錄，
`resolve(path, for_write=True)` 只認主 root，`for_write=False` 才接受 extra_roots。
`write_file` / `edit_file` 一律傳 `for_write=True`。

**解決的情境**（真實發生過）：使用者在 `claude_codex` 裡開 ccb，問
「`/Users/lars/Desktop/LLM類/mlx-lm/xxx.md` 這份文件在說什麼」。
Qwen 呼叫了 `read_file`，被路徑邊界擋下——邊界做對了事，但使用者只是想讀一份檔，
當時的兩條路（開 `full-access`、或把檔案複製進專案）都太重。

`/scope` 是第三條路：只放寬讀取，寫入仍然只能在專案內，危險指令攔截也完全不動。
臨時範圍存在 controller（只影響本次工作階段），永久的寫在 config 的 `qwen_extra_roots`。

**邊界的錯誤訊息必須可執行**：擋下時要明講
「請告訴使用者可以用 `/scope <父目錄>` 把它加進唯讀範圍，或用 `/qperm full-access` 解除限制」，
而不是只說「不在允許範圍內」。系統提示詞也要教模型主動提這件事——
實測顯示模型在被擋下時會自己想辦法（叫使用者 `cp` 檔案進來），
不告訴它有 `/scope`，它就給不出最省事的那個答案。

## R-U12 · 貼上多行文字不可被逐行送出

啟動時開啟 bracketed paste（`\x1b[?2004h`），離開時關閉。
`_next_key()` 把 `\x1b[200~` / `\x1b[201~` 轉成內部訊號，事件迴圈據此維護
`self.pasting`；`pasting` 為真時 `\r` 走 `inp.newline()` 而不是 `_submit()`。

**理由**：終端機貼上時，換行就是 `\r`。沒有 bracketed paste 的話，
貼一段程式碼進來會在**每個換行處直接送出**，被切成好幾則訊息——
對一個聊天工具來說這是很惱人的行為，而且送出去的內容還是殘缺的。

驗證方式刻意用「存下來的訊息內容」而不是螢幕文字：curses 會在字元之間插入
游標定位與字集切換序列，比對畫面極不穩定（試過，`PASTEA` 會被切成
`P` + 游標序列 + `ASTEA`）。測試用假後端真的按下 Enter 送出，
再檢查對話檔裡是否恰好一則、內容是否為 `PASTEA\nPASTEB\nPASTEC`。


## R-U13 · 從啟動畫面繞路，不算「做了決定」

啟動畫面的四個選項分兩類：

| 類型 | 選項 | 關掉之後 |
|---|---|---|
| **做決定** | 繼續上次對話、開一個新對話、（在對話清單裡）選定某個對話 | 進入該對話 |
| **繞路** | 選擇其他對話…、切換 AI…、⚙ 調整設定… | **回啟動畫面**重新選 |

由 `_View.from_startup` 記錄「目前的子浮層是不是從啟動畫面進來的」；
`_back_to_startup()` 在子浮層關閉（Esc、或選取完成）時把啟動畫面叫回來。
子浮層的標題也要跟著改成「Esc 回上一頁」而不是「Esc 關閉」。

**這是踩過的 bug**：原本按「⚙ 調整設定…」會先關掉啟動畫面再開設定，
設定關掉之後就直接落回「上次那個對話」——可是按設定不等於決定要接續哪個對話，
使用者只是想調個東西。**繞路不能替使用者做決定。**


## R-U14 · 整頁的浮層要獨佔畫面；一次性的回饋不能被擠掉

**獨佔畫面**：`startup` 與 `settings` 這兩個「整頁」浮層，`draw()` 要跳過對話區的繪製。
小選單（model / skills / conv）維持疊在對話上——選對話時看得到脈絡比較好選。

理由：設定面板疊在一長串回覆上時，對話文字會從浮層兩側穿插進來，
整個畫面糊成一片，使用者看不出自己改了什麼（實際回報：「根本沒改」）。

**回饋優先於標題**：標題列的格式是 `ccb tui · [後端] 📁 標題   提示訊息`。
空間不夠時要**截標題、保提示**，因為標題隨時看得到、提示只出現一次。
原本是直接把提示接在標題後面，遇到長對話標題就整段被推出畫面外——
改了設定卻完全沒有任何回饋，看起來就像沒生效。

## R-U15 · 舊設定檔要能還原

`ensure_shared()` 會把當下的 DEFAULTS 整份寫進 `config.json`，所以**之後版本新增的
預設值不會自動出現在既有專案裡**。功能仍然正確（`Project.config` 是 DEFAULTS 疊上
config.json），但使用者看不到、也拿不到新的預設內容。

最痛的是 `routes`：舊版只有 `backend`/`model`，沒有 `description`/`keywords`。
分類器的提示詞會變成「（未描述）」、關鍵字 fallback 全空，**分類品質默默下降而
使用者不會發現**。

因此：`ccb route` 偵測到有類別缺 `description` 時要警告，並提供
`ccb route reset` 還原成當前版本的預設路由表（只動 `routes` 與 `bias_models`，
其他設定原樣保留）。


## R-U16 · 行程比原始碼舊時，要自己講出來

Python 只在啟動時讀一次 `.py`。`ccb tui` 跑著的時候改原始碼（git pull、正在開發），
對那個行程完全沒有影響——但畫面上看不出來，使用者會以為「說修好的東西沒生效」。

`util.source_changed_since_start()` 比對 `ccb/` 底下所有 `.py` 的 mtime 與行程載入
時間；有比較新的就在啟動畫面顯示：

```
⚠ 程式碼在本次啟動後又更新了（20:46）——離開再重開 ccb 才會生效
```

**這條規則來自兩次真實誤會。** 其中一次有精確證據：使用者的 `ccb tui` 行程啟動於
20:39:33，而修正的 commit 在 20:46:32——晚了 7 分鐘。使用者回報的症狀
（Esc 會回來但畫面很醜）正好對應「有前一個修正、沒有後一個修正」的那個版本區間。
