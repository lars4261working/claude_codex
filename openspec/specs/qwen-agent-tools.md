# 規格：本機 Qwen 工具層（`ccb/agent/tools.py`、`sandbox.py`、`limits.py`）

適用範圍：只有 `qwen` 後端會用到這一層。Claude / Codex 有自己的工具，ccb 不介入。

---

## R-T1 · 工具集固定為 7 個，且不得動態增減

`read_file` / `write_file` / `edit_file` / `list_dir` / `glob_files` / `search_text` / `run_bash`。

**理由**：教材（AI-Agent 精讀課 ch4 實驗 4-5）實測，工具數量一多，小模型的選擇準確率明顯下降；
120 個工具全量注入對 Qwen3-4B 是災難。這 7 個已覆蓋「讀 / 寫 / 改 / 列 / 找檔 / 找字 / 執行」。

要新增工具前，請先確認它不能用現有 7 個組合出來。加工具的成本是**所有既有工具的準確率**。

## R-T2 · 工具 schema 必須位元組穩定

`TOOL_SPECS` 是模組層級常數，描述文字與 schema 一旦定案就不要在執行期拼接或依條件改寫。

**理由**：工具定義會被 chat template 放進 prompt 前綴，改一個字元就讓 mlx_lm 的 prompt cache
整段失效（教材 ch2「KV Cache 三鐵律」）。

## R-T3 · 參數型別只能宣告 `string` 或 `boolean`

數值參數（`offset` / `limit` / `max_results` / `timeout`）一律宣告成 `"type": "string"`，
描述裡寫明「整數字串」，實際轉型由 `tools._as_int()` 寬鬆處理（用正規表示式抓第一個整數，
抓不到就用預設值）。**不得**宣告 `integer` / `number` / `array` / `object`。

**理由**：見 `project.md` 實測 3。`qwen3_coder` parser 對 `string` 是原樣回傳、永不拋例外；
對其他型別會呼叫 `int()` / `json.loads()` / `ast.literal_eval()`，失敗時 mlx_lm 會**靜默丟掉
整個 tool call**，我們連補救的機會都沒有。`boolean` 走 `param_value.lower()=="true"`，
同樣不會拋例外，所以是安全的。

## R-T4 · 路徑邊界是硬邊界

所有檔案工具的路徑一律經 `Workspace.resolve()`：

1. 相對路徑相對於**專案根目錄**（不是 process cwd）
2. `expanduser()` → 若非絕對路徑則接在 root 後 → `resolve()`（跟著解 symlink）
3. 檢查 `resolved == root or root in resolved.parents`，否則 `ToolError`

只有 `full-access` 模式跳過第 3 步。

**理由**：`resolve()` 先解 symlink 再比對，才擋得住「專案內的 symlink 指到外面」。
參考實作（claw-code 的 `file_ops.rs::normalize_path`）只做 canonicalize、沒有比對根目錄，
`../../..` 就能跑出去——這是我們刻意補起來的洞。

## R-T5 · 權限三級，工具自己宣告需求

| 模式 | 等級 | 可用工具 |
|---|---|---|
| `read-only` | 0 | read_file、list_dir、glob_files、search_text |
| `workspace-write`（預設） | 1 | 全部 7 個 |
| `full-access` | 2 | 全部 7 個，且解除路徑邊界與危險指令攔截 |

`available_tools()` 依等級過濾**送給模型的 schema**（模型看不到就不會呼叫），
`execute()` 另外再檢查一次（防止保底文字解析路徑繞過過濾）。兩層都要有。

## R-T6 · 指令攔截是軟邊界，且必須誠實記載

`Workspace.check_command()` 用正規表示式黑名單擋破壞性指令（`rm -rf`、`sudo`、`mkfs`、
fork bomb、關機、`git push`…）與網路指令。

**這擋得住模型手滑，擋不住蓄意繞過**（`e""cho`、base64 解碼後執行、寫個腳本再跑）。
文件裡不得暗示這是沙箱。`full-access` 等於把 shell 交給模型，README 與 `ccb tools` 都要警告。

## R-T7 · 預設離線

`qwen_allow_network` 預設 `false`，`curl` / `wget` / `ssh` / `git clone` / `pip install` /
`npm install` / `brew install` 等一律擋下。

**理由**：README 對使用者承諾「Qwen 的對話不會離開這台 Mac」。工具層若放任模型 `curl` 出去，
這個承諾就破了。要開必須使用者自己在 `config.json` 明確打開，且 `ccb tools` 會警告。

