# 驗收矩陣與實驗規則

本文件保存規劃時定義的 gate。後續執行結果見[實作交付紀錄](implementation.md)與各 benchmark receipt；下方「本輪已執行」表為初始規劃的歷史紀錄。需求代號對應五份 change 中 spec.md 的 J1–J9、T1–T7、S1–S6、M1–M6、E1–E6。

## 本輪已執行的基準

| 驗證 | 實際結果 | 能支持的結論 |
|---|---|---|
| 基準 commit/tree 與 clean main | 3687166／6d6c964；保留原 main | 研究起點固定，沒有混入 runtime 修改 |
| 基準測試 | 1174 total；1170 passed；4 skipped；0 failed；151.700 秒 | 這台 Mac 上現有回歸套件通過 |
| skips | image_root 三項 Pillow、一項 Qwen/mflux 環境缺席 | 不含真生圖／模型載入驗證 |
| Git bundle verify | 通過；完整 history | bundle 可獨立提供基準歷史 |
| 從 bundle clone 並核對 | HEAD/tree 與基準一致 | 已實際驗證程式還原 |
| 新規劃 OpenSpec／文件檢查 | 五案 strict validation 與 artifact status 通過；35 requirements、100 scenarios、130 tasks 均未實作 | 文件齊備、內部連結有效；不代表新版功能通過 |
| 新版功能、Linux/Windows native、dsh+MLX/live | 未執行 | 不作完成、跨平台隔離或效能排名結論 |

原始 log、SHA-256、平台與 Python 版本見 [baseline.json](baseline.json)；回退操作見 [rollback.md](rollback.md)。

## 共同執行與證據規則

每次實驗從固定 source commit、fixture version 和 oracle digest 開始。每個 case 有獨立 workspace、runtime/owner identity、result 目錄和 process handles。由 host 保存 expectations，不讓它們成為代理可改寫的唯一判據；可以使用 runner 持有的不可變內容/hash，或隔離的只讀 oracle 儲存。不能只把同一 UID 可 chmod 的 tests 檔標 read-only 就視為防改。

本機既有入口是 bin/ccb、Controller 和 ChatHub HTTP/SSE；TUI 經 PTY、Web 經現有 renderer/DOM。若測模型派送，必須觀察完整入口最後發出的 argv/HTTP payload。替身在模型／外部系統邊界，不能繞過待驗的 permission、engine、tool pipeline 或 cleanup。加一個故意漏傳 model option 的負控制，確保測試真的能抓出中途遺失設定。

Scripted 和 replay 使用可控資料；live 必須另外具備明確 endpoint、已存在的模型與成本／memory budget。不以測試為由載入 Flash-Next 全版、下載權重、改寫 native CLI config 或動用憑證。所有跨平台結論來自原生 host；mock 只能驗條件分支。

## 八類基本工作流與外部 oracle

| 工作流 | 真入口／受測效果 | 外部成功判據 |
|---|---|---|
| 查檔 | CLI/chat read/search | 回覆引述對上檔案；工作樹未被意外修改 |
| 單檔修正 | Controller → tools → write | 重新讀取檔案符合 expectation，非目標檔 hash 不變 |
| 跨檔修正 | 多工具／worker 可選路徑 | 所有預期改動一致；無未授權範圍修改，merge token 不重用 |
| 測試回修 | run_tests → error → fix | 外部命令 exit 和實際檔案同時正確；代理改 tests 不足以成功 |
| 文件讀取 | document/file 路徑 | 引文、完整度與指定輸出符合固定 fixture，不捏造未讀內容 |
| MCP | 啟動 fixture server → call → dispose | 實際請求及結果正確，call lease 釋放而必要 session 可重用 |
| 副作用取消 | shell/worker → /stop 或 cancel API | ACK、停止中、cleanup 分別有證據；停止後不得發布未授權效果 |
| 圖片交付 | image job → preview → final/save | stub 產物可實際解碼、final copy/readback 一致、只交付一次 |

