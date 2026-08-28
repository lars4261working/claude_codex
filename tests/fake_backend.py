"""測試用假後端：實作與真 adapter 相同的介面，但不啟動任何 CLI。

用法（server 測試）：
    import ccb.chat.engine as engine_mod
    engine_mod.BACKEND_CLASSES = {"claude": make_fake(...), "codex": make_fake(...)}
"""

from __future__ import annotations

import threading
import time


def make_fake(reply: str = "假回覆", delay: float = 0.0, ok: bool = True,
              error: str | None = None, resume_failed: bool = False,
              session_id: str = "fake-session-1",
              activities: list[str] | None = None,
              deltas: list[str] | None = None,
              images: list[str] | None = None,
              events: list[tuple[str, object]] | None = None,
              usage: dict | None = None,
              rate_limit: dict | None = None,
              completion: dict | None = None,
              metadata: dict | None = None,
              raise_exc: bool = False):
    """回傳一個 FakeBackend 類別（server 期望的是類別，不是實例）。

    images：絕對路徑清單，會透過 on_event("image", path) 送出並放進結果，
    模擬 codex 生圖後端（server 會把它們複製進 chat/images/ 並服務）。
    """

    class FakeBackend:
        name = "fake"
        # 讓測試可以觀察最近一次呼叫的參數
        last_call: dict = {}

        def __init__(self):
            self._stop = threading.Event()

        def stop(self):
            self._stop.set()

        def run(self, prompt, model, session_id_in, cwd, options, on_event):
            FakeBackend.last_call = {
                "prompt": prompt, "model": model, "session_id": session_id_in,
                "cwd": str(cwd), "options": dict(options),
            }
            if raise_exc:
                raise RuntimeError("假後端故意炸掉")
            for chunk in (deltas if deltas is not None else [reply]):
                if self._stop.wait(timeout=delay):
                    return {"text": "", "session_id": session_id_in, "ok": False,
                            "error": "已由使用者停止", "activities": [],
                            "resume_failed": False, "images": []}
                on_event("delta", chunk)
            for note in (activities or []):
                on_event("activity", note)
            for kind, payload in (events or []):
                on_event(kind, payload)
            for img in (images or []):
                on_event("image", img)
            result = {
                "text": "\n\n".join(deltas) if deltas is not None else reply,
                "session_id": session_id, "ok": ok, "error": error,
                "activities": activities or [], "resume_failed": resume_failed,
                "images": images or [], "usage": usage or {},
                "rate_limit": rate_limit or {},
                "completion": completion or {},
            }
            result.update(metadata or {})
            return result

    return FakeBackend
