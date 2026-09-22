## 1. Skill 發現與驗證（M2.3）

- [x] 1.1 新增 `ccb/agent/skills.py`：從設定的 user／project root 掃出 `SKILL.md`，
  回傳帶來源的有界清單；任何一個 root 讀不到都不可以讓回合失敗。
- [x] 1.2 用標準函式庫剖析 frontmatter，只認 `name` 與 `description` 白名單欄位；
  認不得的欄位忽略而非報錯（舊版 ccb 不該讀不了別人的 Skill）。
- [x] 1.3 驗證路徑、symlink 解析結果、檔案大小與目錄深度；失敗一律跳過並記下原因，
  絕不半載入。
- [x] 1.4 加設定 `qwen_skills`（預設 false）與 `qwen_skill_roots`，並納入設定面板白名單。
- [x] 1.5 測試：有效 Skill、symlink 逃逸、超大檔、壞 frontmatter、root 不存在、
  關閉時完全不掃。

## 2. Skill 載入與遵循（M2.4）

- [ ] 2.1 選中的 Skill 完整讀入指令並接進提示詞組裝；reference 只在指令顯式引用時讀。
- [ ] 2.2 Skill 內容**只**流向 prompt 組裝——加測試證明它到不了 argv、權限、路徑邊界
  或確認政策的任何一條路徑。
- [ ] 2.3 reference 讀不到時，Skill 仍然生效並回報缺了什麼，不靜默丟掉。
- [ ] 2.4 測試：選中前後「獲准執行的工具集合」逐項相同；Skill 文字要求更大權限時
  邊界不動。

## 3. ToolSearch（M2.5）

- [ ] 3.1 新增 `ccb/agent/tool_search.py` 與 `tool_search` meta-tool：候選只來自這一輪
  已經 permission-filtered 的集合。
- [ ] 3.2 回傳有界的名稱／描述／來源／schema 摘要；結果數與單筆大小都有上限，
  超過要明講省略。
- [ ] 3.3 選中後才注入完整 schema；沒有命中時回空集合並附上「這一輪總共有幾個工具」，
  讓模型能退回而不是以為自己沒工具。
- [ ] 3.4 加設定 `qwen_tool_search`（預設 false），並確認明確 allowlist 仍然優先。
- [ ] 3.5 測試：權限擋掉的工具搜不到也執行不了、猜名字仍被 allowlist 拒絕、
  結果有界、空結果的退路、關閉時選擇路徑逐位元組不變。

## 4. Registry collision 與可用性（M2.6）

- [ ] 4.1 在 `tool_registry.py` 加 deterministic collision policy：**先登記的贏**，
  後來的被拒絕並記下 unavailable reason；同名不得靜默覆蓋。
- [ ] 4.2 unavailable reason 可被列出，讓使用者查得到「為什麼這個能力沒出現」。
- [ ] 4.3 測試：同名衝突的結果不隨掃描順序改變；撤銷來源後該來源的能力立刻不可用。

## 5. 介面（M2.7）

- [ ] 5.1 TUI／Web 列出 Qwen 自己的 Skill：名稱、來源 root、目前可不可用。
- [ ] 5.2 明確區分「Claude／Codex 的 skill」與「Qwen 能執行的 Skill」，
  不要把前者的選單誤標成後者。
- [ ] 5.3 測試：關閉時列表為空且不誤導；其他後端的 skill 不會出現在 Qwen 的清單裡。

## 6. 驗證

- [ ] 6.1 加新測項到 `docs/測試清單.md`。
- [ ] 6.2 更新 `docs/QWEN38_CCB_FEATURES.md` 與 `docs/USAGE.md` 的設定說明與邊界。
- [ ] 6.3 在 `docs/QWEN_AGENT_PLATFORM_TODO.md` 勾掉本 change 真正完成的 M2 子項，
  未完成的不勾。
- [ ] 6.4 `openspec validate --strict`、focused 測試、完整零模型回歸；記錄數量、skip、
  耗時並提交。
- [ ] 6.5 **需要真模型，本 change 不做（M2.8）**：用固定 benchmark 比較 regex pack 與
  ToolSearch 的選對工具率、完成率、schema tokens、模型輪數與 latency。沒有改善就
  不可取代現有預設——這正是 `qwen_tool_search` 預設關閉的理由。
