# ccb / deepseek-harness 真模型比較

`tests.harness_live` 使用真正的 `bin/ccb chat + HTTP/SSE` 與 upstream
`dsh --profile headless --patch`，將結果轉入既有 ExperimentManifest、
ScenarioResult、RunRecord 與 experiment-metrics。沒有另寫一個代理迴圈替代產品。
外部框架固定在 `d347e703908d0406b7a7ef80e3a0e594d86b2215`；adapter 缺席不影響
原有 replay、ablation、matrix 或 scripted entrypoints。

## 準備

先在獨立 checkout 安裝該 revision 的依賴並執行官方 host build：

```sh
git clone https://github.com/deepseek-ai/deepseek-harness /path/to/dsh
git -C /path/to/dsh checkout --detach d347e703908d0406b7a7ef80e3a0e594d86b2215
cd /path/to/dsh
pnpm install --frozen-lockfile
pnpm run build:lib:host
```

如果依照本次安裝紀錄使用 `--ignore-scripts`，須另外明確執行 fs-ext 的
`node-gyp configure build` 與 node-pty 的 install script；`--help` 成功不足以
證明這些原生模組與 typert 產生檔已備齊。此 adapter 的 tsx loader 固定使用
外部 checkout 的 tsconfig，不靠目前測試目錄碰巧解析成功。

每次 trial 使用全新的工作區、DSH_HOME、設定、port、conversation/session 與日誌。
模型 credential 是只供本機 endpoint 使用的 fixture 值。它不讀取使用者的雲端金鑰，
也停用 dsh 遙測、LLM title、Web、subagent/workflow/ralph 與 ccb 的額外 worker 功能。
兩套產品原有的主要提示與工具 schema 都保留，權限固定 workspace-write。

先執行零模型協定檢查：

```sh
python3 -B -m tests.harness_live --mode scripted \
  --dsh /path/to/dsh --model /tmp/protocol-model \
  --connection podman-machine-default-root --output /tmp/new-protocol-run
```

四種協定是文字、實際 tool-call/result 與讀檔驗收、HTTP error、取消。
八個樣本均標 `scripted`。它們可以證明 adapter 正常，不能計為模型成績。

## 執行真模型

啟動自己管理的既有 MLX-VLM 服務，明確指定模型與 loopback endpoint。
不要占用其他服務的 port。本次使用專案的 `ccb/chat/vlm_launcher.py`、
Qwen3.8-27B、`--max-tokens 1024 --max-num-seqs 1`；正常結束後關閉自己的服務。
runner 本身不下載模型、不啟動其他模型、不連付費 API。

```sh
python3 -B -m tests.harness_live --mode live \
  --dsh /path/to/dsh --model /path/to/existing/model \
  --endpoint http://127.0.0.1:PORT \
  --connection podman-machine-default-root \
  --repetitions 2 --trial-seconds 180 --wall-seconds 1800 \
  --output /path/to/new-evidence-directory
```

六種 fixture 是讀檔、單檔修改、跨檔修改、測試修復、CSV 彙總 JSON、shell
產出檔案。兩輪交錯交換框架先後順序，共 24 次。每次至多 10 次生成請求，
每次請求上限 1024 output tokens、1 MiB request、2 MiB response；trial 與 batch
另有牆鐘上限。新版 runner 只在剩餘時間足夠完整 trial 時才啟動下一次，並保存尾端未執行格。超時、runner 失敗與未執行都保留，不能當成成功或從分母刪掉。

共同 MLX bridge 只設定 `temperature=0`、`top_p=1`、`enable_thinking=false` 與
`max_tokens=1024`，並記下轉換前後 request。Live response 原始 SSE bytes 不改寫。
模型 ID 不同即拒絕。沒有指定 seed；使用量來自每次已完成請求最後一筆 SSE usage；任一次缺值／中斷時，整個 trial 的總量維持 null，不把部分用量當總量。
API 費用為零，沒有估算電力與硬體成本。

ccb 使用本次 Podman/Linux ABI 隔離，dsh 使用 native macOS Seatbelt。兩者的
工具名稱、schema、prompt 長度與 shell 實作不同，因此 `comparable()` 明示 policy
不完全匹配。這是這兩個產品設定的觀察比較，不能當成只改了代理主迴圈的受控實驗。
額外的共同工具／完全相同 sandbox 實驗須另訂設定，不能把目前結果偷偷併入。

## 驗收、證據與重播

oracle 在代理工作區外持有 expectation，重新讀檔、解析 JSON、確認未要求的檔案
未變，以及用獨立 Python assertions 驗證修復的程式。測試檔內容也有保留檢查；
模型說「完成」而檔案不符合時仍失敗。成果驗證時間不算進產品完成耗時。

`wire.json` 保留 request、實際 forwarded parameters、SSE、usage；`product.json`、
`checks.json`、ccb Job/SSE 或 dsh session log 保留工具與完成證據。分享用的
`report.json` 使用既有封套與雜湊，raw evidence 留在本機備份。

TTFT 是第一個模型請求到第一筆可見 content/tool-call delta 的時間；工具呼叫
可能直到 parser 湊齊參數才輸出，並非 GPU 第一個 decode token。`total_ms` 包含
產品啟動、所有模型／工具步驟與退出。每種情境每套只有兩個樣本，不報 p95，
也不據此宣稱一般性的框架優劣。

重播同一個已保存的 trial，需指定相同 case/adapter，僅跑一輪：

```sh
python3 -B -m tests.harness_live --mode replay \
  --dsh /path/to/dsh --model /path/to/existing/model \
  --recording /path/to/live-run/read-1-ccb \
  --cases read --adapters ccb --repetitions 1 \
  --connection podman-machine-default-root --output /tmp/new-replay

python3 -B scripts/evaluate_qwen_control_plane.py experiment-metrics /path/to/run/report.json
```

重播綁定錄製的 adapter/task，驗證 user-message 序列並重綁 fixture workspace 路徑。
比對時僅忽略 host 產生的 trace_id、turn_id、trajectory_digest 與 seconds_left；
任務、權限、階段、工具計數及剩餘迭代數仍須相符。嵌套 JSON 工具參數也會重綁路徑。
它不連真模型，標 `replay` 且 model_trials=0。原始錄製不可覆寫，新 trial 的
metadata 與 response digest 保留來源。正式成果與限制見
[2026-09-07 結果](benchmarks/harness-live-v1/README.md)。
