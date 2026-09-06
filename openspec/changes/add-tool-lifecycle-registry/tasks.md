## 1. T1 前置與相容基線

- [ ] 1.1 確認 J 的 owner/cancellation/CleanupReport 契約已落地與 E schema gate 可用，盤點現有 ToolSpec public imports、工具順序與 dynamic MCP 來源。（T1/T7）
- [ ] 1.2 保存目前 parent/worker tool schema、Qwen string schema/parser、allowlist 與 execute 回傳語意的固定 fixtures。（T2/T4/T7）
- [ ] 1.3 新增 ToolRegistry、Registration、immutable Snapshot 與 source generation；名稱碰撞明確失敗，registration identity 可追溯。（T1）
- [ ] 1.4 維持 tools.py 作相容 facade，先搬 shell/tests family 到內部工具模組；驗證 imports/schema digest/結果不變。（T7）
- [ ] 1.5 依 family 搬移 image 及其餘靜態 handlers，逐 family 回歸，避免一次改動主迴圈與所有工具。（T7）

## 2. 權限與生命周期管線

- [ ] 2.1 實作 discovered/shown/executable 集合分離；真正執行仍受 per-turn allowlist、worker 縮限及核心 permission gate 約束。（T2）
- [ ] 2.2 建立凍結 call context、參數驗證與不可覆寫的核心 policy 前段，保留 handler 內部既有 confirmation/permission 檢查。（T3）
- [ ] 2.3 新增 trusted pre hooks，只允許 deny/abstain，不得改 name/args/authority；執行前再檢查 stop 和來源撤銷。（T3）
- [ ] 2.4 建立 canonical outcome 與既有 tuple 相容 adapter；保留 tool handler error、test nonzero、partial/truncated/evidence 的不同語意。（T4）
- [ ] 2.5 新增 post diagnostics hooks，不得改寫 canonical success/exit/evidence；失敗或逾時只增加明確 hook diagnostics。（T4/T6）
- [ ] 2.6 接 Job call scope、idempotent cancel 和逆序 cleanup；registration disposal 先停止新 call 再等待持有者釋放。（T5）

## 3. 來源、撤銷與 hook 失敗

- [ ] 3.1 讓動態 MCP source 以 metadata 註冊與撤銷，不自動取得比現有工具更大的權限；snapshot/call leases 明確。（T1/T2）
- [ ] 3.2 驗證來源在 snapshot 後撤銷：新 call 拒絕、既有 call 依政策完成或取消，handler 不被提前卸載。（T1/T5）
- [ ] 3.3 限定本輪為隨產品出貨、同步且非阻塞的 Python hooks；不自動 import workspace code，不開放 shell hooks 或 marketplace。（T6）
- [ ] 3.4 測 pre deny 後 allow、改參數、重入、post 偽造成功和 evidence；所有越權／改寫嘗試須拒絕。（T3/T4）
- [ ] 3.5 測 hook exception、卡住 callback 與 cleanup failure；不能聲稱 Python thread 已被 time budget 強制殺掉，Job 保持正確資源狀態。（T5/T6）
- [ ] 3.6 測 duplicate cancel/dispose、多 owner 同名 source、worker 與 parent 權限交錯，確保不跨 scope。（T1/T2/T5）

## 4. Observer、回退與交付

- [ ] 4.1 接 legacy/observe/enforce 的每回合 snapshot；驗證對應 J enforce 依賴、非法組合 pre-admission 拒絕；observer 比較決策但 handler 只執行一次。（T7）
- [ ] 4.2 以 E 真入口確認工具不可見/未啟用時執行被拒、合法行為與 Qwen parser 一致，schema 變化須有明確核准規格。（T2/T7）
- [ ] 4.3 演練 registration drain 後退回 facade/legacy registry，驗證 J 的 active resources 不被 provider 卸載遺留。（T5/T7）
- [ ] 4.4 更新工具擴充指南與 lifecycle 範例，說明固定 gate、hook 能力邊界、錯誤語意及未開放的第三方執行。
- [ ] 4.5 執行工具/schema/worker/MCP 對應測試、既有全套與 openspec strict validation，保存 T1/T2 分段 checkpoint。
