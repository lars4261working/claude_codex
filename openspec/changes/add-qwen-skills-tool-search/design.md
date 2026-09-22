## Context

三個後端裡只有 Qwen 的 harness 在 ccb 自己裡，所以只有它的能力邊界是我們能決定的。
目前它的工具是這樣到模型手上的：

```
TOOLS / PARENT_TOOLS          全域靜態定義
  └─ available_tools()        依 workspace 權限過濾        → discovered
      └─ select_tools_for_task()  regex 判意圖，挑靜態包    → shown_to_model
          └─ ctx.allowed_tools    凍結成本回合的硬 allowlist → allowed_to_execute
              └─ execute()        只認最後這個集合
```

三個集合**已經分開了**，`tool-lifecycle-registry` 的 T2 也已經把它寫成可驗收條款。
這個 change 不動這條鏈，是在它旁邊加兩個東西。

已經踩過的兩個坑決定了這裡的取向：

* **MCP 那次學到的**：工具「可被發現」跟「這一輪獲准執行」必須是兩件事。MCP 工具
  只活在當回合的 discovery snapshot 裡，不進全域 registry——名字在上一輪有效，不代表
  這一輪還能執行。Skill 與 ToolSearch 沿用同一條線。
* **意圖不明就給全部**：`select_tools_for_task()` 刻意保守，因為猜錯工具包的代價
  （模型少一個工具、繞好幾輪）比多送 schema 貴。這個判斷沒有被推翻，所以 ToolSearch
  不會自動取代它。

## Goals / Non-Goals

**Goals：**

- Skill 成為 registry 裡一種**有來源、可追蹤、可撤銷**的能力，而不是散在提示詞裡的字串。
- 模型能按需取得 schema，讓工具數量成長時 context 成本不必線性跟著漲。
- 「可被發現」「這一輪看得到」「獲准執行」三件事在 Skill 與 ToolSearch 之後**仍然分開**。

**Non-Goals：**

- **不做 Skill marketplace、不下載、不執行 Skill 裡的程式碼。** Skill 是指令文字。
- 不取代 `select_tools_for_task()` 的預設行為。沒有 benchmark 就不換預設（M2.8）。
- 不做 Claude／Codex 的 skill 互通。它們的 skill 由它們自己的 CLI 執行，ccb 只負責
  不要把那份選單誤標成 Qwen 能跑。
- 不碰 `execute()` 的授權判斷。這個 change 一行都不該改到那裡。

## Decisions

### Skill 是指令文字，不是能力

被選中的 Skill 會把它的指令讀進這一輪的提示詞。它**能**改變模型讀到什麼、怎麼做事；
它**不能**改變 workspace 邊界、網路政策、權限等級或確認要求。

這條線要畫死的理由很直接：Skill 來自檔案系統，而檔案可能是使用者從別處抄來的。
共通工程契約已經寫明「模型文字不是設定」——Skill 文字同樣不是。實作上這表示 Skill
內容只會進到 prompt 組裝，**不會**流進任何決定 argv、權限或路徑的地方。

`SKILL.md` 的 frontmatter 用標準函式庫剖析（不引入 YAML 套件，維持零相依），
而且只認得白名單欄位：`name`、`description`。認不得的欄位忽略而不是報錯——
未來的欄位不該讓舊版 ccb 讀不了別人的 Skill。

### 按需取得 schema，但搜尋範圍不放寬

`tool_search` 回傳的候選**只來自這一輪已經 permission-filtered 的集合**。它做的是
「這 20 個裡哪幾個跟你的問題有關」，不是「去找更多工具」。選中之後注入的是那幾個
工具的完整 schema，而 `allowed_to_execute` 從回合一開始就凍結了，搜不搜都一樣。

所以最壞情況是：模型搜了一輪、選錯了、多花一次來回。它拿不到任何原本不該有的東西。

### 兩個都預設關閉

`qwen_skills` 與 `qwen_tool_search` 預設 `false`。

ToolSearch 的理由是 M2.8 寫死的：要用固定 benchmark 證明它在選對工具率、完成率、
schema tokens、模型輪數與 latency 上真的比現有 regex pack 好，沒有改善就不可取代預設。
那個 benchmark 要真模型，這個 change 不跑（跟 10.6 同樣的處理）。

Skill 預設關閉的理由不同：它會把檔案系統上的文字讀進提示詞，開關該由使用者按。
MCP connector 當初也是這樣處理的。

### 同名不得靜默覆蓋

registry 現在沒有明確的 collision policy。Skill 與 ToolSearch 之後會有更多來源
（之後還有 LSP、plugin），同名一定會發生。政策定為：**先登記的贏，後來的被拒絕並
記下 unavailable reason**，而不是後者覆蓋前者。

理由是可預測性。覆蓋的話，「哪個 Skill 生效」會取決於掃描順序，而掃描順序取決於
檔案系統——那是使用者最不可能想到要去查的地方。

## Risks / Trade-offs

- **Skill 指令品質不受控。** 一個寫得差的 Skill 會讓模型變笨。緩解：Skill 是 opt-in、
  列得出來源、可個別停用；而且它只改變指令，不改變邊界，所以最壞是答得差，不是做錯事。
- **ToolSearch 多一次來回。** 對本機 27B 來說一次來回是實打實的延遲。這正是它要 benchmark
  才能變預設的原因。
- **Skill root 在專案內時會進版控。** `.qwen/skills` 會被 git 看到，這是刻意的——
  團隊共用的 Skill 應該跟著專案走。使用者層級的 `~/.qwen/skills` 則不會。
- **frontmatter 自己剖析。** 不引入 YAML 套件的代價是只支援簡單的 `key: value`。
  複雜結構不支援，而且要明講不支援，不要假裝讀懂了。

## Migration Plan

沒有資料遷移。兩個功能預設關閉，關著的時候現有行為**逐位元組不變**——這一點要有測試
鎖住，而不是靠讀程式碼相信。開啟後既有的 `qwen_tool_names` 明確 allowlist 仍然優先。

## Open Questions

- Skill 要不要支援「這個 Skill 需要哪些工具」的宣告？傾向要，但那等於讓 Skill 影響
  `shown_to_model`，需要先想清楚它會不會變成一條繞過工具包判斷的路。延後到有實際
  Skill 可以看再決定。
- ToolSearch 選中後，schema 要注入到**下一輪**還是**當輪重送**？當輪重送比較省來回，
  但會讓同一輪的 schema 集合中途改變，跟 immutable request snapshot 的取向衝突。
  傾向下一輪，但要量過延遲差異才算數。
