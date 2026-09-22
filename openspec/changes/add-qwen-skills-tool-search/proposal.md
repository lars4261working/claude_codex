## Why

Qwen 是這個專案唯一一個 harness 在 ccb 自己裡的後端，但它是三個後端裡**唯一不會用
Skill 的**。TUI 的 `Ctrl+K` 列得出 Claude 與 Codex 的 skill，切到 `/qwen` 那份選單就
是空的——使用者看到的是「這個功能對本機模型沒有」，而不是「還沒做」。

工具那邊則是另一個問題。`select_tools_for_task()` 用正規表示式判斷意圖，挑一個靜態
工具包；意圖不明時保守地把**全部**獲准工具的 schema 都送出去。這個取向是對的（猜錯
比多送貴），但代價隨工具數線性成長：目前 20 個一般工具加 2 個 worker 工具，再加上
MCP discovery 進來的，光 schema 就是一筆固定開銷，而 27B 模型的 context 是實打實的
延遲。

registry 的地基已經有了。`add-tool-lifecycle-registry` 立了 typed `ToolDefinition`、
來源追蹤、immutable request snapshot 與 source revocation，spec 的 T2 也已經把
「discovery 不等於執行授權」寫成可驗收條款。缺的是**建在上面的兩件事**：讓 Skill 成為
一種能力來源，以及讓模型能按需取得 schema 而不是一次全收。

## What Changes

- 從使用者與專案的 Skill root（`~/.qwen/skills`、`<專案>/.qwen/skills`）發現 `SKILL.md`，
  驗證路徑、symlink、大小與 frontmatter 之後，把它登記成 registry 裡一種**有來源**的能力。
- Skill 被選中時完整讀入指令；reference 檔案只在指令**顯式引用**時才按需讀入。
- 新增 `tool_search` meta-tool：回傳有界的名稱、描述、來源與 schema 摘要，完整 schema
  只在選中後才注入。
- registry 補上 deterministic collision policy 與 unavailable reason，同名工具不得靜默覆蓋。
- TUI／Web 列出 Qwen **自己**能用的 Skill 與來源，不把 Claude／Codex 的選單誤標成 Qwen 能執行。

## Capabilities

### New Capabilities

- `qwen-skills`：本機 Qwen 的 Skill 發現、驗證、載入與遵循。Skill 是**指令文字**，
  它能改變模型讀到什麼，但不能改變它獲准執行什麼。
- `agent-tool-search`：按需取得工具 schema 的 meta-tool，讓「可被發現」與
  「這一輪被注入」分開，而不放寬「獲准執行」。

### Modified Capabilities

- `qwen-tool-selection`：既有的 regex 工具包維持預設；ToolSearch 是 opt-in 的替代路徑，
  在有 benchmark 證明它更好之前不取代預設。

## Impact

- 程式：新增 `ccb/agent/skills.py`（發現與驗證）、`ccb/agent/tool_search.py`（meta-tool）；
  `ccb/agent/tool_registry.py`（collision policy、unavailable reason）、
  `ccb/agent/prompt.py`（Skill 指令注入）、`ccb/agent/tools.py`（meta-tool 註冊）、
  `ccb/chat/backends.py`（每回合的 Skill 快照）、TUI／Web 的 Skill 列表。
- 設定：`qwen_skills`（預設關閉）、`qwen_skill_roots`、`qwen_tool_search`（預設關閉）。
  兩個都預設關閉的理由見 design：沒有 benchmark 之前不換掉現有預設。
- 安全邊界：不變。Skill 與 ToolSearch 都**只能在已經 permission-filtered 的集合裡**
  操作；`execute()` 仍然只接受本回合的 `allowed_to_execute`。
- 相依：零新增。SKILL.md 的 frontmatter 用標準函式庫剖析，不引入 YAML 套件。
