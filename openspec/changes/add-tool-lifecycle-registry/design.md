## Context

依據 [研究 R2](../../../docs/plans/harness-evolution-20260906/research.md)。tools.py 約 2649 行，但已經有 ToolSpec、ToolContext、hard allowlist、可選 MCP specs 和 capability broker。此案擴充其介面，不重建所有工具或把型別更嚴誤當成協定更正確。

## Goals / Non-Goals

**Goals:** 來源／版本可追溯、可撤銷、可測試的 registry；穩定的權限與生命週期掛點。
**Non-Goals:** 任意 Python plugin loader、npm marketplace、外部 shell hooks、自動啟用 Skill、模型可改寫 policy、每工具改造整個 loop。

## Decisions

### T1：相容 facade 和 immutable view

新增 ToolRegistry、ToolRegistration、ToolSnapshot、ToolLifecycle。舊 tools.py 保留公開 TOOLS/TOOL_SPECS/available_tools/openai_schema/execute facade，逐工具家族搬至 tool_handlers。
Registration 包含 name、source_id、source_version、schema_digest、scope、ToolSpec 與 disposal token；同 scope 同名直接拒絕，不靜默覆蓋。
Snapshot 按穩定次序輸出 schema。來源新增只有在下一個 safe point 生效；來源撤銷立即阻止新 execution，執行中的 call 保留已取得的 immutable definition 並按 policy 取消／清理。

不對真正的 native registry 做變更的 observer，不得改 default schema bytes、參數型別、工具排序或短摘要。Qwen parser 的 string 參數和 arguments JSON-string 保持。

### T2：discovered、shown、executable 是三份集合

discovered 是 metadata 可見，shown 是本次 request 已注入 schemas，executable 是經 host 權限、runtime capability、source generation、per-turn allowlist 的交集。一般 native／MCP call 必須在此 request 的 executable snapshot；capability broker 批准的新增項仍等 safe point 才注入。
不能因為來源可發現就准許猜名執行，也不能只刪 schema 卻讓 execute 從全域找到 handler。worker 在這層依舊拿縮小過的硬 allowlist，不繼承 parent 的 callbacks 或 MCP。

### T3：固定 policy 邊界，hook 只能限制

順序：
    frozen call + snapshot
      → 原始 args shape／身份驗證
      → hard allowlist／workspace/web/runtime/source gate
      → pre hooks（deny/abstain）
      → 發送前再次檢查 stop、revocation、authority
      → registered handler（內部保留 full-access/MCP approval）
      → canonical result + 既有 structured event details
      → bounded post diagnostics
      → per-call resource cleanup／job receipt
      → existing tool/result settlement

pre hooks 得到 read-only view，不能替換 name、arguments、workspace、allowed_tools、network 或 approval。核心 denial 永遠不能被 later allow 取消。hook 自己拋錯則 deny 該次 dispatch 並留下原因；不存在「錯誤時允許」的 policy hook。
hook 不直接擁有 evidence issuer；post diagnostics 不改 execution result，不以回覆字串判斷測試通過。

### T4：精確保留既有 failure semantics

分開 canonical ToolError、process exit/timed_out、task completion 與 display diagnostic。現在 execute 的 tuple bool 表達 handler error，run_tests 的非零 exit 是 evidence failure；facade 維持原有 bool 行為，由新 receipt 提供明確欄位，不能讓重構引入無限 retry 或錯誤 complete。
Result observer 得到 immutable copy。針對 new registry 的 errors 維持 bounded；內部真正錯誤不被 hook overwrite 或吞掉。

### T5：生命週期採 J 的資源 scope

on_cancel 必須冪等；dispose 只處理自己註冊的 per-call/registration 資源，不關閉其他 owner 的 service。清理先 descendant jobs，再 LIFO resources；一次失敗不跳過其他清理，失敗進 CleanupReport，只有 confirmed released 才完成 call job。
同一 source unload 撤銷所有新 calls，等既有 calls 退出後才清理 registry resources。

第一版 hooks 是出貨程式碼內的受信任、同步、不可阻塞 callback。時間以 monotonic 觀測且測試設 budget；不能宣稱 timeout 能安全強殺同 process Python callback。若 callback 卡住，control thread 仍回覆停止已接受，job 呈 cleanup_failed/待清理；外部可阻塞 plugin 日後需獨立 process 才開放。

### T6：設定與 tool family 搬移

qwen_tool_registry_mode=legacy/observe/enforce，每 turn 凍結；observe 比較 snapshot/policy 決策而不呼叫第二次 handler。
enforce 需要對應 producer 的 J owner/cleanup adapter 已驗收並使用 enforce authority；依賴缺失時在 activation/admission 前回報設定錯誤，不自動切 J 模式或跳過 cleanup。Observe 仍可對 legacy 定義做無副作用比較。
先搬 shell/tests（接 J supervisor）、image facade、document/web adapter，再考慮 filesystem/git；capability broker、MCP coercion、ToolContext record_event 的 issuer 留單一來源。搬移批次沿用受影響的測試，新增的是 hook/revocation 行為測試，不測「檔案有沒有被搬走」。
在 source-control 初期也用同一份 registry export 生成人可讀 catalog，避免第三份工具清單。

## Risks / Trade-offs

- [不受信任 callback 可跳過 Python 介面直接 import os] → 第一版不載入此類 plugin；明確寫成 trusted-code seam。
- [執行前 hook 增加 latency] → synchronous 小工作；記 duration 和 budget 回歸，外部慢 hook 延後。
- [source revoke 與 dispatch 競態] → generation token + 最後一次 atomic admission check。
- [schema 變化影響本機 parser/KV prefix] → exact schema snapshot、一次搬一族、fixture 驗最終 request。
- [舊測試 monkeypatch 私有 helper] → 較窄 facade 載入路徑相容；必要更新測試以真行為為目標。

## Migration Plan

T1 facade+observer parity → T2 hooks/source lifecycle → 逐 producer enforce。停用掛點不等於停止已執行副作用；切模式只影響下一 turn，既有 calls 完成 cleanup。回退 T 前先移除依賴新 registry 的 S/後續 Skill/LSP consumers；舊工具及 schema 必須仍可使用。詳見共用 rollback.md。

## Open Questions

觀測到的 hooks 最大同步耗時需由 fixture 建 baseline，不能用紙上 deadline 冒充強制隔離。
後續 Skills roots 的 precedence、LSP server 生命週期保留到其獨立 proposal，不在此案開啟任意外掛載入。
