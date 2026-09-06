# 版本保留與回退手冊

日期：2026-09-06。下述退出開關已實作，全部預設 legacy。S required 目前會拒絕未通過原生 gate 的隔離策略。原始基準紀錄保持不變；最新交付及 checkpoint 見[實作紀錄](implementation.md)。

## 已完成的保留

| 項目 | 已保存值 |
|---|---|
| 程式基準 commit | 36871664388b3f57bbbe067ef42a4cbf0ddbed23 |
| 基準 tree | 6d6c964e426b903b82e4f99c1fb43119402280dc |
| annotated tag | baseline/pre-harness-evolution-20260906 |
| tag object | caef6fd48ca2de3191d3877c229aa898beb6a805 |
| 完整歷史 bundle | /Users/lars/Desktop/LLM類/claude_codex-backups/ccb-pre-harness-evolution-20260906.bundle |
| bundle SHA-256 | cc851ee345521c1f694629e87d278269aa1ef1cf254c50a67d055fa3dddc55ed |
| 規劃分支 | plan/harness-evolution-20260906 |
| 規劃 worktree | /Users/lars/Desktop/LLM類/claude_codex-worktrees/harness-evolution-plan-20260906 |
| 原工作目錄 | /Users/lars/Desktop/LLM類/claude_codex；規劃時 main 為基準，後續整合見實作紀錄 |
| 已還原驗證的 clone | /private/tmp/ccb-baseline-restore-20260906 |

已執行 git bundle verify 並確認可獨立取得完整 history。另從 bundle 實際 clone，確認 HEAD 與 tree 都等於上表；annotated tag 的物件與其指向 commit 是不同值，不能把 tag object 當成 tree。

基準測試在隔離 worktree、功能修改前執行：1174 tests、1170 passed、4 skipped、0 failed；151.700 秒。三個 skip 需要 Pillow 環境，一個需要 Qwen/mflux。完整 [機器紀錄](baseline.json) 保存 log 路徑與 hash。還原 clone 做了 commit/tree 核對，沒有在 clone 再重複跑一次全套測試。

## 備份的範圍

Git tag/bundle 保留已追蹤程式與文件歷史；它不是整台 Mac、Python 套件或 runtime 資料的映像。未追蹤／ignored 的對話、圖片、.ai-shared、自訂本機配置、憑證、模型權重和外部 CLI sessions 不包含在 bundle。

本輪沒有修改、搬移或複製 .ai-shared 的內容，也沒有轉換 production conversation。未來資料變更應由專屬 change 提供 migration 和備份策略；不能因程式可回退便推定工作產生的檔案或外部效果都能撤銷。

## 從現有 repo 開另一份基準程式

以下是需要回退時的操作範例，目的目錄須尚未存在；不覆寫目前工作目錄、不丟棄未提交修改：

    git -C '/Users/lars/Desktop/LLM類/claude_codex' worktree add --detach '/Users/lars/Desktop/LLM類/claude_codex-worktrees/harness-baseline-recovery' 'baseline/pre-harness-evolution-20260906'
    git -C '/Users/lars/Desktop/LLM類/claude_codex-worktrees/harness-baseline-recovery' rev-parse HEAD
    git -C '/Users/lars/Desktop/LLM類/claude_codex-worktrees/harness-baseline-recovery' rev-parse 'HEAD^{tree}'

核對輸出等於上表，再以此目錄的 bin/ccb 執行隔離測試。真正切換常駐服務前，先完成下方 drain；不能只在另一個 terminal 啟動舊 daemon 就當成切換完成。還原程式本身不會搬動原專案資料。

## 原 repo 不可用時從 bundle 還原

先核對 bundle SHA-256，再在另一個新目錄 clone：

    shasum -a 256 '/Users/lars/Desktop/LLM類/claude_codex-backups/ccb-pre-harness-evolution-20260906.bundle'
    git bundle verify '/Users/lars/Desktop/LLM類/claude_codex-backups/ccb-pre-harness-evolution-20260906.bundle'
    git clone --branch 'baseline/pre-harness-evolution-20260906' '/Users/lars/Desktop/LLM類/claude_codex-backups/ccb-pre-harness-evolution-20260906.bundle' '/Users/lars/Desktop/LLM類/ccb-recovered-20260906'
    git -C '/Users/lars/Desktop/LLM類/ccb-recovered-20260906' rev-parse HEAD
    git -C '/Users/lars/Desktop/LLM類/ccb-recovered-20260906' rev-parse 'HEAD^{tree}'

git bundle verify 需要在任一有效 Git repository 執行；若原 repo 已不存在，可先 clone，再在新 clone 內 verify。成功 clone 後以 commit/tree 為還原判據；不要使用 git reset --hard 或清理現有 worktree 來「恢復」。