## R-T8 · 沒讀過的既有檔案不得覆寫

`write_file` 若目標檔案已存在，而 `ToolContext.read_files` 裡沒有它（= 這個回合還沒 `read_file`
讀過），一律拒絕並提示改用 `edit_file`。

**理由**：盲目覆寫是最容易造成不可逆資料遺失的一步。這是 Claude Code 的同款規則。

## R-T9 · `edit_file` 的 `old_text` 預設必須唯一

出現 0 次 → 錯誤（提示先讀檔確認縮排與全形空白）；
出現 >1 次且 `replace_all` 非真 → 錯誤（訊息要帶出**實際出現次數**，模型才知道要加多少前後文）；
`old_text == new_text` → 錯誤。

## R-T10 · 截斷必須看得見

所有截斷都走 `limits.clip()`（頭 2/3、尾 1/3，中間插入「已省略 N 字元」說明）或
明確的行數提示（`read_file` 的 header 會寫「後面還有 N 行未讀」）。

**禁止靜默截斷**：模型看不到省略標記就會以為自己讀完了，然後給出錯誤結論。

上限值一律定義在 `limits.py`，**不得**散落在各工具裡。

## R-T11 · 工具失敗不得拋出例外到迴圈外

`tools.execute()` 捕捉 `ToolError`（可預期）與所有其他例外（非預期），一律轉成
`"錯誤：…"` 字串回給模型。

**理由**：工具層錯誤要塞回上下文讓模型自己糾正（教材 ch5），不是終止會話。
真正該停手的是「連續失敗」，由 harness 的熔斷器負責（見 `qwen-agent-harness.md` R-H4）。

## R-T12 · 掃描一律跳過雜訊目錄與二進位檔

`_SKIP_DIRS`（`.git`、`node_modules`、`__pycache__`、`.venv`、`dist`、`build`…）與
`_BINARY_EXTS`／前 4 KB 含 null byte 的檔案，在 `glob_files` / `search_text` 中一律跳過。

**理由**：省時間，也避免把 `.git` 物件或 safetensors 權重餵進模型上下文。

## R-T13 · 不受信任的邊界跟著資料走，不是跟著工具走

`read_webpage` 的回傳有 `delimit_untrusted_content()` 包著，`download_file` 也很小心
（只存不開、不解壓、不執行）。但檔案落地之後就跟專案裡其他檔案長得一樣了：
下一輪 `read_file` 讀它，內容以一般工作區文字的身分進入上下文——**邊界在寫入的那一刻掉了**。

`ccb/agent/provenance.py` 記住哪些路徑是從網路來的（`.ai-shared/provenance.json`，
有界、原子寫、讀壞了就降級）。`read_file` 命中就把內容包進不受信任邊界，
並在邊界外附上來源 URL（照 `read_webpage` 的做法，邊界外只放核心驗證過的欄位）。

刻意的界限：

- **只記網路工具寫進來的檔案。** 到處都標等於沒標。
- **沒有紀錄不等於可信，只等於「不知道」。**
- **寫失敗不可以讓下載失敗。** 少一筆 provenance 是降級，工具結果會說一聲（R-T10 精神）。
- **不追蹤複製。** 模型用 `run_bash` 把檔案複製到別處就追不到了；shell 本來就是軟邊界
  （R-T6），在這裡假裝追得到只是演戲。

同一條規則往上一層：**子代理的筆記會繼承它讀過的來源**。`run_explore` 檢查子迴圈的
事實紀錄，只要碰過帶 URL 的來源，回給上層的筆記就整段包進邊界並列出來源。
上層拿子代理的話當事實往下推（R-H22 就是為了省上下文才這樣設計的），
所以不受信任不能停在子代理那一層。

## R-T14 · `full-access` 每個回合要問一次

R-T6 已經誠實寫明指令攔截是軟邊界。在那個前提下，`full-access` 原本是一個開關：
切下去之後整段對話都是敞開的。現在改成**一個回合問一次**——使用者看得到實際要跑的
指令，授權不會累積到下一個回合，`workspace-write`（預設）完全不受影響。

- 問不到人就**擋下來**（fail closed）。沒有人在環的 `full-access`，
  就只是「模型可以在這台機器上跑任何東西」。
- 拒絕回一個可行動的工具錯誤，不是終止回合——模型該換做法，而不是死在那裡。
- `qwen_full_access_confirm` 預設 `true`；關掉等於回到舊行為，只在你完全信任這個專案時才關。
- 這仍然**不是沙箱**。它把一次不可逆的動作變成有人在環的動作，如此而已。
