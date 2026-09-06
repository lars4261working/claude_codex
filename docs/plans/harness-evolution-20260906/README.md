# ccb Harness 演進計畫

狀態：研究與規劃完成，可供後續實作審閱；本批只提交文件，未實作新功能、未啟用新設定。
日期：2026-09-06。ccb 基準：36871664388b3f57bbbe067ef42a4cbf0ddbed23。
參考：deepseek-harness d347e703908d0406b7a7ef80e3a0e594d86b2215（2026-09-04）。

## 建議決策

保留 Python 標準庫核心、Claude/Codex 原生 session 交接、既有 MLX 與圖片整合。逐步抽出共用工作與工具介面，將 OS sandbox 與模型能力表接到真正執行入口，所有進步都以同一組效果驗證比較。沒有採用 Cordis／TypeScript 全面重寫，也沒有推論哪個模型較強。

本輪交付五份 OpenSpec change；其 tasks 都是尚未執行的實作工作。OpenSpec 的 artifact done 只代表規格檔齊備，不表示功能完成。後續 Skills／LSP 的範圍與啟動條件在本文件，另開 change 實作。
五案共有 35 項需求、100 個驗收 scenario、130 個未勾選的實作 task；每案都有 proposal、design、specs、tasks。五案均通過 openspec validate --strict，文件內部連結與任務／scenario 結構亦已檢查。

## 閱讀順序

1. [研究與來源](research.md)：目前實作、對方實作、差異、相依與未驗證項。
2. [版本與回退](rollback.md)：已保留的基準、還原證據、程式／資料的不同回退邊界。
3. [驗收矩陣](validation.md)：固定情境、資料格式、硬性 gate 及性能比較方法。
4. [基準機器紀錄](baseline.json)：測試數、平台、檔案 SHA-256 與備份位置。

## 五個獨立 change

| 代號／建議順序 | OpenSpec | 交付範圍 | 開工依賴 |
|---|---|---|---|
| E／第一步 | [extend-harness-entrypoint-evaluation](../../../openspec/changes/extend-harness-entrypoint-evaluation/proposal.md) | 真正入口、外部效果 oracle、run manifest；先能跑舊 ccb | 已保存的基準 |
| J／第二步 | [add-unified-job-runtime](../../../openspec/changes/add-unified-job-runtime/proposal.md) | Job、process supervisor、圖片／shell／tests／worker／MCP adapter、統一 UI | E 的 scripted 入口 fixtures |
| T／第三步 | [add-tool-lifecycle-registry](../../../openspec/changes/add-tool-lifecycle-registry/proposal.md) | registry snapshot、受信任掛點、不可繞過的權限、工具模組抽離 | J 的 cancellation/CleanupReport |
| S／第四步 | [add-qwen-shell-os-sandbox](../../../openspec/changes/add-qwen-shell-os-sandbox/proposal.md) | Mac Seatbelt；Linux bwrap 原生 gate；分軸 enforcement | J supervisor、T 固定 policy gate |
| M／第五步 | [add-model-capability-profiles](../../../openspec/changes/add-model-capability-profiles/proposal.md) | 模型能力、effort wire mapping、完整預算解析、UI／backend 一致 | E；建議與其他共用檔修改串行 |

M 的資料模型研究可獨立進行；實作時 engine/config/backends/loop 等共用檔仍串行合併。E 先交付只測舊 ccb 的 runner，各後續 change 自帶新 fixture，避免「評測等功能、功能等評測」的循環。外部 dsh live adapter 是 E 的最後一段，不阻擋 E 的本機 scripted 基線交付。

開關不是自由組合：T 的 enforce 需要該 producer 已接 J enforce；S required 需要對應 J/T enforce 都成立。依賴缺失在啟動／回合或 call admission 前明確拒絕，不能替使用者開更大權限或降成 legacy。Observe 只比對資料，不因尚未啟用新 authority 就額外執行 handler。M 的模式可獨立選擇，但仍保留每回合 snapshot。

    現有基準 → E 基礎入口 → J 工作與清理 → T 工具管線 → S OS sandbox
                       └→ M 模型能力 ────────────────────┐
                              E 的共同指標／效果 gate ←──┘
                         T + S → Qwen Skills → Workspace LSP

## 交付切片與驗收時機

