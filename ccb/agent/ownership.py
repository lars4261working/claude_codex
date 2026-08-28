"""Atomic path ownership leases for concurrent parent/worker mutations."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from .trajectory import TrajectoryError, new_id


@dataclass(frozen=True)
class OwnedPath:
    path: str
    prefix: bool = False

    def overlaps(self, other: "OwnedPath") -> bool:
        left, right = Path(self.path), Path(other.path)
        return bool(left == right
                    or (self.prefix and left in right.parents)
                    or (other.prefix and right in left.parents))


@dataclass(frozen=True)
class OwnershipConflict:
    requested: OwnedPath
    owner_id: str
    task_id: str
    owned: OwnedPath
    expires_at: float


class OwnershipError(TrajectoryError):
    def __init__(self, conflicts: Iterable[OwnershipConflict]):
        self.conflicts = tuple(conflicts)
        detail = "; ".join(
            f"{item.requested.path} conflicts with task={item.task_id} "
            f"owner={item.owner_id} path={item.owned.path}"
            for item in self.conflicts)
        super().__init__("path ownership conflict: " + detail)


class PathOwnershipRegistry:
    """Filesystem-backed registry serialized by an atomic mutex file."""

    def __init__(self, root: Path, *, ttl_seconds: float = 300,
                 clock=time.time):
        self.root = Path(root)
        self.ttl_seconds = max(5.0, float(ttl_seconds))
        self.clock = clock
        self._thread_lock = threading.RLock()
        self._mutex_path = self.root / ".registry.lock"

    @contextmanager
    def _mutex(self):
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        deadline = time.monotonic() + 5.0
        fd = None
        while fd is None:
            try:
                fd = os.open(self._mutex_path,
                             os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                os.write(fd, str(os.getpid()).encode("ascii"))
            except FileExistsError:
                try:
                    age = self.clock() - self._mutex_path.stat().st_mtime
                    if age > 10:
                        self._mutex_path.unlink(missing_ok=True)
                        continue
                except OSError:
                    pass
                if time.monotonic() >= deadline:
                    raise TrajectoryError(
                        "path ownership registry lock timed out")
                time.sleep(0.01)
        try:
            yield
        finally:
            os.close(fd)
            try:
                self._mutex_path.unlink(missing_ok=True)
            except OSError:
                pass

    def _files(self):
        return sorted(self.root.glob("lease-*.json"))

    def _load_live(self) -> list[dict]:
        now = self.clock()
        live = []
        for path in self._files():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                expires = float(raw.get("expires_at") or 0)
                if expires <= now:
                    path.unlink(missing_ok=True)
                    continue
                if not isinstance(raw.get("paths"), list):
                    raise ValueError("paths")
                raw["_path"] = path
                live.append(raw)
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                # Corrupt records fail closed until their bounded expiry cannot
                # be established; rename them away from the active namespace.
                try:
                    path.rename(path.with_suffix(".corrupt"))
                except OSError:
                    pass
        return live

    @staticmethod
    def _normalise(paths: Iterable[OwnedPath | str]) -> tuple[OwnedPath, ...]:
        values = []
        for item in paths:
            owned = item if isinstance(item, OwnedPath) else OwnedPath(str(item))
            resolved = str(Path(owned.path).expanduser().resolve())
            value = OwnedPath(resolved, bool(owned.prefix))
            if value not in values:
                values.append(value)
        if not values:
            raise TrajectoryError("ownership lease needs at least one path")
        return tuple(values)

    def acquire(self, *, owner_id: str, task_id: str,
                paths: Iterable[OwnedPath | str]) -> str:
        requested = self._normalise(paths)
        now = self.clock()
        with self._thread_lock, self._mutex():
            live = self._load_live()
            conflicts = []
            for record in live:
                if record.get("owner_id") == owner_id:
                    continue
                for raw in record["paths"]:
                    current = OwnedPath(str(raw.get("path")),
                                        bool(raw.get("prefix")))
                    for wanted in requested:
                        if wanted.overlaps(current):
                            conflicts.append(OwnershipConflict(
                                wanted, str(record.get("owner_id")),
                                str(record.get("task_id")), current,
                                float(record.get("expires_at"))))
            if conflicts:
                raise OwnershipError(conflicts)
            lease_id = new_id("lease")
            payload = {
                "schema_version": 1,
                "lease_id": lease_id,
                "owner_id": str(owner_id)[:128],
                "task_id": str(task_id)[:256],
                "created_at": now,
                "expires_at": now + self.ttl_seconds,
                "paths": [{"path": item.path, "prefix": item.prefix}
                          for item in requested],
            }
            target = self.root / f"lease-{lease_id}.json"
            fd, temporary = tempfile.mkstemp(prefix=".lease-", dir=self.root)
            try:
                os.fchmod(fd, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8", closefd=False) as handle:
                    json.dump(payload, handle, ensure_ascii=False, sort_keys=True)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.close(fd)
                fd = -1
                os.replace(temporary, target)
            finally:
                if fd >= 0:
                    os.close(fd)
                Path(temporary).unlink(missing_ok=True)
            return lease_id

    def renew(self, lease_id: str, *, owner_id: str) -> bool:
        target = self.root / f"lease-{lease_id}.json"
        with self._thread_lock, self._mutex():
            # Expiry linearizes under the same registry mutex as acquisition.
            # An expired lease is removed and must compete for ownership again;
            # blindly reviving it could overlap a lease acquired by a survivor.
            self._load_live()
            try:
                raw = json.loads(target.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                return False
            if raw.get("owner_id") != owner_id:
                return False
            raw["expires_at"] = self.clock() + self.ttl_seconds
            temporary = target.with_suffix(".tmp")
            temporary.write_text(json.dumps(raw, sort_keys=True), encoding="utf-8")
            os.chmod(temporary, 0o600)
            os.replace(temporary, target)
            return True

    def release(self, lease_id: str, *, owner_id: str) -> bool:
        target = self.root / f"lease-{lease_id}.json"
        with self._thread_lock, self._mutex():
            try:
                raw = json.loads(target.read_text(encoding="utf-8"))
            except FileNotFoundError:
                return True
            except (OSError, json.JSONDecodeError):
                return False
            if raw.get("owner_id") != owner_id:
                return False
            target.unlink(missing_ok=True)
            return True


class TaskOwnership:
    """Accumulate per-task leases and release them idempotently at turn end."""

    def __init__(self, registry: PathOwnershipRegistry, *, task_id: str,
                 owner_id: str | None = None):
        self.registry = registry
        self.task_id = task_id
        self.owner_id = owner_id or new_id("owner")
        self._leases: list[tuple[str, tuple[OwnedPath, ...]]] = []
        self._owned: list[OwnedPath] = []
        self._lock = threading.RLock()

    def claim(self, paths: Iterable[OwnedPath | str]) -> None:
        values = self.registry._normalise(paths)
        with self._lock:
            # A long-running turn may outlive the bounded lease TTL.  Refresh
            # every held lease at each safe mutation boundary.  If it expired,
            # reacquire atomically; a new owner wins visibly instead of allowing
            # two writers to proceed under overlapping stale records.
            renewed: list[tuple[str, tuple[OwnedPath, ...]]] = []
            for lease_id, lease_paths in self._leases:
                if self.registry.renew(lease_id, owner_id=self.owner_id):
                    renewed.append((lease_id, lease_paths))
                else:
                    replacement = self.registry.acquire(
                        owner_id=self.owner_id, task_id=self.task_id,
                        paths=lease_paths)
                    renewed.append((replacement, lease_paths))
            self._leases = renewed
            new_values = [value for value in values if value not in self._owned]
            if not new_values:
                return
            lease = self.registry.acquire(
                owner_id=self.owner_id, task_id=self.task_id,
                paths=new_values)
            self._leases.append((lease, tuple(new_values)))
            self._owned.extend(new_values)

    def release_all(self) -> None:
        with self._lock:
            leases, self._leases = self._leases, []
            self._owned = []
        for lease, _paths in reversed(leases):
            self.registry.release(lease, owner_id=self.owner_id)
