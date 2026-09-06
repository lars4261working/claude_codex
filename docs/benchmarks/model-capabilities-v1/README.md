# M2 模型能力驗收

日期：2026-09-06。全部使用 scripted 假 CLI／HTTP／tokenizer，真模型 trial 數為 0。

| 證據 | 驗證內容 |
|---|---|
| `observe-drill.json`、`enforce-drill.json` | 真正 bin/ccb 與 HTTP/SSE；五種 variant 的 wire、effort、完整預算、revision、Job 釋放；停服務後舊 S foundation 讀同一對話並派送。兩種模式各 7 項 check 全通過 |
| `observe-experiment.json`、`enforce-experiment.json` | 同一 E manifest／ScenarioResult／RunRecord 封套；既有 experiment-metrics 重新聚合通過 |
| `browser-limited.json`、`browser-unknown.json` | 真瀏覽器將 Codex 改為已宣告模型，選項縮為 default/low；未知模型保留安全值並標支援未驗證 |
| `browser-variants.json`、`browser-model-label.json` | 設定頁連續切換 Flash-Next、REAP、original；完整預算／工具限制重設，唯讀模型欄跟著目前權重顯示 |
| `browser-mobile.json`、`browser-mobile.png` | 375×812；切換 variant 並關閉設定後草稿為 DRAFT-KEEP，document width=viewport=375 |
| `browser-desktop.png` | 1280×800；實際 SSE 回答完成後的桌面 UI |
| `hashes.json` | 上述不可變證據的 SHA-256 |

全套：1285 tests，1281 passed、4 skipped，216.187 秒；log SHA-256
`d5ff4018225efb123bbf8b61a2d2c25e9af73fbe50a993009b7f02e1f157b13f`。
完整 log 保留於 sibling `claude_codex-backups/implementation-m2-suite-20260906.log`。
4 skips 需要未提供的 Pillow／Qwen-mflux 外部環境，不代表真生圖已驗證。

原生 baseline fixture 28 組 argv/resume 與 16 組 LM/VLM template wire 保留在
`tests/fixtures/model-profiles-v1.json`，新測試對 observe/enforce 分別核對原生 argv。
另外涵蓋中途設定修改、過期 metadata、FIFO/symlink 拒絕、runtime/template identity、
unsupported image 在載入前拒絕、CLI reject 不重試，以及 actual tokenizer subprocess。

報告保留試跑當時 M1 commit、dirty=true 與實際 production tree digest；後續提交只固定
同一份已驗證來源與證據，沒有改寫舊報告為 clean。每情境一次觀察不能推論 p95 或模型品質。

重跑須使用新 output 路徑，舊 checkout 建議從保存的 S foundation bundle 還原：

```sh
python3 -B -m tests.harness_models --mode enforce \
  --legacy-source /path/to/s-foundation-checkout \
  --output model-drill-002.json --experiment-output model-experiment-002.json
python3 -B scripts/evaluate_qwen_control_plane.py experiment-metrics model-experiment-002.json
```

操作及可用範圍見[模型能力文件](../../MODEL_CAPABILITIES.md)。
