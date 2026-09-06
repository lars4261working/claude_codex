## 1. M1 資料來源與相容 profile

- [ ] 1.1 確認 E wire/identity oracle 可用；盤點 EFFORT_SETTINGS、VARIANT_LIMIT_KEYS、MODEL_VARIANTS/PROFILES 與目前 native CLI/runtime 版本。（M1/M4）
- [ ] 1.2 建立 ModelCapability、RuntimeCapability、ResourceProfile、ResolvedModelProfile 及來源/精度/version schema。（M1）
- [ ] 1.3 以現有 tables 建立等價初始 profiles，逐欄記錄 declared/verified/unknown；不補造未查核的雲端模型上限。（M1）
- [ ] 1.4 定義安全的自訂 metadata 讀取與版本失效，不接受任意 import/argv；runtime 不支持的功能不可由 metadata 擴張。（M1）
- [ ] 1.5 實作完整 budget 聯集解析及同單位 effective caps，保留 baseline defaults、Flash-Next 禁用條件與 REAP 安全上限。（M4）

## 2. M2 真正派送與 observer

- [ ] 2.1 建立 route 選定後一次解析的 immutable profile 與 revision，分清 variant/native model override；active turn 中途不重新採樣設定。（M2）
- [ ] 2.2 將 profile 接 engine/router/backends 的實際 model/effort wire，保留 native session resume/auth 行為。（M2/M3）
- [ ] 2.3 將 tokens/compact 的 model/tokenizer/template 選擇接同一 profile，不在本案改 token 算法或 vision digest。（M2/M4）
- [ ] 2.4 實作 effort label/config/wire 與 omit/off/unknown 分離；已知不相容設定有明確 legacy fallback 和可見原因。（M3）
- [ ] 2.5 維持 Qwen thinking-off、final-answer、summary/classifier 的現有特殊規則，capture request 證明 reasoning_effort 的省略行為。（M3）
- [ ] 2.6 實作未知 native model 的 native-default 與安全 enum unverified passthrough，CLI 拒絕不偷偷改模型/effort。（M3/M5）
- [ ] 2.7 接 legacy/observe/enforce；observer 計算差異但只送 legacy 一次，diagnostics 不保存 prompt/憑證。（M6）

## 3. UI catalog 與相容資料

- [ ] 3.1 提供 controller/server 的 serializable catalog，保留原 setting keys 與不同 backend/variant 欄位。（M5）
- [ ] 3.2 接 TUI /effort、Ctrl+P、/status、/settings 及 CLI status/tools，顯示 active profile 和不支援原因。（M2/M5）
- [ ] 3.3 接 Web model/effort 選單，移除重複能力枚舉；與 TUI 使用同一 revision 和可選值。（M5）
- [ ] 3.4 在昂貴請求前檢查已知不支援圖片／tools；未知能力維持可理解 fallback，不載入大型權重探測。（M1/M5）

## 4. 真入口與回歸 gate

- [ ] 4.1 經 CLI/controller/HTTP 入口驗證實際 argv/HTTP、model path、tokenizer/template 一致；故意漏傳中間 options 應被 oracle 抓到。（M2）
- [ ] 4.2 驗證 flash_next → flash_next_reap → original 的所有 VARIANT_LIMIT_KEYS 完整重設，以及工具/worker 限制不殘留。（M4）
- [ ] 4.3 覆蓋各後端 default/explicit/unknown/unsupported effort、Qwen thinking-off 與 native CLI reject，確認 UI 與 wire 都一致。（M3/M5）
- [ ] 4.4 驗證 mid-turn 模型切換、過期 metadata、runtime/weight fingerprint 改變、不同單位 cap 與 missing memory facts。（M1/M2/M4）
- [ ] 4.5 比對 observe 的真實單次派送與 legacy baseline；所有既有模型差異有規格理由或修正後才啟用 enforce。（M6）

## 5. 回退與交付

- [ ] 5.1 在隔離 clone 演練停用 capability layer、舊程式讀新 fixture，確認 native config/session、對話與模型權重未被遷移。（M6）
- [ ] 5.2 更新模型/effort 操作與能力來源文件，標清 unknown、理論 context 和本機可用 budget 的不同意義。
- [ ] 5.3 執行設定/派送/UI/variant 對應測試、既有全套與 openspec strict validation；未跑真模型 benchmark 清楚標示。
- [ ] 5.4 保存 M1/M2 分段 checkpoint、wire parity 和回退證據；後續新模型能力用獨立可追溯更新。
