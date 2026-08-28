# Qwen 精確 token、結構化文件與 MCP

> 現況日期：2026-08-26。本文只描述已實作的第一階段範圍與安全邊界。

## 精確 token 計數

`qwen_exact_tokens` 預設為 `true`。ccb 不在 system Python 重裝
`transformers`，而是用設定中的 `qwen_vlm_python`／`qwen_python` 啟動一個
只載 tokenizer 的常駐 JSON-lines helper，直接套用 `qwen_model_path` 內的 Qwen
chat template。

| 畫面／請求 | 計數來源 | 標示 |
|---|---|---|
| TUI `/context`、`/status`、auto-compact 水位 | Qwen tokenizer＋完整已存對話模板 | `精確` |
| 純文字模型請求 | system、history、當前訊息、工具 schema 與 generation prompt 的完整 chat template | `精確` |
| 含圖片的 MLX-VLM 請求 | `/v1/responses/input_tokens`，包含 server 的圖片前處理 | `精確；包含圖片` |
| helper、模型路徑或 image token endpoint 不可用 | 校準過的字元估算 | 明確顯示 `估算` 與原因 |
| 模型完成後 | MLX server 回傳的 usage | 最終觀測值，優先於預檢 |

同一個 Python／模型組合只載一次 tokenizer；相同 payload 使用有界 LRU cache。
設定、模型路徑、訊息、工具 schema 或 template kwargs 改變時 cache key 也會改變。

相關設定：

```json
{
  "qwen_exact_tokens": true,
  "qwen_tokenizer_timeout": 5,
  "context_window_tokens": 120000
}
```

`context_window_tokens` 仍是 ccb 用來顯示百分比與決定 auto-compact 的保守參考
視窗，不是宣稱模型硬上限；分子現在可精確計數。圖片 endpoint 不可用時，ccb
不會把「只含文字 placeholder 的模板 token」冒充成完整圖片請求 token。

## PDF／Word／Excel／PowerPoint

Qwen 靜態工具層新增兩個工具：

- `read_document`：結構化讀取 `.pdf`、`.docx`、`.xlsx`、`.pptx`。
- `edit_document`：把已讀過的 `.docx`、`.xlsx`、`.pptx` 修改後另存新檔。

自然語言例子：

```text
讀取 reports/quarterly.pdf 的第 2–5 頁，整理每頁重點。
讀取 data/book.xlsx 的 Summary,Revenue sheets，列出公式與值。
先讀 template.docx，把「舊公司」換成「新公司」，另存 output.docx。
把 book.xlsx 的 Sheet1!B2 寫成 42，另存 book-updated.xlsx。
```

### 讀取結果

| 格式 | 回傳結構 | `selector` |
|---|---|---|
| PDF | `pdfinfo` metadata 與 `pdftotext -layout` 頁文字 | `2-8`，最多 50 頁 |
| DOCX | 文件順序的段落與表格 | 不需要 |
| XLSX | sheet、cell reference、值、型別與 formula | sheet 名，多個以逗號分隔 |
| PPTX | 數字順序的 slide 與段落 | `2-8` |

`max_items` 預設 300、硬上限 1000。PDF 需要本機可找到 Poppler 的
`pdfinfo` 與 `pdftotext`；缺少時會回明確錯誤，不會把 PDF 當純文字猜測。

### 修改格式

修改前，來源必須在同一回合先成功 `read_document`，且 mtime 沒有在兩次操作間
改變。`output_path` 必須位於寫入邊界內、與來源不同、副檔名相同，而且尚不存在。

DOCX／PPTX 的 `operations`：

```json
[
  {"old": "舊文字", "new": "新文字"},
  {"old": "2025", "new": "2026"}
]
```

XLSX 的 `operations`：

```json
[
  {"sheet": "Sheet1", "cell": "B2", "value": 42},
  {"sheet": "Sheet1", "cell": "C2", "value": true},
  {"sheet": "Summary", "cell": "D8", "formula": "SUM(D2:D7)"}
]
```

一次最多 100 個操作，操作 JSON 最多 200,000 字元。輸出先在同一目錄建立暫存
package、重新驗證，再以 no-overwrite atomic link 發布；未修改的 ZIP members 原樣
複製，來源不會被覆寫。

### 文件安全邊界與非目標

- 單檔最多 64 MiB、4096 members、單 member 32 MiB、總展開 192 MiB、單 XML
  16 MiB；異常壓縮比、重複 member、路徑穿越、加密 member、DTD/entity 會拒絕。