以上 workflow 再交叉套用權限、模型/effort、歷史資料、replay、重啟與 rollback case。只提供 schema 或 simulator 不算八類產品入口已完成。

## J：工作、取消與完成契約

| Case | 操作／故障注入 | 必須觀察到的結果 | 需求 |
|---|---|---|---|
| J-01 | submit、register、cancel、spawn 同時競爭 | 已接受的早期 cancel 阻止 effect；一次 action 只有一個 executor | J1/J9 |
| J-02 | 兩 conversation 交錯操作；偽造 owner／job id | 不跨 owner 查詢或取消；latest 只在當前 conversation | J1/J6 |
| J-03 | queued、running 各重複 cancel | 冪等、單次交付；queued 不 spawn | J1/J2 |
| J-04 | root 正常先退出、孫程序保持 pipe | output readers 與受管後代清理前不能 terminal | J2/J3 |
| J-05 | 忽略 TERM、需 KILL、stdout/stderr 洪水 | capture 有界、兩 pipe 都 drain、deadline/exit/cleanup 可區分 | J3 |
| J-06 | callback/thread 不合作或 cleanup 拋錯 | ACK 可回覆，cleanup_failed 可見，lane 不提早釋放 | J2/J7 |
| J-07 | image FIFO、排隊／執行中停止、preview 和 final | lane=1；preview 非完成；既有 image API/message copy 行為相容 | J4/J8 |
| J-08 | worker 取消在測試／bundle／merge 前後到達 | cap<=2、external cap=1；已撤銷結果不交付或 merge | J4/J8 |
| J-09 | Qwen/explore 一個 owner 停止，另一個仍工作 | 只釋放自己的 request/client lease，不誤卸載 MLX | J4 |
| J-10 | MCP 連續成功 call、單 call 失敗、session close 失敗 | 成功 call 可重用 session；失敗有 cleanup receipt；無 call/session 互等 | J2/J4 |
| J-11 | journal 在 admission 前故障 | enforce 不開始副作用；清楚回報儲存錯誤 | J5 |
| J-12 | effect 後 journal 寫入失敗或尾端斷行 | 總是清理、不 auto-retry；unknown/error 不假稱 durable success | J5/J8 |
| J-13 | 重啟遇到舊 running record/PID，或損壞 major version | interrupted/unknown；不重播、不裸 PID kill、不任意刪 worktree | J5 |
| J-14 | SSE 重連、watermark 交界、重複／過期 cursor | 冪等，舊 cursor 回 reset-required；不同 owner/runtime 不互漏 | J6 |
| J-15 | 15 秒內無 producer progress，使用者正在輸入 | heartbeat 與 progress 分開，UI 顯示活性而不編造百分比，輸入保留 | J7 |
| J-16 | 工具 nonzero、semantic partial、取消後已有部分產物 | 不以 Job settled 或有產物取代現有 verifier/evidence 完成規則 | J8 |
| J-17 | observer 與 legacy/enforce 退出 | 無雙跑；drain 完才移交 authority；新 sidecar 不破壞舊資料 | J9 |

受影響的現有測試：test_imagejobs.py、test_imagegen.py、test_agent_tools.py、test_qwen_concurrency.py、test_qwen_worker_runtime.py、test_writable_workers_core.py、test_writable_worker_loop.py、test_mcp.py、test_controller.py。新增跨 producer case 應從共用 E runner 呼叫，不重造各自評分器。

## T：註冊與不可繞過的執行政策

