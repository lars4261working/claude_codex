# 字元 vs token：1.6 字元／token 這個假設差多少

日期：2026-09-14 · 對應 OpenSpec：`improve-context-budget-fidelity` task 4.1

`tokens.py` 的 `DEFAULT_CHARS_PER_TOKEN = 1.6` 是 tokenizer helper 出現之前的保守
估計。這次用**模型自己的 tokenizer**在真實素材上量了一次，確認它偏多少、往哪邊偏。

## 怎麼量的

只載 tokenizer，**不載 52 GB 權重**：

```sh
/Users/lars/Desktop/LLM類/mlx-vlm/bin/python \
  docs/benchmarks/context-budget-units-v1/measure_ratio.py /tmp/ratios.json
```

素材取自本專案（每類截到 60,000 字元）：

| case | 取樣檔案 |
|---|---|
| `cjk-prose` | `README.md`、`docs/USAGE.md`、`docs/ARCHITECTURE.md` |
| `code-python` | `ccb/agent/loop.py`、`ccb/chat/controller.py`、`ccb/agent/tools.py` |
| `mixed-code-with-cjk-comments` | `ccb/agent/budget.py`、`ccb/agent/tool_output.py`、`ccb/agent/limits.py` |

## 結果

| case | 字元 | 實際 tokens | 實際 字元/token | 1.6 假設會算成 | 偏差 |
|---|---:|---:|---:|---:|---:|
| CJK 散文 | 60,000 | 30,727 | **1.953** | 37,500 | 高估 22% |
| Python 程式碼 | 60,000 | 15,527 | **3.864** | 37,500 | **高估 142%** |
| 中文註解的程式碼 | 16,573 | 6,356 | **2.607** | 10,358 | 高估 63% |

**方向一致：1.6 一律高估 token 數**，而且差距不是常數——從 22% 到 142%，
跨了一個數量級的一半。這正是「固定比例對這個工作負載是個爛常數」的量化證據：
繁體中文散文、英文識別字與稠密程式碼三者離得很遠，用一個數字蓋過去，
省下的是一次 tokenizer 呼叫，付出的是使用者看到的百分比沒有意義。

## 對現有預算的意義

`qwen_history_chars = 240,000` 換算成真實 token：

| 內容型態 | 240K 字元 ≈ | 佔 262K context |
|---|---:|---:|
| 全中文散文（最壞情況） | 122,900 tokens | 47% |
| 中文註解的程式碼 | 92,100 tokens | 35% |
| 純程式碼 | 62,100 tokens | 24% |
| （1.6 假設以為的） | 150,000 tokens | 57% |

字元上限對程式碼對話**過度保守**：實際只用掉四分之一的 context，卻已經開始
從最舊的訊息往前丟。使用者因此白白損失了可用的歷史，而且沒有任何地方告訴他
這件事。這就是 `qwen_history_tokens` 存在的理由——設了它就以真實 token 計價，
沒設就完全維持既有行為。

## 對 R-C6 的結論

`openspec/specs/qwen-agent-context.md` R-C6（「不做 LLM 摘要式壓縮」）的理由是
「240K 字元的上限遠在 262K context 之下」。那句話成立，但它**暗含了 1 字元 ≈ 1
token**，比 1.6 假設更保守，等於用一個沒驗證過的數字支撐一個設計決定。

實測之後這個結論**更站得住**，不是更弱：最壞情況（全中文）也只到 47%，程式碼
對話只到 24%。R-C6 維持原判，理由從「估計」換成「量過」。

不變的是它的但書：改用 context 更小的模型時，這個結論要重新算，而現在重新算
只需要跑一次上面那個腳本。

## 沒做的事

- 沒有量 system prompt 與工具 schema 的佔用。那條路徑早就走精確計數
  （`count_chat_tokens` 會套 chat template），不靠這個比例。
- 沒有量含圖片的請求。圖片的 token 由 MLX-VLM 的 input-token endpoint 負責，
  與字元比例無關；那是 `bound-qwen-vision-cost` 的範圍。
- 沒有跨模型比較。這個比例綁定 Qwen3.8 的 tokenizer，換模型要重量。
