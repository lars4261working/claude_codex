## Why

ToolSpec、per-turn allowlist 與 capability broker 已提供工具描述和授權基礎，但工具實作、分派與相關政策集中在 tools.py，缺乏一致的註冊／撤銷與生命週期掛點。後續 Skills、LSP 或工具模組若繼續直接修改 loop，會增加上下文、權限與取消邏輯的耦合。

## What Changes

- 在現有 ToolSpec 上增加具來源／版本的 scoped registry 和 immutable per-turn snapshot；明確區分發現、送給模型及允許執行的集合。
- 提供受信任內建 Python 模組的 pre-execute、post-execute、cancel、dispose 介面；第一版不自動載入工作區任意 Python 外掛。
- 核心權限與 policy 檢查保持不可繞過；pre hook 只能不反對或拒絕，不能擴權或替換工具身分／參數。
- post hook 只能回傳有界診斷，不能把失敗改成成功、製造 evidence 或代替 handler 產生副作用。
- 先抽出 shell/test 與 image adapter，再抽其他工具；保留 TOOLS、TOOL_SPECS、openai_schema、execute 的相容 facade。
- registry 以 legacy/observe/enforce 對照上線，工具順序、schema、名稱與 parser 相容性都有明確 gate。

## Capabilities

### New Capabilities

- tool-lifecycle-registry: scoped 工具註冊、快照、不可擴權的掛點、取消與清理契約。

### Modified Capabilities

無；qwen-agent-tools、qwen-tool-selection 與 MCP 的既有執行權限要求保持成立。

## Impact

- 新增 ccb/agent/tool_registry.py、tool_lifecycle.py 與 tool_handlers/；tools.py 留 facade；loop 只換窄介面。
- 依賴 add-unified-job-runtime 的取消 token、CleanupReport 與工作引用，不另建排程器。
- 工具來源撤銷即刻阻擋新呼叫；新增工具只在安全邊界進入下次 schema，不因熱更新改變已開始的呼叫。
- 本機 Skills 與 LSP 是之後的獨立 change；此案先提供其可用的擴充面。
- 研究、相依項及回退順序見 ../../../docs/plans/harness-evolution-20260906/README.md。
