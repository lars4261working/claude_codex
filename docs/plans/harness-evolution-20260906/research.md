# 原始碼研究與設計依據

## 固定來源與方法

ccb：36871664388b3f57bbbe067ef42a4cbf0ddbed23（2026-08-30）；原始工作樹開始時乾淨。
deepseek-harness：d347e703908d0406b7a7ef80e3a0e594d86b2215（2026-09-04），版本 0.1.3-alpha.1。
已讀其 docs 與 core/jobs/subagent/sandbox/llm/mcp 實作，未執行對方 npm scripts 或真模型。

下文的「觀察」是原始碼／本次測試可支持的事實；「決策」是 ccb 的新設計；「待驗證」不是已重現 bug。
本計畫借鏡介面與測試方法，以 ccb 的 Python 模組實作；未複製對方程式碼。

## R1：統一工作應從已有的圖片契約擴充

觀察：

- ccb/imagejobs.py:197、325、361、404：process-local FIFO、排隊直接取消、執行中只先設 cancel_requested，runner 回來才結算；shutdown join 逾時不偽稱 terminal。
- ccb/imagegen.py:746：保留原 process group，先 TERM 再 KILL 並檢查 group；已處理父程序退出而孫程序仍占 pipe 的情境。
- ccb/agent/tools.py:692：一般 shell 用 subprocess.run(capture_output=True)，沒有 should_stop 輪詢；輸出是在整包擷取後才 clip。這是結構性差距，不代表本輪已重現所有子程序洩漏情境。
- tools.py:1174：run_tests 已有 Popen、should_stop、bounded head/tail drain；worker 分支另套嚴格 Seatbelt。
- ccb/agent/concurrency.py:109：ClientRegistry 已有 stop/start 競態處理與 worker 數；StopReport 有 workers_alive，不能丟掉這項資訊。
- ccb/agent/mcp.py:417、960：MCP session 活一個 Qwen turn，成功 call 後可重用 session；close 沒有 structured cleanup report。call 完成不等於 server process 應該退出。
- ccb/chat/backends.py:1589：worker invalidation、client unregister 與 MCP close 在 finally；不能把 UI final 早於這些清理的時點當成資源全釋放。
- ccb/chat/conversation.py:119：to_dict 只重建已知 top-level 欄位。單靠增加頂層 job 欄位，舊版 save 會遺失它；新的診斷 journal 必須獨立存放。

