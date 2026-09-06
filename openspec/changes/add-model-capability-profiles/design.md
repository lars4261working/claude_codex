## Context

依據 [研究 R4](../../../docs/plans/harness-evolution-20260906/research.md)。模型能力、權重版本、機器容量和使用者設定是不同資料來源。effort 已集中在 config.py，VARIANT_LIMIT_KEYS 完整重設修正與 engine/options 傳遞回歸必須保留。

## Goals / Non-Goals

**Goals:** 所選模型、tokenizer、能力、UI 及實际 request 一致；已知限制可查；未知能力不假裝已驗證。
**Non-Goals:** 更改 Claude/Codex 登入、重寫 native config、下載權重、重跑 Flash-Next 大記憶體 benchmark、實作縮圖/digest、在這裡重做 token 統一演算法。

## Decisions

### M1：分離模型宣告、runtime 能力與機器容量

新增 model_profiles.py：
- ModelCapability：backend、model/variant identity、modalities、tool support、reasoning choices、wire mapping、tokenizer/template identity、theoretical context/output limits、來源與 verified_at。
- RuntimeCapability：mlx_lm/mlx_vlm/native CLI 版本與實際 endpoint 功能；同模型換 runtime 不能沿用舊能力結果。
- ResourceProfile：目前已有的 resident_gib、safe_request_tokens、variant budgets 和可用 memory facts，不能把理論長 context 直接當 Mac 可用容量。
- ResolvedModelProfile：本回合完整選擇、effective values、來源／精確度、restriction reasons、profile digest。

verified/declared/unknown 分開。初始資料從現有 EFFORT_SETTINGS、MODEL_VARIANTS、VARIANT_LIMITS、VARIANT_PROFILES 轉成等價表，不把未查過的線上模型值寫成已驗證。小型自訂 model metadata 檔可描述資料，不能承載 argv 程式或 provider import。

### M2：一次解析，所有入口使用同一份 snapshot

resolve_profile(config, backend, model, runtime_facts) 在選定 route 後、組真正請求前執行；回傳 immutable profile。engine/router/compact/tokens/backends 不能各自再推測模型路徑或重新採樣設定。
UI 可預覽目前 profile，但會標明 active turn 使用的 profile revision，避免設定改了而同一回合中途改模型。下一回合才採新版本。

backend 執行前用 profile 產生固定 CLI argv／HTTP fields，token counter 用同一 tokenizer/template；記錄可分享的 profile digest 和 effective wire fields。Claude/Codex resume 仍使用原 session，profile 不承諾能改寫 CLI 內部未暴露的功能。

### M3：effort 與 thinking 精確映射

reasoning choices 的 label、config value、wire value 分欄；預設/omit 不是 off，也不是 unknown。Qwen thinking 關閉時保留其偏好但不送 reasoning_effort，UI 顯示未生效；final-answer/no-thinking 與摘要／分類器的既有行為維持。
已知模型明確不支援的 effort 不出現在可選選單；舊設定若不相容，顯示原因並採已定義 legacy default，不默默假稱該值已送出。未知 CLI model 仍允許 native-default 路徑；使用者明確指定但未經證明的 effort 標為 unverified passthrough，只允許原後端安全值集合，不標 verified。若 CLI 拒絕就回報，不偷偷換模型或降低思考強度。

新 explicit profile 可以縮小已知能力，不能憑空擴大 runtime 並沒有的圖片／tool 能力；不支援圖片在載大模型前返回可理解的原因。

實作查核修正（2026-09-06）：基準 compact 的摘要請求可能繼承 `qwen_enable_thinking=true`，並非一律 thinking-off。M2 保留 legacy/observe 的真實原行為，enforce 的 summary/classifier 另解析 purpose profile 並強制 thinking-off、省略 reasoning_effort。這是明列的派送差異；fake HTTP capture 覆蓋它，不以更新基線掩蓋變更。final-answer 的既有 no-thinking 規則仍保留。

### M4：保留預算聯集與不同單位

切權重版本仍以完整 VARIANT_LIMIT_KEYS 解析，未宣告值回目前 baseline DEFAULTS，不能只 merge 差異。曾修過的 flash_next → flash_next_reap → original 連續切換是必測案例。
token 型 cap 只與 token 型 count 比較；字元 fallback cap 保留原單位與估算標籤。effective token cap 可取模型、runtime、本機安全 cap、明確使用者較小限制的最小值；缺資料不填無限大，也不把字元 cap 除一個常數說成精確。
既有 Flash-Next 工具/worker 關閉條件不因模型宣告支援 tools 就移除；RAM profile 和 model capability 各管一層。

### M5：UI 與舊設定共用 catalog

TUI /effort、Ctrl+P、/status、/settings，Web model/effort 選單，CLI status/tools 都讀同一 server/controller 提供的 serializable catalog；不再在 HTML 增加第三份 enum。對話內選擇、model variant 與 native model override 使用不同欄位，避免把 variant 名當 API model。
保留既有 setting keys 和 native effort flags；新模型表作 derived data，第一版不寫回 native config 或改模型 metadata 檔。未知 setting/version 失敗有理由，template 和權重 fingerprint 變動會使查核狀態失效。

### M6：observer 先找派送差異

model_capabilities_mode=legacy/observe/enforce，初始 legacy。observe 計算新 profile 與真正 legacy request 比較但只送 legacy 一次；差異只存 redacted digest/field 名，不能記录完整 prompt 或 credentials。enforce 啟用前影響既有模型的差異須為零，或有明確規格變更／已更新驗收例。

## Risks / Trade-offs

- [遠端能力可能更新] → profile 來源/日期/runtime version，可未知；不把歷史 help 當永遠真理。
- [使用者自訂 model] → native default 可用，能力 unverified，安全值集合不擴張。
- [模型理論 cap 掩蓋 OOM] → ResourceProfile 保留實測硬界線與 variant 限制。
- [observer 改變 API 請求] → captured wire parity fixture，禁止雙送。
- [上下文／圖片工作重疊] → 只提供 capability/cap seam，fidelity/vision change 擁有轉換與計數。
- [假 UI 成功] → 真入口查實際 argv/HTTP payload、tokenizer identity，故意漏傳欄位必須測出失敗。

## Migration Plan

M1 profile 資料與 legacy parity → M2 observer 接完整派送鏈 → M3 UI catalog → M4 enforce canary。原 keys 及舊配置保存；停用時返回 baseline tables/resolver，不以當下新 profile 覆寫舊設定。新 profile 檔是獨立 versioned metadata，未知新版可忽略並顯示 legacy；backend native session、對話與權重不遷移。rollback.md 列出回退驗收。

## Open Questions

雲端 CLI models 可取得的精確 metadata 要在實作時核對本機程式版本；如果缺席保持 unknown，不阻止 profile schema／既有三後端相容工作。新版 variants 的 memory 上限另案驗收，不能沿用舊數值宣稱已支持。