實際演練使用上述同一 bundle 與 tag，目標為 /private/tmp/ccb-baseline-restore-20260906，結果已核對。/private/tmp 的演練副本可被系統清除；長期保留點是 backups 目錄內的 bundle 和原 repo tag，不依賴暫存 clone。

## 新功能的退出開關

設定 keys 與對應啟動參數已實作：`--job-runtime`、`--tool-registry`、`--process-sandbox`、`--model-capabilities`。啟動參數只影響該服務，不改使用者的設定檔。

| Change | 模式；初始值 | 停用前必要條件 | 資料相容方式 |
|---|---|---|---|
| E | scripted/replay/live 實驗明確選擇 | runner 回收自己啟動的 fixture | 新封套獨立存放，原 evaluator 仍可讀舊 RunRecord |
| J | job_runtime_mode=legacy/observe/enforce；legacy | 停止新 admission、取消或等待既有 job、確認持有資源已釋放 | jobs-v1 是獨立診斷 sidecar；不遷移舊 conversation |
| T | qwen_tool_registry_mode=legacy/observe/enforce；legacy | registration 不再接新 call、既有 call/cleanup 已結束 | tools.py 相容 facade 與原 schema 保留 |
| S | qwen_process_sandbox=legacy/required；legacy | 已啟動 wrapper 依原 policy 清理完成 | sandbox report 是新 diagnostics，沒有改 checkpoint 格式 |
| M | model_capabilities_mode=legacy/observe/enforce；legacy | 已凍結 profile 的回合完成或取消清理 | derived metadata 獨立，原 setting keys/native config/session 保留 |

Observe 只能比較計算／事件，不得同時執行新舊 handler 或發送兩次模型請求。required 失敗不能自動降為 legacy；降級是明確政策選擇，只影響後續新 call。
模式依賴同樣要驗證：T enforce 要求對應 producer 的 J enforce，S required 要求 J/T enforce；非法組合在 admission 前拒絕，不因關掉某一層而讓下一層繼續使用失去清理責任的路徑。

## 程式回退順序

1. 停止接受新工作，列出每個 runtime/owner 的 queued、running、stopping、cleanup_failed 及 shared-service leases。保留必要診斷，不將 stop ACK 當成資源回收證明。
2. 取消或等待當前工作，持續 drain output、reap、釋放 call/worker/scratch/worktree leases。共用 MLX/MCP 只有其 owner 能關閉；不誤傷別的對話。
3. 如有 cleanup_failed，不卸載持有清理責任的 manager。顯示未回收資源與原因，按已持有且可驗證 identity 的 handle 處理；不能依 restart journal 的裸 PID 猜測終止目標。
4. 在所有相關工作已釋放後，按 S → T → J 停用相依的 enforcement／registry／job authority，再切換至保存的程式版本。M 可獨立停用，但當前回合使用的 profile 必須先完成退出。E 只在離線驗證時使用。
5. 以隔離 fixture 確認舊程式啟動、舊對話讀取、原生 session 引用、圖片記錄與實際 effort/variant 派送，再恢復 admission。無論使用 feature flags 或基準 checkout，都要驗證真正啟動的是所選程式版本。

若程序已崩潰，新 runtime 只能把舊活動 job 標為 interrupted/resource unknown。診斷存在不代表取得可安全接管的 process handle，也不代表可以重播 shell、重跑生圖、重新 merge patch 或刪 worktree。

## 資料與效果不可混為一談

- 舊 Conversation.to_dict 只保留已知 top-level keys；新 job/profile 資訊不得靠塞入未知欄位來保存。用 versioned sidecar，基準版可忽略它而不破壞原對話。
- Job journal 記錄 lifecycle 與既有 evidence ID，不另存一份相互矛盾的工具成功判定；新功能不得插入舊 reader 不支援的 trajectory EventKind。
- Git 回退不會撤銷 shell 寫檔、已發布的 patch、外部 MCP/API 效果或已交付圖片。針對特定效果的補救須有自己的 owner、證據與使用者授權。
- 不以回退為由改寫 Claude/Codex 原生設定、刪模型權重或自動替換 .ai-shared。真實資料相容應先用專屬 fixture 驗證。

## 實作期間的版本節點

每個可驗收切片維持獨立 commit；完成對應 gate 後建立 checkpoint tag。實際清單見[實作紀錄](implementation.md)；S 只標 foundation，沒有 native release tag。

規劃文件已在獨立分支提交並另存 plan bundle。使用者後續已授權實作；實作在 `impl/harness-evolution-20260906` 隔離分支完成驗收後整合本機主專案。每階段 bundle hash 由提交後 receipt 記錄，避免在同一 commit 內宣稱包含自己的 hash。没有推送遠端。

每次 checkpoint 保存：source commit、測試環境與結果、原生平台證據、仍未驗證項、新資料 fixture 和基準回讀結果。任一 gate 不通過就留在該切片，不能靠建立 tag 代替驗收。
