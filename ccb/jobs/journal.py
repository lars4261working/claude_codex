"""Single-writer, bounded atomic lifecycle snapshots (no execution payloads)."""

from __future__ import annotations

import json
import os
import queue
import threading
import tempfile
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Receipt:
    done: threading.Event = field(default_factory=threading.Event)
    error: bool = False


class Journal:
    def __init__(self, directory: Path, runtime: str):
        self.path = Path(directory) / (runtime + ".json")
        self._queue = queue.Queue(maxsize=256)
        self.failed = False
        self._closed = False
        self._writer = threading.Thread(target=self._run,
                                        name="ccb-job-journal", daemon=True)
        self._writer.start()

    def enqueue(self, payload: dict) -> Receipt:
        # Called under the state lock: only in-memory queue operations here.
        receipt = Receipt()
        if self.failed or self._closed:
            receipt.error = True
            receipt.done.set()
            return receipt
        try:
            self._queue.put_nowait((payload, receipt))
        except queue.Full:
            self.failed = True
            receipt.error = True
            receipt.done.set()
        return receipt

    def _write(self, payload: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temp = None
        try:
            with tempfile.NamedTemporaryFile(
                    mode="w", encoding="utf-8", dir=self.path.parent,
                    prefix="." + self.path.stem + "-", suffix=".tmp", delete=False) as stream:
                temp = Path(stream.name)
                json.dump(payload, stream, ensure_ascii=False, allow_nan=False,
                          separators=(",", ":"))
                stream.flush()
                os.fsync(stream.fileno())
            temp.replace(self.path)
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)

    def _run(self):
        while True:
            item = self._queue.get()
            if item is None:
                return
            payload, receipt = item
            try:
                if self.failed:
                    receipt.error = True
                else:
                    self._write(payload)
            except (OSError, ValueError, TypeError):
                self.failed = receipt.error = True
            finally:
                receipt.done.set()

    def close(self, timeout: float = 2.0) -> bool:
        if not self._closed:
            self._closed = True
            try:
                self._queue.put_nowait(None)
            except queue.Full:
                return False
        self._writer.join(max(0, timeout))
        return not self._writer.is_alive()

    @staticmethod
    def recover(directory: Path, workspace: str, *, limit=100) -> tuple[list[dict], int]:
        history, rejected = [], 0
        for path in sorted(Path(directory).glob("*.json"),
                           key=lambda p: p.stat().st_mtime, reverse=True)[:20]:
            try:
                if path.stat().st_size > 8 * 1024 * 1024:
                    raise ValueError("journal too large")
                payload = json.loads(path.read_text(encoding="utf-8"))
                if (payload.get("schema_version") != 1
                        or payload.get("kind") != "jobs-snapshot"
                        or not isinstance(payload.get("records"), list)):
                    raise ValueError("unsupported journal")
                recovered = []
                for raw in payload["records"]:
                    if raw.get("schema_version") != 1:
                        raise ValueError("unsupported job record")
                    if raw.get("owner", {}).get("workspace") != workspace:
                        continue
                    record = dict(raw)
                    record["historical"] = True
                    if record["state"] not in {"succeeded", "failed", "cancelled"}:
                        record.update(state="interrupted", resource="unknown",
                                      cause="runtime_lost", cleanup=None)
                    recovered.append(record)
                history.extend(recovered)
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                rejected += 1
        return history[:limit], rejected
