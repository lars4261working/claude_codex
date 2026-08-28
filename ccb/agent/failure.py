"""Failure taxonomy, retry accounting, idle watchdogs and recovery fuse."""

from __future__ import annotations

import hashlib
import threading
import time
from dataclasses import dataclass

from .trajectory import TrajectoryError, stable_json


RETRYABLE = frozenset({
    "stream-idle", "helper-idle", "temporary-network", "server-busy",
})
NON_RETRYABLE = frozenset({
    "permission", "invalid-input", "unsupported-capability", "integrity",
    "policy", "not-found", "context-contract",
})


@dataclass(frozen=True)
class Failure:
    category: str
    message: str
    retryable: bool
    fingerprint: str


def classify_failure(message: str, *, source: str = "runtime",
                     details: dict | None = None) -> Failure:
    text = str(message or "unknown failure")
    lowered = text.lower()
    if any(word in lowered for word in ("permission", "denied", "權限", "拒絕")):
        category = "permission"
    elif any(word in lowered for word in ("not found", "不存在", "找不到")):
        category = "not-found"
    elif any(word in lowered for word in ("idle", "沒有資料", "無回應")):
        category = "helper-idle" if "helper" in lowered else "stream-idle"
    elif any(word in lowered for word in ("busy", "429", "overload")):
        category = "server-busy"
    elif any(word in lowered for word in ("network", "connection", "連線")):
        category = "temporary-network"
    elif any(word in lowered for word in ("schema", "invalid", "malformed", "格式")):
        category = "invalid-input"
    elif any(word in lowered for word in ("digest", "integrity", "軌跡", "校驗")):
        category = "integrity"
    else:
        category = "runtime"
    material = stable_json({"category": category, "source": source,
                            "details": details or {}, "message": text[:1000]})
    fingerprint = hashlib.sha256(material.encode("utf-8")).hexdigest()[:20]
    return Failure(
        category=category,
        message=text,
        retryable=category in RETRYABLE,
        fingerprint=fingerprint,
    )


class RetryLedger:
    """Independent counters prevent one failure class consuming another's budget."""

    def __init__(self, *, per_category_limit: int = 2,
                 identical_limit: int = 2):
        self.per_category_limit = max(0, int(per_category_limit))
        self.identical_limit = max(0, int(identical_limit))
        self._categories: dict[str, int] = {}
        self._fingerprints: dict[str, int] = {}
        self._lock = threading.Lock()

    def record(self, failure: Failure) -> bool:
        with self._lock:
            category_count = self._categories.get(failure.category, 0) + 1
            identical_count = self._fingerprints.get(failure.fingerprint, 0) + 1
            self._categories[failure.category] = category_count
            self._fingerprints[failure.fingerprint] = identical_count
            return bool(
                failure.retryable
                and category_count <= self.per_category_limit
                and identical_count <= self.identical_limit)

    def snapshot(self) -> dict:
        with self._lock:
            return {"categories": dict(self._categories),
                    "fingerprints": dict(self._fingerprints)}


class IdleWatchdog:
    """Monotonic liveness tracker used by stream and helper boundaries."""

    def __init__(self, timeout: float, *, clock=time.monotonic):
        if timeout <= 0:
            raise TrajectoryError("watchdog timeout must be positive")
        self.timeout = float(timeout)
        self.clock = clock
        self._last_progress = clock()
        self._lock = threading.Lock()

    def progress(self) -> None:
        with self._lock:
            self._last_progress = self.clock()

    def idle_seconds(self) -> float:
        with self._lock:
            return max(0.0, self.clock() - self._last_progress)

    def expired(self) -> bool:
        return self.idle_seconds() >= self.timeout

    def require_live(self, label: str = "stream") -> None:
        if self.expired():
            raise TimeoutError(
                f"{label} idle for {self.idle_seconds():.1f}s "
                f"(limit {self.timeout:.1f}s)")


class RecoveryFuse:
    """Allow one non-recursive recovery section at a time."""

    def __init__(self, max_entries: int = 1):
        self.max_entries = max(0, int(max_entries))
        self._entries = 0
        self._active = False
        self._lock = threading.Lock()

    def enter(self) -> bool:
        with self._lock:
            if self._active or self._entries >= self.max_entries:
                return False
            self._active = True
            self._entries += 1
            return True

    def leave(self) -> None:
        with self._lock:
            self._active = False

    @property
    def blown(self) -> bool:
        with self._lock:
            return self._entries >= self.max_entries
