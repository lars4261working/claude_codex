## ADDED Requirements

### Requirement: Worker patches exclude agent control paths

worker 的受保護路徑 SHALL 由與主代理相同的受保護控制路徑定義產生，涵蓋 A 級與 B 級全部項目，並保留既有對 `.gitattributes`、`.gitignore` 的拒絕。由於 worker 沒有詢問通道，任何 scope、patch 目標或 changed path 命中 A 級或 B 級時，系統 MUST 拒絕委派或發布，並指示 parent 以序列方式在可詢問的介面處理。

#### Scenario: Worker scope targets an instruction file

- **WHEN** parent 提交的 worker scope 是 `CLAUDE.md`、`.claude/`、`.vscode/` 或 `.mcp.json`
- **THEN** 系統在建立 worker 前拒絕委派，並說明需由 parent 在可確認的介面處理

#### Scenario: Worker patch touches a protected path outside its declared scope

- **WHEN** worker 回傳的 canonical patch 含有 `.ai-shared/` 或 `AGENTS.md` 的變更
- **THEN** parent 驗證拒絕整份 patch 的發布，工作區不變

#### Scenario: User adds an extra protected glob

- **WHEN** 使用者設定 `qwen_protected_paths_extra` 新增一個 glob
- **THEN** worker 的受保護清單同步包含該 glob，與主代理一致