| 切片 | 內容 | 完成才能前進的條件 |
|---|---|---|
| J1 | 型別、observer、process supervisor | 新舊結果一致；停止 ACK 與 cleanup 分開；不雙跑 |
| J2 | parent shell/tests + image 相容 adapter | 孫程序／pipe／排隊取消測試；圖片 FIFO／preview 不退化 |
| J3 | Qwen/explore/worker + MCP session/call | 單次停止只影響該 owner；共享服務租約與回合完成正確 |
| J4 | 工作中心、事件重連、重啟診斷 | UI 重放冪等；unknown/interrupted 不自動重播 |
| T1 | registry 與 facade；無行為變化的搬移 | schema digest、工具順序、parser 全部相容 |
| T2 | 掛點與來源撤銷 | 擴權／偽造成功／重入被拒；清理不遺失 |
| S1 | Mac provider 的原生研究 gate | 確認實際檔案／網路邊界，保留未支援 axes |
| S2 | required 模式 + Linux lane | 不靜默 fallback；各平台只按實測證據宣稱 |
| M1/M2 | profile observer → 實際派送與 UI | request/tokenizer/模型 identity 一致，版本預算完整重設 |
| E 結案 | 持續套用固定 fixtures、可選兩套框架 live 比較 | 程式實測與真模型實驗分清楚；無資料的格子保持未執行 |

每個切片獨立 commit；切片回歸後才建立階段 checkpoint tag。這些階段 tag 尚未建立，不預先把未驗收程式標成 stable。

## 與既有 OpenSpec 的關係

- harden-qwen-agent-control-plane 57/58：trajectory、status、evidence、checkpoint、conflict 機制已有；真模型 2×2 gate 未完成。本計畫沿用，不重新宣稱已跑。
- improve-context-budget-fidelity 0/17：擁有 token 單位統一、oversized output spill 與 task-aware compaction。J 只做傳輸擷取有界化；M 只提供能力與 cap，沒有代它改 token 演算法。
- bound-qwen-vision-cost 1/23：擁有縮圖、vision digest 與圖片歷史計數。本計畫不變更圖片內容或縮圖策略。
- add-flash-next-variant 49/50：未完成的是其他轉換版本實測；不要求重新下載大型模型。現有 variant 預算與 REAP 安全上限是 M 的硬性相容 gate。
- add-backend-effort-control、fix-stale-variant-budgets、add-artifact-import 等已完成 change 保持原狀，本輪不代為 archive。
- 現有 [平台待辦](../../QWEN_AGENT_PLATFORM_TODO.md) 的 M1 對應 J；M2 的 registry 部分對應 T；M4 留給 LSP；M5 只吸收受信任內部 lifecycle 介面，外部 shell hooks／marketplace 仍未開放。

舊 openspec/project.md 的 Non-goals 仍寫「不做多代理／不讓 Qwen 生圖／不做 OS sandbox」，與目前 worker／生圖程式和較新的架構文件不一致。實作前須有單獨的文件校正 task；本計畫以具體原始碼和新規格為準，沒有將這些舊句子當作現況或授權障礙。

## 第二階段：Qwen Skills 與 LSP

這兩項已納入路線，但尚未建立 apply-ready change，避免第一階段介面未穩就寫死其實作。

### Qwen-native Skills

- 依賴 T 的 scoped registry、工具來源撤銷與 metadata catalogue；沿用目前靜態工具包作基線。
- 只先提供 .qwen/skills 與使用者明確設定的 roots；名稱／來源／frontmatter／symlink／大小可驗證。
- 初始上下文只放有界索引，選中後完整讀取指令，再按引用讀附件；不能把讀過一頁誤稱讀完全部。
- Skill 是指令資料，不是授權；不自動跑 Python 或擴張 shell／MCP／網路權限。
- 驗收：名稱碰撞、來源撤銷、root 變更、無法讀完整內容、固定題目 schema token 與任務完成率比較。
- 建議下一份 change：add-qwen-native-skills。沒有正向效果的 ToolSearch 不能取代現有預設。

### Workspace LSP

- 依賴 J 的長生命 session/短生命 query jobs、T 的 tool registry、S 的外部程序能力報告。
- 第一版只讀 diagnostics、definition、references、hover；固定 server argv，按 workspace/session 擁有。
- 不提供任意 executeCommand／自動安裝 language server／未審查的編輯操作。
- UTF-16 座標、檔案版本、timeout／cancel、無 server、惡意回傳 URI 必須進入契約。
- 驗收：真實小型 Python/TypeScript fixture、重新讀檔確認版本、取消後 server/query ownership 正確、query 結束不誤殺共用 server。
- 建議下一份 change：add-workspace-lsp；效能與正確性通過後才考慮寫入能力。

## 本輪完成的研究驗證

- 已在隔離 worktree 執行原始碼基線：1174 tests，1170 passed，4 skipped，151.700 秒。
- 四個 skip 是 image_root 的 Pillow／Qwen-mflux 外部環境缺席；沒有宣稱真生圖／真模型已驗證。
- baseline annotated tag、完整 history bundle 已建立並驗證；從 bundle 實際 clone 得到同一 commit 與 tree。
- 沒有執行深度學習模型、付費 API、Linux/Windows 原生 sandbox 或新版功能。
