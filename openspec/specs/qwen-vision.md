# 規格：讓本機 Qwen 看得了圖（`qwen_server` 與圖片附加）

---

## R-V1 · 看不了圖的是推論層，不是模型

Qwen3.8-27B 的權重**本來就是多模態的**：

```
architectures       = ['Qwen3_5ForConditionalGeneration']   ← 不是 ForCausalLM
vision_config       = { depth: 27, hidden_size: 1152, … }
image_token_id      = 248056
video_token_id      = 248057
language_model_only = False
```
資料夾裡還有 `preprocessor_config.json` 與 `video_preprocessor_config.json`，
模型卡的 `pipeline_tag` 是 `image-text-to-text`。

**mlx_lm 0.31.3 載入時把視覺塔整個丟掉**——`models/qwen3_5.py` 的 `sanitize()`：

```python
if key.startswith("vision_tower") or key.startswith("model.visual"):
    continue
```

然後只用 `text_config` 建 `TextModel`。它的 `server.py` 也完全沒有 `image_url`
的處理。所以常駐的那 50 幾 GB 裡根本沒有視覺塔。

> 文件曾經寫「本機 Qwen 是文字模型」——那是**錯的**，而且會讓人放棄一條走得通的路。
> 講能力邊界時要分清楚「模型不會」與「我們沒接」。

## R-V2 · `qwen_server`：兩個推論後端，一套設定

| | `mlx_lm` | `mlx_vlm`（預設） |
|---|---|---|
| 看圖 | ✗（視覺塔被丟掉） | ✓ |
| Python | `qwen_python` | `qwen_vlm_python` |
| 啟動 | `-m mlx_lm server` | `-m mlx_vlm.server` |
| 取樣旗標 | `--temp/--top-p/--top-k` | 沒有，一律逐次請求帶 |
| 思考開關 | `--chat-template-args` | `--enable-thinking` |
| 實測記憶體 | 約 54 GB | **51.4 GB**（含視覺塔，反而小一點） |

設定寫錯（例如 `"vllm"`）要退回 `mlx_lm`，不能讓工具層起不來。
**沒有這個鍵時也退回 `mlx_lm`**——舊專案的 `config.json` 不該因為升級就換掉推論層。

`mlx_vlm` 的 venv 需要額外裝 `jinja2`（它沒把它列為相依）。少了它每一次請求都回
HTTP 500 `apply_chat_template requires jinja2 to be installed`。

`mlx_vlm` 是**開機就把權重預載完**才開 `/health`（實測第一次請求 0 秒、第二次
0.4 秒），所以 `qwen_start_timeout` 要比 mlx_lm 寬（預設調到 600 秒）。

## R-V3 · 兩個會安靜壞掉的協定差異

**A. 思考開關的位置**：mlx_lm 吃 `chat_template_kwargs`，mlx_vlm 吃頂層的
`enable_thinking` / `reasoning_effort`。而 mlx_vlm 的請求模型是
`extra="allow"`（`server/schemas.py`）——送 `chat_template_kwargs`
**不會報錯，只會被安靜忽略**。於是「關閉思考」失效、每次呼叫都在想事情，
而且沒有任何錯誤訊息。`client.to_vlm_sampling()` 負責翻譯。

**B. `model` 欄位的意思**：
- mlx_lm：`"default_model"` 對應它啟動時載入的權重
- mlx_vlm：**它就是拿這個欄位去載模型**，要送真正的本機路徑

送錯得到 HTTP 400 加一句
`Repository Not Found for url: …/api/models/default_model/revision/main`——
它跑去 Hugging Face 找一個叫 `default_model` 的 repo 了。

## R-V4 · 圖片路徑用「掃」的，不是「切詞」的

**中文句子沒有空白**：`看看'/a/cat.png'，還有…` 會整段黏成一個 token，
末尾修標點怎麼修都修不乾淨。所以 `find_message_images()` 直接掃
「以圖片副檔名結尾的路徑」，遇到空白、引號或中文標點就停。

- 要求至少一個 `/`：拖進終端機的一定是絕對路徑；句子裡的「logo.png」多半只是在講事情
- 允許 `\ `（拖曳會把空白跳脫）
- **只收真的存在的檔案**：不存在就不是要看的圖，送過去只會讓推論層拋例外
- 一則訊息最多附 4 張

