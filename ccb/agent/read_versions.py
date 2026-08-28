"""Optimistic read-version ledger for parent-worktree mutations."""

from __future__ import annotations

import hashlib
import os
import stat
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from .trajectory import TrajectoryError


MAX_HASH_BYTES = 256 * 1024 * 1024


@dataclass(frozen=True)
class ReadVersion:
    path: str
    exists: bool
    kind: str
    sha256: str
    byte_count: int


class ReadVersionConflict(TrajectoryError):
    def __init__(self, expected: ReadVersion, actual: ReadVersion):
        self.expected = expected
        self.actual = actual
        super().__init__(
            f"stale read for {expected.path}: expected "
            f"{expected.kind}/{expected.sha256[:12]} but found "
            f"{actual.kind}/{actual.sha256[:12]}")


def observe_path(path: Path) -> ReadVersion:
    target = Path(path)
    try:
        info = target.lstat()
    except FileNotFoundError:
        return ReadVersion(str(target), False, "absent",
                           hashlib.sha256(b"absent").hexdigest(), 0)
    except OSError as exc:
        raise TrajectoryError(f"cannot observe {target}: {exc}") from exc
    if stat.S_ISLNK(info.st_mode):
        try:
            value = os.readlink(target).encode("utf-8", "surrogateescape")
        except OSError as exc:
            raise TrajectoryError(f"cannot observe symlink {target}: {exc}") from exc
        return ReadVersion(str(target), True, "symlink",
                           hashlib.sha256(value).hexdigest(), len(value))
    if stat.S_ISREG(info.st_mode):
        if info.st_size > MAX_HASH_BYTES:
            raise TrajectoryError(
                f"file exceeds read-version hash limit: {target}")
        digest = hashlib.sha256()
        total = 0
        flags = (os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
                 | getattr(os, "O_NOFOLLOW", 0))
        try:
            fd = os.open(target, flags)
            opened = os.fstat(fd)
            if not stat.S_ISREG(opened.st_mode):
                raise TrajectoryError(
                    f"read-version target changed type while opening: {target}")
            if opened.st_size > MAX_HASH_BYTES:
                raise TrajectoryError(
                    f"file exceeds read-version hash limit: {target}")
            with os.fdopen(fd, "rb") as handle:
                fd = -1
                while True:
                    chunk = handle.read(1024 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_HASH_BYTES:
                        raise TrajectoryError(
                            f"file grew beyond read-version hash limit: {target}")
                    digest.update(chunk)
        except OSError as exc:
            raise TrajectoryError(f"cannot observe file {target}: {exc}") from exc
        finally:
            if "fd" in locals() and fd >= 0:
                os.close(fd)
        return ReadVersion(str(target), True, "file", digest.hexdigest(), total)
    if stat.S_ISDIR(info.st_mode):
        digest = hashlib.sha256()
        count = 0
        try:
            entries = sorted(target.iterdir(), key=lambda item: item.name)
            for item in entries:
                child = item.lstat()
                digest.update(item.name.encode("utf-8", "surrogateescape"))
                digest.update(b"\0")
                digest.update(str(stat.S_IFMT(child.st_mode)).encode("ascii"))
                digest.update(b"\0")
                digest.update(str(child.st_size).encode("ascii"))
                digest.update(b"\0")
                digest.update(str(child.st_mtime_ns).encode("ascii"))
                digest.update(b"\0")
                count += 1
        except OSError as exc:
            raise TrajectoryError(f"cannot observe directory {target}: {exc}") from exc
        return ReadVersion(str(target), True, "directory",
                           digest.hexdigest(), count)
    material = f"other:{stat.S_IFMT(info.st_mode)}:{info.st_size}".encode("ascii")
    return ReadVersion(str(target), True, "other",
                       hashlib.sha256(material).hexdigest(), int(info.st_size))


class ReadVersionLedger:
    def __init__(self):
        self._versions: dict[str, ReadVersion] = {}
        self._lock = threading.RLock()

    def observe(self, path: Path) -> ReadVersion:
        version = observe_path(Path(path))
        with self._lock:
            self._versions[version.path] = version
        return version

    def get(self, path: Path) -> ReadVersion | None:
        key = str(Path(path))
        with self._lock:
            return self._versions.get(key)

    def assert_current(self, paths: Iterable[Path], *,
                       require_observed: bool = True) -> None:
        for path in paths:
            target = Path(path)
            expected = self.get(target)
            if expected is None:
                if require_observed:
                    raise TrajectoryError(
                        f"mutation target was not observed first: {target}")
                expected = self.observe(target)
            actual = observe_path(target)
            if actual != expected:
                raise ReadVersionConflict(expected, actual)

    def refresh(self, paths: Iterable[Path]) -> tuple[ReadVersion, ...]:
        return tuple(self.observe(Path(path)) for path in paths)

    def snapshot(self) -> tuple[ReadVersion, ...]:
        with self._lock:
            return tuple(self._versions[key] for key in sorted(self._versions))
