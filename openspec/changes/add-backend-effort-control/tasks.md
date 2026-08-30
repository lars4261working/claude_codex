## 1. 合法值的單一來源

- [x] 1.1 `config.py` 新增 `CLAUDE_EFFORTS`／`CODEX_EFFORTS`／`QWEN_EFFORTS` 與
      `effort_value()`／`effort_options()`，並在註解寫清楚每個值的來源（CLI 旗標、
      API enum、chat template）。
- [x] 1.2 `DEFAULTS` 新增 `claude_effort` 與 `codex_effort`，預設空字串。

## 2. 後端指令組裝

- [x] 2.1 `ClaudeBackend.run()` 在有值時加 `--effort <level>`。
- [x] 2.2 `CodexBackend.run()` 在有值時加 `-c model_reasoning_effort="<level>"`，且
      一定在 `resume` 子指令之前（clap 的父層旗標規則）。
- [x] 2.3 兩邊都先過白名單；不在白名單內就當作沒設定。

## 3. 三邊的介面

- [x] 3.1 `controller._SETTINGS`／`_VALUE_LABEL` 新增兩列並把 Qwen 那列改名。
- [x] 3.2 `controller._process()` 把兩個值放進 turn options。
- [x] 3.3 新增 `/effort` 指令（無參數列出三個後端；有參數改目前後端）。
- [x] 3.4 啟動畫面 claude／codex 模式顯示目前強度。
- [x] 3.5 `server._ENUMS` 加兩個 key；強度在 `ChatServer.send()` 補上（不是 HTTP
      handler，這樣每個入口都會經過），網頁設定面板加兩個下拉。
- [x] 3.6 `launcher.launch()`：`ccb claude` / `ccb codex` 原生切換流帶同一份設定。

## 4. 測試與文件

- [x] 4.1 `tests/test_effort.py`：有值時 argv 帶旗標、空值時不帶、白名單外的值
      不帶、codex 的 `-c` 落在 `resume` 之前。
- [x] 4.2 同檔：設定浮層列得出三列、循環一輪會回到「不指定」、
      `/effort` 的三種用法。
- [x] 4.3 同檔：設定 API 收合法值、拒絕非法值。
- [x] 4.4 `README.md` 設定表、`docs/測試清單.md` 補上對應項目。

## 5. 真機確認

- [x] 5.1 `claude -p --effort high --model haiku` 可以正常回覆（`--effort` 與 `-p` 相容）。
- [x] 5.2 `codex exec -c model_reasoning_effort="bogus"` 回 400 並列出支援值，確認
      錯值不會被靜默忽略。
- [x] 5.3 讀 Qwen3.8-27B 的 `chat_template.jinja`，確認只有 xhigh／medium／low。