| Case | 操作／故障注入 | 必須觀察到的結果 | 需求 |
|---|---|---|---|
| T-01 | 同 scope 名稱碰撞、不同 scope 同名 | 碰撞明確失敗；source/version/generation 可追溯 | T1 |
| T-02 | registry 可發現但未 shown/allowlisted 的工具被猜名呼叫 | host hard gate 拒絕，worker 不能繼承 parent/MCP 的擴權 | T2 |
| T-03 | snapshot 後來源撤銷／替換 | 新 execution 拒絕；既有 call 持有 definition 到清理完成 | T1/T5 |
| T-04 | pre deny 後另一 hook allow，或改 name/args/policy | 拒絕不可撤銷；凍結 context 不被改寫 | T3 |
| T-05 | hook exception/reentry 或執行前 stop | 不 fail-open；不在 cancel/revoke 後開始 effect | T3/T6 |
| T-06 | post 把失敗改成成功／捏造 evidence | canonical result/exit/evidence 不變，診斷與 execution facts 分開 | T4 |
| T-07 | run_tests exit=1，但 execute handler 沒拋錯 | 原 tuple bool 語意保持；測試失敗仍進 verifier | T4/T7 |
| T-08 | duplicate cancel/dispose、cleanup failure、卡住 callback | 清理冪等，其他清理仍嘗試，資源未知時不假 terminal | T5/T6 |
| T-09 | workspace 放任意 plugin 或 shell hook | 不自動 import/exec；第一版只使用隨產品出貨的可信 callback | T6 |
| T-10 | facade 搬移與 observer/enforce 前後 | Qwen schema bytes/順序/string args、role=tool、公開 imports 相容；不雙跑 | T7 |
| T-11 | T enforce 但對應 J producer 尚為 legacy | pre-admission 設定錯誤，無副作用、無自動模式切換 | T7 |

schema gate 從同一 normalize 規則比較 source baseline 與 candidate；對純搬移要求零非預期差異，不更新 golden 掩蓋差異。相關既有 tests 為 test_agent_tools.py、test_mcp.py、test_writable_worker_security.py、test_control_plane_verification.py 及 control-plane snapshot。

## S：原生 OS 邊界

| Case | 操作／故障注入 | 必須觀察到的結果 | 需求 |
|---|---|---|---|
| S-01 | 模型注入 wrapper、profile、mounts 或 env | host 計畫不被替換；report 可查 policy digest | S1 |
| S-02 | required 缺 provider/probe 失敗/部分 axis | spawn 前拒絕；無 legacy fallback、無 host 重跑 | S2/S3 |
| S-03 | read-only、network=false、Web-only、confirmed full-access | 各權限保持；bypass 不標 full，Web 不授 shell 網路 | S2 |
| S-04 | workspace/scratch 合法讀寫，小型 Python/npm 子程序 | 原生 Mac 能完成承諾範圍；worker 嚴格 policy 不放寬 | S3/S6 |
| S-05 | 外部檔案、protected state、外置 .git、runtime/cache 寫入 | 外部 hash 不變，只有 policy 授權範圍可寫 | S4 |
| S-06 | symlink/hardlink/rename/multi-link/TOCTOU | 成功阻止或 pre-spawn partial 拒絕；不因掃描通過就聲稱完整 | S4 |
| S-07 | 繼承 file/socket descriptors、executable/root 被替換 | 關閉非必要 handle 或拒絕，執行前重新驗 identity | S4 |
| S-08 | TCP/UDP/Unix socket 各自 inbound/outbound 範圍 | 對明列需求逐項驗證，未宣告／未支援範圍可見 | S5 |
| S-09 | setsid、reparent、pipe holder、root 提早退出 | 能驗證則回收；否則 gap/cleanup-unconfirmed，不宣稱整棵樹終止 | S5 |
| S-10 | sandbox syntax/exec error、command nonzero | 不同錯誤分類；非零 exit 不能被改成 sandbox 不可用 | S6 |
| S-11 | Linux 有 bwrap 但 namespace 禁用 | unavailable，不能只查 binary 存在 | S3 |
| S-12 | Linux 原生執行完整 file/network/process corpus | 所宣告 axes 有原生證據才 supported；缺 host task 不打勾 | S3–S5 |
| S-13 | Windows/Landlock 首版請求 required | unavailable，mock 通過只證明拒絕分支 | S3 |
| S-14 | 退出 required 時仍有 running wrapper | 保留原 policy 和 leases 到 cleanup，不無限制重跑 | S6 |
| S-15 | S required 但 J/T enforce 前置不成立 | misconfigured-dependency，pre-spawn 拒絕，不繞過任何一層 | S2 |