對方的 [Job 契約](https://github.com/deepseek-ai/deepseek-harness/blob/d347e70/docs/subsystems/jobs.md) 將 producer 資源和 registry identity 分開；done 代表資源釋放。[jobs-local 原始碼](https://github.com/deepseek-ai/deepseek-harness/blob/d347e70/packages/jobs/jobs-local/src/index.ts) 也顯式處理 cancel 丟例外，標明可能 orphan，沒有由 registry 憑空保證停止。

決策：共用 lifecycle schema 和監督介面，保留每種 producer 的資源排程。圖片 lease 保持一件、worker request cap 保持二／外部一；MCP server 是 turn-owned service，call 是其短生命操作。Qwen model server 是共享服務，釋放 client/request lease 後即可結算單次工作，不要求卸載模型。

待驗證：不合作 Python thread 無法被安全強制終止；失敗清理必須顯示 cleanup_failed、保留容量占用／資源隔離並阻止相依工作，不以 timeout 冒充取消成功。

## R2：ToolSpec 已有，不需先導入通用外掛框架

觀察：

- ccb/agent/tools.py:215 已有 frozen ToolSpec；available_tools、select_tools_for_task、openai_schema、execute 各自有責任。
- execute:2584 附近在 global registry 查找前檢查 exact allowed_tools；dynamic_tools 是 per-turn MCP，不是全域可執行來源。
- ccb/agent/capability.py 的 pending activation 只在 safe point 生效；新 registry 要保留這條界線。
- ToolSpec 參數常使用 string 是本機 Qwen parser 的兼容要求，不能在「結構化」重構時全改成 integer。
- run_tests 的 nonzero returncode 是 execution failure evidence，但 execute 的第二回傳值主要表達 tool handler error。兩者需分欄，不能順手改壞重試熔斷與完成判定。

對方把註冊、policy、hooks、dispatch、final result 分層，且核心 guards 可拒絕但不能被其他 hook 撤銷；參見 [工具管線](https://github.com/deepseek-ai/deepseek-harness/blob/d347e70/docs/tool-execution-pipeline.md) 及 [tools registry](https://github.com/deepseek-ai/deepseek-harness/blob/d347e70/packages/core/tools/src/index.ts)。

決策：先做受信任內部 extension seam。pre hook 只 deny/abstain，參數和身分不可改；post hook 只回傳診斷，不改 canonical execution facts。所有 hook 時間、有界輸出、錯誤與清理有紀錄。Python process 中的 callback 並不是防惡意程式的隔離邊界，因而不掃描並執行任意工作區 plugin。

待驗證：工具來源撤銷與正在執行的 call 競態、hook 重入、snapshot 的 schema 順序、module split 對既有 monkeypatch 測試及 imports 的相容性。

## R3：OS sandbox 的「支援」要拆成可實測的軸

觀察：

- ccb/agent/sandbox.py:10 明確記載一般 shell 指令黑名單屬軟邊界。
- tools.py:1034 的 worker profile deny network、fork 與一般 exec，只開已知 Python，並對讀根、scratch 與 git admin 有特別規則。直接套到 parent shell 會破壞 npm、編譯器與子程序測試。
- 本機為 macOS 26.4.1 arm64，存在 /usr/bin/sandbox-exec；此處沒有 bwrap 或 Linux/Windows 原生測試環境。
- 目前 worker tests 通過只證明既有 worker policy，不能證明未寫出的 generic shell policy。

對方 [sandbox 文件](https://github.com/deepseek-ai/deepseek-harness/blob/d347e70/docs/subsystems/sandbox.md) 的模式主要描述 file effects，另有 partial/full 宣告，不能直接拿來宣稱網路也隔離。ccb 保留獨立的 qwen_allow_network、qwen_web_access 兩軸。

[Bubblewrap 官方說明](https://github.com/containers/bubblewrap) 指出安全模型由呼叫者提供的參數決定，並提供 mount、PID、network namespace。決策是明確設定 read/write mounts、process namespace 與 network policy，不能只因找到 bwrap 就標「安全」。
[Linux Landlock 官方文件](https://docs.kernel.org/userspace-api/landlock.html) 要求按 runtime ABI 辨認支援權限；本次文件已包含不同 ABI 的 TCP、UDP 能力及繼承 descriptor 的限制。不能沿用舊文章一概說它能或不能封網路，因此首版不以 Landlock 做自動 fallback。

決策：

- Mac Seatbelt 與 Linux bwrap 用同一結果格式，不保證同一實作或相同支援矩陣。
- required 預設要求所選 policy 的必要 axes 全部可執行；partial/unavailable 拒絕起程序。legacy 是使用者明確的相容模式，不是啟動失敗的自動回退。
- 檔案讀界線／寫界線／網路／程序回收能力分欄，報告是對宣告 threat model 的保證，不代表通過安全稽核。
- 同一 PGID 的後代退出可以驗證；任意 setsid/daemon 化不能用 killpg 包裝成已驗證完整 process tree，相關 case 是 provider 的 release gate。
- 工作區外 read roots、執行 runtime roots、stdin/stdout descriptor 與環境只按 host policy 授予；工作區程式／MCP 回傳無權修改 policy。
- Windows 僅有 unavailable 描述；本輪不把專案擴為支援 Windows。

待驗證且會擋 required rollout：hardlink／symlink／rename alias、.git 外置 worktree admin、外部 runtime 相依、既有 cache 寫入、繼承 descriptor、UDP/Unix socket、setsid/reparent、parent 正常退出仍有後代。若平台無法滿足某個承諾，降低宣告範圍並保持拒絕，不靠更多黑名單掩蓋。

## R4：模型能力表必須包含實際派送與機器預算

觀察：

- config.py:443 起 effort 已是單一後端表；要改進的是 model-level specificity，不是再做一份 UI 清單。
- config.py 的 MODEL_VARIANTS、VARIANT_LIMITS、VARIANT_PROFILES 與 VARIANT_LIMIT_KEYS 定義權重路徑、request cap、實測記憶體與切換時的完整預算聯集。
- variant_settings:527 明確修過「只寫新版本宣告欄位會殘留舊預算」。
- backends/engine/router/compact/tokens 有多條 options 傳遞鏈；過去只測 launcher 會漏掉 engine 白名單。
- 原生 Claude/Codex harness 仍在各自 CLI；ccb 不能替 CLI 宣告未取得的模型能力。

對方 [provider 設定](https://github.com/deepseek-ai/deepseek-harness/blob/d347e70/docs/user/guide/providers.md#reasoning-effort) 與 [LLM adapter](https://github.com/deepseek-ai/deepseek-harness/blob/d347e70/packages/llm/llm-pi-ai/README.md) 將 menu key 映射到 wire value，modalities 與 context 由模型描述。其 user guide 的 OAuth 敘述與同版 llm-pi-ai 實作/README 有差異；這也說明應以固定版本實作和派送測試核對能力，不能只抄教學文件。

決策：ResolvedModelProfile 每回合解析一次，來源有版本／查核日期／verified、declared、unknown 狀態；先由目前 tables 產生等價資料。模型理論 context 和本機安全 request cap 是不同欄位，字元/token 單位不混算；token 演算法仍屬既有 fidelity change。

待驗證：自訂 CLI model 的 unknown 能力顯示、aliases/version pin、三個後端 effort 真正送出、Qwen thinking 關閉、換版對全部受管理 budget 與 tokenizer 的影響。不在這輪重新下載或載入 Flash-Next 驗證記憶體。

## R5：評估要查外部效果，且實驗模式不能混用

觀察：evaluation.py 有 RunRecord、matrix 的 environment metadata、first-error replay、ablation、matrix；scripts/evaluate_qwen_control_plane.py 是既有入口。tests 已有真子程序、HTTP/PTY/DOM fixture，但缺少跨情境一致的 manifest／effect oracle／adapter 執行規格。實作核對時已校正先前誤稱的 RunEnvironment 類別名稱。

對方 [testing policy](https://github.com/deepseek-ai/deepseek-harness/blob/d347e70/docs/testing.md) 要求測真正入口及外部世界：重新讀檔、重跑命令、確認未動的檔案位元一致；只對模型／網路等外部邊界做替身。其 [BENCHMARK.md](https://github.com/deepseek-ai/deepseek-harness/blob/d347e70/BENCHMARK.md) 提供 SDK 起點，不是與 ccb 同模型比較結果。

決策：同一 manifest 區分 scripted、replay、live；reference workspace 不讓代理改；oracle 從隔離 fixture 的檔案與外部 process handles 查驗。回放不是新模型推理，unit test count 也不是成功率。未知 tokens/cost、缺 Linux host、沒有外部 adapter 時保留 unknown/skipped。

待驗證：dsh 連這個 MLX endpoint 的文字／tool call／role=tool／取消相容性；通過後才做固定 task、budget、temperature、repeat count 的比較。seed 無法固定時記錄並做配對／順序交錯；不能聲稱 deterministic。

## 選項與取捨

| 選項 | 優點 | 代價 | 決策 |
|---|---|---|---|
| 全面改成 dsh/Cordis | 現成服務與外掛生態 | Node/runtime 接入、原生 session 和 MLX 特例重做、風險範圍大 | 不採用 |
| 只增加工具與 flags | 初期改得少 | lifecycle 和 authority 繼續分散 | 只用作 compatibility adapter |
| Python 介面化、分段遷移 | 保留已驗證行為，測試／回退清楚 | 一段時間要維護 facade 與 observer | 採用 |
| 先做 Skills/LSP | 容易看見新能力 | 新 process/registry 增加現有取消負擔 | 第一階段接口穩定後進行 |
| 先跑大規模真模型 | 直接看到任務表現 | 尚無可比 manifest，可能重現記憶體壓力 | 先建立 model-free gate |

## 實作前必須封閉的研究項

| ID | 問題 | 如何查證 | 未通過的處理 |
|---|---|---|---|
| O-J1 | shared MLX/MCP 資源如何和短工作結算分開 | service lease 與 stop race fixtures | 阻擋相關 adapter 啟用 |
| O-J2 | 工作 owner 在 Web/TUI 是否能一路帶到 cancel | 兩 conversation + 偽造 owner 測試 | 阻擋 unified controls |
| O-S1 | Mac generic shell 所需最小 runtime roots | 真 Python/npm 測試 fixture + deny probes | 缺能力明示拒絕 |
| O-S2 | alias/daemon/descriptor 是否超出聲稱 | 每項 native negative test | partial/unavailable，不開 required |
| O-S3 | Linux bwrap user namespace 可用性 | Linux 原生 host CI、實際 argv/probe | Linux 不宣稱通過 |
| O-M1 | 未知雲端模型的精確能力 | 本機 CLI metadata 或固定證據 | native-default、unknown；不造值 |
| O-E1 | dsh+MLX wire 相容 | 同 endpoint 協定 smoke | 外部比較格子標未執行 |
| O-E2 | 新資料能否讓舊版安全忽略 | baseline checkout 讀新格式 fixture | 不合併 schema-breaking 改動 |
