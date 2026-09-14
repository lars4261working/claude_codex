## Why

effort 選項已集中，但它們依後端而非實際模型決定；模型名稱、圖片能力、tokenizer、context 上限及權重版本預算仍分散。曾經發生 UI 選到新模型、engine 白名單漏傳版本，以及切換後留下舊預算的故障，能力表必須同時約束顯示與真正送出的請求。

## What Changes

- 建立模型／權重版本能力表，涵蓋 effort 顯示值與 wire mapping、thinking 條件、modalities、工具支援、tokenizer 與模型／機器預算來源。
- 一次解析出不可變的 ResolvedModelProfile，供 router、engine、backend、token counter、TUI 和 Web 共同使用。
- 區分模型理論 context 與本機已驗證的安全 request cap；保留 VARIANT_LIMIT_KEYS 整組重設、Flash-Next 的工具限制及測得的記憶體界線。
- 三種 rollout 模式 legacy/observe/enforce；未驗證的自訂模型仍可使用 native default，但不能被 UI 假稱已支援特定功能。
- 過去的設定 key 與 /effort 入口保留，不重寫使用者憑證、模型檔或 native CLI 設定。
- 以真實入口驗證 UI 選項、完整 backend options、CLI argv／HTTP payload 及 tokenizer identity 一致。

## Capabilities

### New Capabilities

- model-capability-profiles: 可追溯模型能力、effective request profile、共用 UI 與安全的模型切換。

### Modified Capabilities

無；既有 backend-effort change 與 fix-stale-variant-budgets 的要求作為相容性 gate，不在這次規劃代為封存。

## Impact

- 主要為 config.py、model_profiles.py、backends、engine、router、compact、tokens、controller、server 與 Web renderer。
- 不重做 improve-context-budget-fidelity 的 token 統一，也不納入 bound-qwen-vision-cost 的縮圖／digest；只定義兩者使用的能力與上限介面。
- schema 機制可獨立交付；上線前須使用評估入口，驗證三個既有 variant 設定切換與三個後端 effort 的實際映射。
- 來源依本機版本／模型 metadata 核對，不預設所有雲端模型支援同一組 effort。
