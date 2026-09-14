## 1. E 基礎：固定證據與相容封套

- [x] 1.1 核對已保存 baseline tag、bundle 與測試紀錄；鎖定 fixture/oracle version 和 task taxonomy，列出 baseline 已知缺口，不改寫舊結果。（E1/E6）
- [x] 1.2 定義 ExperimentManifest、ScenarioResult 與 execution_mode schema；加入 major version、缺值、digest、秘密遮蔽與單位驗證。（E1/E2）
- [x] 1.3 實作與原 RunRecord/matrix environment metadata 的 adapter，驗證 metrics/replay/ablation/matrix 舊 JSON 輸入與 veto 相容。（E1/E5）
- [x] 1.4 建立 host-owned oracle 與 disposable workspace/port/process fixture factory；驗證代理不能改 expectation、runner 失敗仍回收自身資源。（E3）

## 2. ccb 真入口與 baseline 情境

- [x] 2.1 建立經 bin/ccb 啟動的 CLI scripted runner；使用測試 PATH/建構器替換昂貴 backend，不加入 production bypass。（E2）
- [x] 2.2 接 ChatHub HTTP/SSE 與 Controller 命令入口，記錄實際 backend argv/HTTP payload；用故意漏傳 option 的負控制確認 oracle 有效。（E2/E6）
- [x] 2.3 接現有 PTY 與 Web DOM 測試，驗證 TUI 命令、Web 設定到相同控制鏈及輸入保留。（E6）
- [x] 2.4 加入查檔、單檔修正、跨檔修正、測試回修四類 fixture，以獨立讀檔與 command exit 驗證結果。（E3/E6）
- [x] 2.5 加入文件讀取、MCP、本機副作用取消、圖片交付四類 fixture；生圖以可解碼小 fixture 替換模型，明示非 live。（E2/E3/E6）
- [x] 2.6 加入權限、實際模型/effort、歷史 RunRecord/對話、基準版回讀的橫向情境，將未支援案例明確分類。（E1/E6）
- [x] 2.7 跑出不可變的 ccb scripted baseline；記錄 known-gap/unsupported/not-run，不把未實作 J/S 的行為硬寫成通過。（E5/E6）

## 3. 指標與後續 change 的整合 gate

- [x] 3.1 實作 TTFT、total time、cancel ACK、cleanup 的獨立起訖與 unknown 語意；少於二十個有效同模式樣本不報 p95 結論。（E5）
- [x] 3.2 把外部效果、程序殘留、越權、錯誤模型派送接到現有 veto；加入「自述成功但 oracle 失敗」的負控制。（E3/E5）
- [x] 3.3 加入固定 schema normalization/digest 比較；不自動改 golden 以掩蓋 T 的非預期變化。（E6）
- [x] 3.4 讓 J/T/S/M fixtures 共用封套與既有 aggregator；區分 baseline 已知缺口、candidate 必須修正項及平台未執行項。（E1/E6）
- [x] 3.5 建立結果匯出，報樣本數、未配對因素、缺值、失敗案例與 raw evidence hash，不產生無依據排名。（E4/E5）

## 4. 外部 adapter 與 live 比較；不阻塞以上基礎

- [x] 4.1 在實作當時核對並 pin dsh commit/runtime 與相容 provider；建立可選 adapter，缺席時維持 ccb runner 可用。（E4）
- [x] 4.2 用現有測試 endpoint 驗證文字、tool-call/result、error、cancel 協定；MLX/parser 不相容時保留 unsupported 並記 root cause。（E4）
- [x] 4.3 實作 manifest admission：同模型、policy、預算和效果對齊；產品預設與共同工具介面兩種實驗分組。（E4）
- [x] 4.4 驗證 replay 記錄可重跑且不計為新模型樣本；錄製來源與 adapter identity 可追溯。（E2）
- [x] 4.5 在有明確 live 設定、現有可用模型與預算後執行配對 trial；不具備條件時此 task 保持未完成，不以 scripted 替代。（E2/E4）
- [x] 4.6 依足夠重複次數與交錯順序產出對照結論，缺 seed/token/cost 明示；live gate 不回填到舊 2×2 gate，除非契約完全相符。（E4/E5）

## 5. 相容、文件與結案

- [x] 5.1 在獨立 clone 演練停用新 runner 和舊 evaluator 回讀；新結果不被當成 production conversation 自動載入。（E1/E6）
- [x] 5.2 更新 QWEN_CONTROL_PLANE 與評估操作文件，校正 openspec/project.md 已過時的多代理／圖片／sandbox Non-goals，將純文件校正獨立 commit。
- [x] 5.3 執行相關入口／評估測試、全套既有測試與 openspec strict validation；記錄環境 skips 和未執行 live/native gates。
- [x] 5.4 保存新實驗結果 manifest、驗收紀錄與階段 checkpoint；僅在所有必要 tasks 的真實證據齊備後結案。
