"""ccb 測試套件（僅標準函式庫，unittest）。

執行全部：
    python3 -m unittest discover -s tests -v
或：
    python3 tests/run_all.py

原則：
- 絕不呼叫真實模型（claude -p / codex exec）；後端一律用 fake_backend
- 絕不碰使用者真實資料（~/.claude、~/.codex）；來源目錄一律 monkeypatch 到暫存目錄
"""