這條規則的前提是 R-U19（`/` 開頭的訊息要送得到後端）——不然使用者連把路徑貼進來
都會被當成打錯的指令。

## R-V5 · 路徑直送，不轉 base64

`mlx_vlm.utils.load_image()` 收得下本機路徑、`data:` URI 與 http(s)。
server 跟 ccb 在同一台機器上，沒有必要把幾 MB 的 base64 塞進每一次請求。
（兩種都實測可用，選路徑。）

看圖的訊息 `content` 會變成 parts 陣列，所以**凡是拿內容當字串用的地方**
（估算長度、抓這回合的問題）都要走 `client.content_text()`——
`len(list)` 回的是元素個數，不是字數。

## R-V6 · 附了圖卻看不了，要講清楚為什麼

後端是 `mlx_lm` 而訊息裡有圖時，活動列要明說「這個後端不載視覺塔、看不了圖，
把 `qwen_server` 設成 `mlx_vlm` 才行」，並且**不要把圖送出去**。

不講的話模型會照著檔名瞎掰一張它沒看過的圖，而使用者完全不知道發生了什麼事。

## R-V6b · 健康檢查不可以寫死某一家的字串

| 後端 | `/health` 回應 |
|---|---|
| mlx_lm | `{"status":"ok"}` |
| mlx_vlm | `{"status":"healthy","loaded_model":…,"loaded_tool_parser":"qwen3_coder",…}` |

`_qwen_health()` 解析 `status` 欄位，接受 `ok` 與 `healthy`。
**不能只看 HTTP 200**（那個埠上可能是別的東西在回話），也不能寫死一家的字串。

> **這個坑當場踩了。** 原本的判斷是 `b'"ok"' in body`。換成 mlx_vlm 之後它永遠不成立，
> 於是 ccb 卡在啟動握手的輪詢裡，**一次對話請求都沒送出去**——畫面停在「回覆中…」，
> 使用者看到的是「模型卡死了」，實際上模型從頭到尾閒著（CPU 0.7%），
> server log 裡整齊排列著幾百行 `GET /health 200 OK`。
>
> 教訓：驗協定要驗**每一個**進入點。前一次只驗了 `/v1/chat/completions`，
> 沒驗啟動握手，所以七項全通卻還是不能用。

## R-V6c · ccb 自己印出來的圖片路徑，自己要認得

圖片行印的是 `🖼 圖片：<對話 id>/<檔名>.png`——**使用者會直接把那一段複製到下一則
訊息裡**（實際發生過：「…的字樣和風格在：01c6a4df15fe/ccb-….png 這張照片上嗎」）。
那是相對於 `images_dir` 的路徑，當成一般路徑找一定找不到。

`find_message_images(text, images_dir=…)` 額外認一種樣式：
`<十六進位 id>/<檔名>.<副檔名>`，相對於圖片目錄解析。

**刻意收緊到這個樣式**，不放寬成一般的相對路徑——那會讓句子裡任何帶斜線的字串
都變成候選。沒有 `images_dir` 時它就只是一段字，不亂猜。

不修的話模型會拿到一個解不開的路徑，然後開始用 `run_bash` 到處 `find`——
浪費好幾輪，還可能空手而回。

## R-V6d · 「有圖」那條分支一定要有測試真的走過

```python
if images and flavor == "mlx_vlm":     # ← images 是空的就短路，右邊永遠不求值
```

所有既有測試的訊息**都沒有真的圖片路徑**，所以 `images` 一直是空的，
`flavor` 那一半從來沒被求值——`flavor` 忘了定義也照樣全綠。
使用者一貼圖片路徑就 `UnboundLocalError`：訊息存進了對話，助理訊息一則都沒有，
畫面上什麼都沒發生。

> 這個洞當場踩了。教訓有兩層：
> 1. **短路運算會藏住 bug**，`and` 右邊要有測試真的走到。
> 2. 圖片相關的測試不能只測 `find_message_images()` 這種純函式，
>    要有一條**從 `QwenBackend.run()` 走完整條路**的測試，
>    訊息裡放一個真的存在的圖片檔。