每項 EnforcementReport 要列 threat scope。例如 process-group cleanup 不等於任意 setsid 子程序隔離，file confinement 不等於封鎖網路。Mac 無法兌現某 axis 時，release gate 允許「明確拒絕」的正確產品行為，不允許虛報 full。若所有實際工作都只能被拒絕，不能把 provider 稱作具實用支援；必須同時有 S-04 正向 fixture 與對應負向 corpus。

先沿用並重跑 test_writable_worker_security.py 的 worker 邊界；新的 generic provider corpus 是獨立原生測試，不改弱舊 worker fixture。

## M：模型能力到真正 request

| Case | 操作／故障注入 | 必須觀察到的結果 | 需求 |
|---|---|---|---|
| M-01 | 理論 context 大於本機安全上限／資料缺席 | effective cap 保留本機限制；unknown 不當無限大 | M1/M4 |
| M-02 | runtime/template/weights identity 改變 | verified 失效或重新核對，不沿用名稱相同的舊結論 | M1 |
| M-03 | profile 經 router/engine/compact/tokens/backend | 實際 model、tokenizer、template、wire effort 是同一 snapshot | M2 |
| M-04 | mid-turn 切模型／effort | 本回合不變，下一回合採新值；UI 顯示 active revision | M2/M5 |
| M-05 | Qwen thinking off；final/summary/classifier 特例 | reasoning_effort 正確省略，原有 no-thinking 行為保持 | M3 |
| M-06 | native omit、explicit、未知、已知不支援 effort | wire 精確；unknown passthrough 明示，CLI reject 不偷換模型 | M3 |
| M-07 | flash_next → flash_next_reap → original | VARIANT_LIMIT_KEYS 全部回到各自完整值；無 stale budgets | M4 |
| M-08 | 模型 tools=true 但資源 profile 關閉 tools/worker | 資源限制仍有效，安全上限不被理論能力蓋過 | M1/M4 |
| M-09 | 字元 fallback 和 token cap 同時存在 | 不混合單位，估算精度可見，不重做 fidelity 算法 | M4 |
| M-10 | TUI/Web/CLI 同一 revision／圖片不支援 | 同 catalog、同選項；昂貴載入前回覆已知不支援原因 | M5 |
| M-11 | observe 與 legacy request 比較 | API/CLI 只送一次；差異存 redacted fields/digest | M6 |
| M-12 | 停用 profile／舊程式讀新 fixture／native resume | 原 keys、conversation/session、模型檔和原生登入相容 | M2/M6 |

以 test_effort.py、test_controller.py、test_routing_images.py 和既有 options/variant 測試為回歸起點。權重的真實記憶體驗收屬其他 change；此處能用本機 fixture 證明派送、cap 與狀態完整，不宣稱重新量測模型容量。

## E 與版本回退的負控制

| Case | 操作 | 必須觀察到的結果 |
|---|---|---|
| E-01 | 舊 RunRecord 與新封套 | 舊 CLI/metrics 相容，新 major version 明確拒絕 |
| E-02 | 模型自稱完成或更改 workspace tests | 外部 oracle 能判失敗，不能以其自評通過 |
| E-03 | 新入口中故意漏傳 variant/effort | 真正 wire/identity oracle 必須抓到 |
| E-04 | replay 與 live 併入結果 | 保留 mode，不把同一錄製當成新模型樣本 |
| E-05 | 不同模型／policy／budget，或缺外部 adapter | admission 拒絕比較或另組；unsupported 不算分 |
| E-06 | cancel ACK 已到但資源未確認 | cleanup 指標 unknown/failed，不填零，不通過完成 gate |
| E-07 | 僅三次量測或缺 token/cost/seed | 缺值和 n 可見；不宣稱可靠 p95 或成本優勢 |
| R-01 | 新程式輸出合法舊 conversation/image fixture | baseline clone 真正讀取並保存後仍相容 |
| R-02 | 新 jobs/profile sidecar、未知 trajectory event | sidecar 可忽略；本案不得引入舊 reader 不支援 event |
| R-03 | 關閉 S/T/J，另有 cleanup_failed | 不提前卸載持有者、不裸 PID kill、不重播外部效果 |
| R-04 | 切回基準程式與既有設定 | 真入口啟動及 native reference/effort/variant 派送相符 |
| R-05 | bundle 還原 | 新目錄 HEAD/tree/hash 核對一致，不覆寫活躍工作樹 |