- Office package 不解壓到工作目錄、不執行 macro 或內嵌物件。
- PDF 讀取有 20 秒 timeout；加密 PDF 拒絕。
- 不支援舊版 `.doc/.xls/.ppt`、OCR、PDF 修改、macro、追蹤修訂、comments、圖表
  語意編輯或像 Office 一樣的 pixel-perfect rendering。
- DOCX/PPTX 跨 styled runs 的取代會盡量沿用既有 runs，但複雜格式只保證
  best-effort；重要輸出仍應用 Office/LibreOffice 打開檢查。

## MCP connectors 與動態工具探索

第一階段只支援使用者在專案設定中明確宣告的本機 MCP `stdio` server。
`qwen_mcp_enabled` 預設為 `false`；遠端 Streamable HTTP/SSE、OAuth、resources、
prompts、server sampling/elicitation 與 experimental tasks 尚未實作。

### 設定範例

編輯 `.ai-shared/config.json`：

```json
{
  "qwen_mcp_enabled": true,
  "qwen_mcp_discovery_timeout": 10,
  "qwen_mcp_servers": {
    "github": {
      "enabled": true,
      "command": ["/absolute/path/to/github-mcp-server", "stdio"],
      "cwd": ".",
      "env": {
        "GITHUB_TOKEN": "${GITHUB_TOKEN}"
      },
      "tools": ["get_issue", "list_pull_requests"],
      "approval": "first-use",
      "timeout": 30,
      "result_chars": 20000
    }
  }
}
```

規則：

1. `command` 必須是固定 argv array，不經 shell；模型不能新增或改寫它。
2. server id 只能含英數、`_`、`-`，長度 1–32。
3. `tools` 是必要的 per-server 原始工具名稱 allowlist。`["*"]` 代表使用者明確
   授權所有已發現工具，不是預設行為。
4. child 只繼承一小組啟動必需環境（如 `PATH`、`HOME`、locale、CA 路徑），
   其他自訂／敏感值必須列在 `env`。值完全等於 `${NAME}` 時從 ccb 的環境讀取，
   可避免把 token 寫進 config；未設定會 fail closed。活動紀錄不輸出 env 值。
5. `approval` 預設 `first-use`：每回合第一次呼叫每個工具前，TUI/Web 顯示
   server、原始名稱、功能與有界參數並等待同意。`never` 只應用於完全信任且
   願意預先授權的 server；無互動 ask channel 時，其他設定會拒絕呼叫。
6. MCP 需要 `workspace-write` 或 `full-access`，因為啟動外部行程不是唯讀操作。

### 執行流程

```text
讀取固定設定
  → initialize / protocol negotiation
  → notifications/initialized
  → 有界 tools/list pagination
  → schema/name/size 驗證
  → per-server allowlist
  → mcp__<server>__<tool> namespace
  → 依本回合意圖挑選 schema
  → 首次確認
  → lazy execution session + tools/call
  → 有界文字/JSON result
  → 回合結束清理 process group
```

頂層非 string/boolean 參數在給 Qwen 的 schema 中會改成 JSON string，呼叫前再
依原始 schema 轉回 integer/number/object/array 並驗證 required、enum、object
properties 與常見長度／數值限制。執行時會重新列出工具；若 schema 在 discovery
後改變，本回合 fail closed，下一回合重新探索。

文字與 `structuredContent` 會在進入 Qwen context 前截斷。image/audio/base64 或
binary resource 只留下類型摘要，不把 raw payload 塞進模型。`isError: true` 會成為
失敗的 tool result，讓 agent 可修正參數；timeout、`/stop` 或 protocol error 會關閉
ccb 自己建立的 MCP process group。

### 重要信任邊界

- MCP server 是使用者選擇執行的外部程式，ccb 尚未用 OS sandbox 限制它。它可能
  讀寫電腦或自行連網；`qwen_allow_network=false` 只約束 `run_bash`，無法攔截
  connector process 自己的網路。
- MCP `annotations` 不作為授權證據。即使 server 自稱 read-only，仍依 allowlist
  與首次確認處理。
- 探索到 schema 不等於可執行：工具還必須同時存在於 per-server allowlist、當回合
  動態選擇與 `ToolContext.allowed_tools`。
- MCP session 與 approval 只活在當回合，不寫進 checkpoint，也不跨 ccb 重啟恢復。