## R-V6e · 追問不該把圖收走

歷史重播只帶文字（`str(item["content"])`），所以使用者貼圖問一次之後，
只要接著打「繼續」「再改一下」，模型手上就只剩一個檔案路徑。

> **實際發生過。** 追問一句「繼續」之後，模型看不到圖，只好用 `run_bash` 去
> `file` / `ls` / 用 PIL 讀像素猜圖上有什麼——**12 輪全花在這上面**，撞上輪數
> 上限，最後吐半截工具語法（R-H23）。使用者看到的是「又壞掉了」。

**這一則沒帶圖時**，把「最近一則帶圖的歷史訊息」的圖重新附上，並在活動列說一聲
（使用者要知道那張圖還在場上）。

兩個限制都是刻意的：

- **只補最近一則**：每則都補會讓同一張圖被重送很多次，prefill 很貴
- **只在這一則沒帶圖時補**：這一則自己帶了圖，就是使用者換了要談的東西

推論後端是 `mlx_lm` 時完全不補——它看不了圖，補了只是浪費。

**2026-09-14 擴充**：補圖這件事本身沒變，但多了一條更便宜的路。第一次看圖那一輪
結束後會記下一段有界描述；之後的追問若不需要真圖（沒問細節、位置、顏色、圖上
文字，也沒說「再看一次」），就改附那段描述，並在活動列明講這一輪是看著描述作答。
產生描述的那一回合**自己不用它**——手上有真圖卻用投影回答，是平白把品質換掉。
`qwen_vision_digest=false` 可完全恢復本節原本的行為。

## R-V7 · 真權重驗證紀錄（2026-08-23）

mlx-vlm 0.6.15 + Qwen3.8-27B，直接打 HTTP 進入點（不驗中間層）：

| 測項 | 結果 |
|---|---|
| 純文字、`enable_thinking=false` | ✓ `finish=stop`，usage 正常 |
| 思考模式 + `reasoning_effort=low` | ✓ `reasoning` 欄位有內容（簡體，符合舊紀錄） |
| 工具呼叫 | ✓ `finish=tool_calls`，`arguments` 是 **JSON 字串**（同 mlx_lm） |
| 工具結果回填（`arguments` 送字串） | ✓ 200，模型接著把檔案內容講出來 |
| 看圖（`image_url` = 本機路徑） | ✓「這張圖裡有一隻橘色的貓。」 |
| 看圖（`image_url` = data URI） | ✓「這張圖是一隻橘色的貓。」 |
| 送 mlx_lm 的 `chat_template_kwargs` | 不報錯（`extra="allow"`）——所以要靠 R-V3 翻譯 |

**最要緊的一項是工具結果回填**：`arguments` 的型別是這個專案燒過一次的地方
（R-H5），兩個後端在這裡的行為一致，所以換過去不必改回填格式。


## R-V8 · 與 capability spec 的對照（2026-09-14）

這份文件保留的是**為什麼**：踩過的坑、實測數字、兩個推論後端的協定差異。
可驗收的行為條款放在 capability spec `qwen-vision`，兩邊不要各寫一套。

| 本文 | capability spec 的 requirement | 關係 |
|---|---|---|
| R-V1、R-V2、R-V6 | Backend-honest image handling | 同一件事，spec 是可測版本 |
| R-V4 | Image discovery in unspaced text | 同上 |
| R-V6e | Follow-up image continuity | spec 把「補圖」寫成可驗收條款 |
| （新增） | Bounded image preprocessing | 送圖前先把長邊壓到上限 |
| （新增） | Recorded vision digest | 追問改用記錄描述，省掉重複的視覺 prefill |

R-V3、R-V5、R-V7 沒有對應條款：它們是協定細節與真權重紀錄，屬於「為什麼這樣做」，
不是外部可觀察的行為。

視覺 token 成本的實測（用模型自己的 `smart_resize`，未載入權重）：
手機照片 4032×3024 要 11,844 個視覺 token，壓到長邊 1536 剩 1,728（**-85.4%**）；
2880×1800 省 71.4%；1920×1080 省 36.5%；1280×800 以下原樣通過。
這組數字是預設上限 1536 的唯一理由。