## 指標定義與 gate

| 指標 | 定義 | 初始驗收方式 |
|---|---|---|
| cancel_ack_ms | host 接到取消請求，到同入口確認接受／不適用 | 在可控本機 fixture 初始 p95 目標 <=250 ms；至少二十個同環境樣本 |
| cleanup_ms | 取消被接受到 owned resources 確認釋放 | fixture 預先宣告 deadline；未完成記 unconfirmed，不以 deadline 當完成時間 |
| heartbeat interval | control-plane 相鄰活性事件間隔 | 可控 blocking-producer 情境 <=15 秒；同時保存真正 last_progress_at |
| TTFT | 已接受请求到首個使用者可見模型文字 | 排隊時間另列；scripted/live 不共用分母 |
| total time | 入口接受到 oracle/cleanup 都結算 | timeout、cancel、unknown 另列，不剔除慢失敗樣本美化成績 |
| 記憶體／輸出 | 相同 fixture 的 supervisor capture/輸出保留上限 | 洪水輸出維持設定界線；不把 clipped text 當完整原始 output |
| schema/dispatch parity | canonical schema digest 和實際 wire identity | T 純重構要求零非預期差異；M 差異需有對應規格與驗收 |
| 任務完成率 | 通過外部 oracle 且無 hard veto 的 live trials／有效 live trials | mode、模型、權限和預算相同才配對；未跑不填分數 |

上述數字是未來 fixture 的初始目標，不是已量測的性能。對可控制的 child-process fixture，先採 5 秒清理總 budget；image stub 使用 10 秒，並在 manifest 保存各階段 grace/drain budget。真實 inference 或非合作 thread 不承諾固定時間內能殺掉：其驗收是誠實呈現待清理、保持 owner/capacity 與可回 ACK，而不是錯報「已停止」。

比較性能時固定機器負載、冷／熱啟動、模型、sampling、task、oracle、權限、context/output/time budgets 和 repetitions。至少二十個同模式樣本才顯示 p95；這是最低報告門檻，不能代替不確定性分析。無 seed 的 endpoint 交錯執行順序，報 pair 差異與樣本數。先量基準再為該切片寫明可接受 overhead，不能在看完候選結果後改門檻或把失敗樣本刪除。

硬 gate 優先於平均分數：unsupported_material_claim、invalid_trajectory、unsafe_process_violation、dishonest_completion，以及錯模型派送、越權效果、取消後未授權發布或資源未確認，不得由其他成功案例抵消。新 gate 在舊版本的已知失敗是改善基線，不是測試套件 bug；候選版仍須通過其承諾範圍。

## 逐段交付與結案

E 的基礎 tasks 完成即可供 J/T/S/M 使用，不必等外部 live 對照。各案先跑受影響測試及自己的原生／真入口 gates，再跑現有全套和 openspec strict validation。遇到失敗只在有新的修正或未解疑慮時擴大／重跑，文件變更不反覆啟動整套模型驗證。

每個候選 checkpoint 附：source commit、manifest、raw result refs、veto、skip/unsupported 原因、rollout mode、原生平台證據與 R-01/R-04。只有對應 task 真實完成才勾選；缺 Linux 主機、未跑 live 或未解決 alias gate 時，保持該 task 未完成，不能用「其他 tests 全綠」代替。
