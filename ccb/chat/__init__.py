"""ccb chat — 統一對話介面。

一個本機網頁介面（127.0.0.1），使用者只跟「一個對話」互動，
每則訊息可以自由選擇由 Claude 或 Codex（含模型）回答。

免複製貼上的原理（與 TUI 切換流不同，這裡是「訊息級」的無縫切換）：

    統一對話（唯一事實來源）
        ├─ Claude 的原生 session（claude -p --resume）
        └─ Codex 的原生 session（codex exec resume）

    每個後端記著自己「看過對話的前幾則」（seen 水位線）。
    送訊息給後端 B 時，把 B 沒看過的部分組成交接前言、連同新訊息
    一起送進 B 的原生 session —— 所以隨時切換，脈絡都不斷。

模組：
    conversation.py  統一對話狀態、seen 水位線、交接前言組裝、持久化
    backends.py      驅動 claude -p / codex exec 的 adapter（JSONL 串流解析）
    server.py        HTTP + SSE 伺服器（僅標準函式庫）
    static/index.html 前端單檔
"""
