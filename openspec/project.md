# 專案：ccb — Claude-Codex Bridge（含本機 Qwen 代理層）

## 這個專案在做什麼

讓 **Claude Code**、**Codex** 與本機 **Qwen3.8-27B（MLX）** 在同一個專案裡共享對話上下文。
兩種用法：統一對話介面（`ccb chat` 網頁 / `ccb tui` 終端），與原生 TUI 切換流
（`ccb claude` / `ccb codex`）。零第三方相依，只用 Python 標準函式庫。

## 三個後端的根本差異（最重要的一句話）

| 後端 | harness 在哪 | ccb 的角色 |
|---|---|---|
| Claude Code | 在 `claude` CLI 裡 | 只負責把它沒看過的上下文補給它 |
| Codex | 在 `codex` CLI 裡 | 同上 |
| **Qwen（本機）** | **在 ccb 自己裡（`ccb/agent/`）** | **工具、權限、截斷、收斂全部自己做** |

Claude/Codex 拿到的是**一個字串**（交接前言 + 新訊息），由 `conversation.build_prompt()` 組。
Qwen 拿到的是**真正的 role 訊息陣列**，由 `conversation.build_messages()` 組，因為工具結果
必須是 `role="tool"`。這兩條路不能互換，理由見 `specs/qwen-agent-context.md` R-C2。

## 交付物

- 程式：`ccb/`（橋接核心）＋ `ccb/chat/`（統一對話）＋ `ccb/agent/`（本機 Qwen 代理層）
  ＋ `ccb/imagegen.py`（本機生圖）
- 規格：`openspec/specs/qwen-agent-tools.md`（工具層）、`qwen-agent-harness.md`（迴圈與收斂）、
  `qwen-agent-context.md`（上下文與提示詞）、`local-imagegen.md`（本機生圖）、
  `qwen-vision.md`（讓本機 Qwen 看得了圖）
- 文件：`README.md`、`docs/ARCHITECTURE.md`、`docs/USAGE.md`
- 測試：`tests/`（unittest，零模型呼叫、零真實資料）

## 實測依據（勿在未複核前推翻）

以下都是在這台機器上實測出來的，不是推論：

1. **mlx_lm 0.31.3 對 Qwen3.8-27B 原生支援 tool calling。**
   `tokenizer_utils._infer_tool_parser()` 讀到 chat template 裡的
   `<tool_call>\n<function=` 就會選用 `mlx_lm/tool_parsers/qwen3_coder.py`；
   `has_tool_calling=True`、`tool_call_start="<tool_call>"`。
   驗證方式（不必載入 52 GB 權重）：
   ```
   ~/Desktop/LLM類/mlx-lm/bin/python -c "
   from mlx_lm.tokenizer_utils import load; from pathlib import Path
   t = load(Path.home()/'Desktop/LLM類/LLM/Qwen3.8-27B')
   print(t.has_tool_calling, t.tool_call_start, t.tool_parser.__module__)"
   ```

2. **Qwen3.8 的工具呼叫格式是 XML 不是 JSON。**
   ```
   <tool_call>
   <function=read_file>
   <parameter=path>
   ccb/cli.py
   </parameter>
   </function>
   </tool_call>
   ```

3. **`qwen3_coder` parser 會依 schema 型別轉型，轉型失敗會讓整個 tool call 被靜默丟棄。**
   `_convert_param_value()` 對 `type: "integer"` 呼叫 `int(值)`，模型回 `"50 行"` 就 ValueError；
   `ToolCallFormatter.__call__()` 只 log warning 然後 `continue`，我們在 SSE 上看到的是
   「`finish_reason=tool_calls` 但 `tool_calls` 是空的」。這是 R-T3 的唯一理由。

4. **role="tool" 會被模板渲染成 `<|im_start|>user` + `<tool_response>` 包裹。**
   模板的 `ns.multi_step_tool` 正是用「內容有沒有以 `<tool_response>` 開頭」來判斷這不是真的
   使用者輪次；若把工具結果標成 `role="user"`，Qwen3 會清掉先前的思考內容，多步推理斷掉。
   這是 R-C2 與 R-H5 的唯一理由。

5. **送進去的 `tool_calls.arguments` 要是 JSON 字串，收回來的也是。**
   `server.py` 的 `process_message_content()`（146-150 行）對每個進來的 tool_call 做
   `func["arguments"] = json.loads(args)`——所以 HTTP body 必須放字串，dict 會讓它
   拋 TypeError 並回 404。**注意這跟 chat template 需要 dict 並不衝突：轉換是 mlx_lm 做的。**
   踩過一次：先前用 `apply_chat_template()` 驗協定，驗的是轉換之後那一層，
   所以驗過了還是炸。驗協定要驗進入點。

6. **mlx_lm 串流時 `tool_calls` 是完整物件、不是分片。**
   `server.py` 的 `generate_response()` 把 `tool_formatter(tool_calls)` 整包放進
   `choices[0].delta.tool_calls`，`arguments` 已經是 JSON 字串。不需要像 OpenAI 那樣做
   增量拼接（但 `client.py` 仍然容忍分片，換後端時不會壞）。

## 已知問題

- ~~**git 倉庫損毀**~~ **已解決**（2026-08-30 複核）：`git status` / `git log` 都正常，
  HEAD 是 `825c1b5`，remote `origin` 指向 `git@github.com:lars4261working/claude_codex.git`，
  分支 `main` 與上游一致。倉庫已重建，這條不再是限制。

## 能力邊界與非目標

目前已有受控 Qwen worker（worker request 上限二，未驗證的外部服務上限一）、
固定 argv 與 allowlist 的 MCP discovery，以及共用圖片 FIFO 的 Qwen 生圖／改圖。
Worker 測試使用嚴格 Seatbelt；一般 shell 的 OS 隔離由獨立 OpenSpec 漸進加入。

- 不提供無上限模型／worker 平行執行，不因模型理論 context 放寬本機記憶體界線。
- 不自動載入任意工作區 Python plugin 或安裝外部工具；工具可被發現不等於獲准執行。
- 不把檔案限制或指令黑名單當成完整網路／程序樹隔離；能力須按平台原生驗證。
- 不取代 Claude/Codex 原生 session 與登入機制，不全面重寫為另一個 harness。
