"""ccb — Claude-Codex Bridge

讓 Claude Code 與 Codex CLI 在同一個專案裡共享對話上下文，
切換工具時不需要手動複製貼上任何內容。

模組總覽（每個模組只做一件事）：
    config.py        路徑與設定（全域預設 + 專案 .ai-shared/config.json 覆寫）
    util.py          終端機輸出小工具（顏色、訊息層級）
    context.py       共享交接檔 HANDOFF.md 的讀寫 / 輪替 / 歸檔
    claude_source.py 從 ~/.claude/projects/ 擷取 Claude Code 對話
    codex_source.py  從 ~/.codex/sessions/ 擷取 Codex 對話
    sync.py          增量同步：新訊息 → HANDOFF.md（水位線記在 state.json）
    launcher.py      啟動 claude / codex CLI（前後各同步一次）
    initproj.py      初始化專案（建 .ai-shared/、注入 CLAUDE.md / AGENTS.md）
    hooks.py         安裝 Claude Code Stop hook 做自動同步
    cli.py           指令入口（argparse 分派）
"""

__version__ = "1.0.0"
