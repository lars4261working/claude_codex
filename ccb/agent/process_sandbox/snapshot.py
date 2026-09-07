"""Bounded execution copies and conflict-checked publication of regular files.

The guest never receives a writable host inode. Publication replaces directory
entries from a host-private stage; it never modifies an existing file in place.
The host, its private staging directories and the workspace root lease are
trusted. This is not a lock against an unrestricted host user replacing ccb.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import stat
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from .contracts import ErrorCode, SandboxError

MAX_FILES = 10000
MAX_BYTES = 64 * 1024 * 1024
MAX_FILE_BYTES = 16 * 1024 * 1024
_NOFOLLOW = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


def _stamp(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink,
            info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _fail(message):
    raise SandboxError(ErrorCode.DENIED, "execution copy：" + message)


@dataclass(frozen=True)
class File:
    data: bytes
    mode: int
    stamp: tuple = ()

    @property
    def content(self):
        return (hashlib.sha256(self.data).hexdigest(), self.mode)


def inventory(root, *, protected=(), cancelled=None):
    """Read through dirfds, with before/after fstat and explicit size limits."""
    root = Path(root)
    blocked = []
    for path in protected:
        path = Path(path)
        if path == root or root.is_relative_to(path):
            _fail("root 是受保護目錄")
        if path.is_relative_to(root):
            blocked.append(path.relative_to(root).parts)
    files, directories, total = {}, {}, 0
    rootfd = os.open(root, _NOFOLLOW | os.O_DIRECTORY)
    try:
        def walk(fd, prefix):
            nonlocal total
            directories[prefix] = (os.fstat(fd).st_dev, os.fstat(fd).st_ino)
            for name in sorted(os.listdir(fd)):
                if cancelled and cancelled():
                    _fail("已取消")
                parts = (*prefix, name)
                if any(parts[:len(p)] == p for p in blocked):
                    continue
                if len(files) + len(directories) >= MAX_FILES or len(parts) > 64:
                    _fail("超過 file/depth 上限")
                before = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if stat.S_ISDIR(before.st_mode):
                    child = os.open(name, _NOFOLLOW | os.O_DIRECTORY, dir_fd=fd)
                    try:
                        if (before.st_dev, before.st_ino) != (os.fstat(child).st_dev, os.fstat(child).st_ino):
                            _fail("目錄 identity 已改變")
                        walk(child, parts)
                    finally:
                        os.close(child)
                elif stat.S_ISREG(before.st_mode) and before.st_nlink == 1:
                    if before.st_size > MAX_FILE_BYTES or total + before.st_size > MAX_BYTES:
                        _fail("超過 snapshot byte 上限")
                    source = os.open(name, _NOFOLLOW, dir_fd=fd)
                    try:
                        if _stamp(os.fstat(source)) != _stamp(before):
                            _fail("檔案 identity 已改變")
                        chunks, size = [], 0
                        while chunk := os.read(source, min(65536, MAX_FILE_BYTES + 1 - size)):
                            chunks.append(chunk)
                            size += len(chunk)
                            if size > MAX_FILE_BYTES:
                                _fail("檔案在讀取時超過上限")
                        after = os.fstat(source)
                        if _stamp(before) != _stamp(after) or size != before.st_size:
                            _fail("檔案在 snapshot 中改變")
                        files[parts] = File(b"".join(chunks), stat.S_IMODE(after.st_mode) & 0o777, _stamp(after))
                        total += size
                    finally:
                        os.close(source)
                else:
                    _fail("不支援 symlink、multi-link 或 special file：" + "/".join(parts))
        walk(rootfd, ())
    finally:
        os.close(rootfd)
    return files, directories


def materialize(files, directories, target):
    target = Path(target)
    target.mkdir(mode=0o700, parents=True, exist_ok=True)
    for parts in sorted(directories, key=len):
        target.joinpath(*parts).mkdir(mode=0o700, parents=True, exist_ok=True)
    for parts, item in files.items():
        path = target.joinpath(*parts)
        with path.open("xb") as stream:
            stream.write(item.data)
        path.chmod(item.mode)


def read_archive(path, *, protected=()):
    """Decode only regular entries; never delegate extraction to tarfile."""
    files, directories, total, seen = {}, {()}, 0, set()
    with tarfile.open(path, mode="r:") as archive:
        for member in archive:
            if len(seen) >= MAX_FILES:
                _fail("archive 超過 entry 上限")
            name = member.name.removeprefix("./").rstrip("/")
            if name in ("", ".") and member.isdir():
                continue
            parts = PurePosixPath(name).parts
            if (not parts or name.startswith("/") or ".." in parts or "\x00" in name
                    or len(parts) > 64 or tuple(parts) in seen):
                _fail("archive path/duplicate 無效")
            seen.add(parts)
            if any(parts[:len(p)] == p for p in protected):
                _fail("archive 改動 protected path")
            if member.isdir():
                directories.add(parts)
            elif member.isfile() and not member.issparse():
                if member.size > MAX_FILE_BYTES or total + member.size > MAX_BYTES:
                    _fail("archive byte 上限")
                stream = archive.extractfile(member)
                if stream is None:
                    _fail("archive 缺少 file payload")
                with stream:
                    data = stream.read(member.size + 1)
                if len(data) != member.size:
                    _fail("archive payload 長度不符")
                files[parts] = File(data, member.mode & 0o777)
                total += len(data)
            else:
                _fail("archive 不允許 link/device/FIFO/sparse entry")
    for parts in set(files) | directories:
        for n in range(1, len(parts)):
            parent = parts[:n]
            if parent in files:
                _fail("archive file/parent 衝突")
            directories.add(parent)
    if set(files).intersection(directories):
        _fail("archive file/directory 衝突")
    return files, directories


class WorkspaceCopy:
    def __init__(self, root, protected, *, cancelled=None):
        self.root, self.protected = Path(root), tuple(protected)
        self.cancelled = cancelled
        self.files, self.directories = inventory(root, protected=protected, cancelled=cancelled)

    def seed(self, path):
        materialize(self.files, self.directories, path)

    def decode(self, archive):
        blocked = [Path(p).relative_to(self.root).parts for p in self.protected if Path(p).is_relative_to(self.root)]
        return read_archive(archive, protected=blocked)

    def publish(self, files, directories, *, stage_parent=None):
        """Reject stale snapshots; replace regular files from private staging."""
        if self.cancelled and self.cancelled():
            _fail("取消後不發布")
        current, dirs = inventory(self.root, protected=self.protected, cancelled=self.cancelled)
        if (dirs != self.directories or set(current) != set(self.files)
                or any(current[k].stamp != self.files[k].stamp for k in self.files)):
            _fail("publication-conflict：原工作區在命令執行時改變")
        changed = {k for k in files if k not in self.files or files[k].content != self.files[k].content}
        deleted = set(self.files) - set(files)
        if set(files).intersection(directories):
            _fail("file/directory type change 不受支援")
        if any(k in self.directories for k in changed) or any(k in self.files for k in directories):
            _fail("file/directory type change 不受支援")
        # The guest cannot name or access this stage outside its execution copy.
        stage = Path(tempfile.mkdtemp(prefix=".ccb-publish-", dir=stage_parent or self.root.parent))
        opened, created, applied, removed_dirs = {}, [], [], []
        try:
            if stage.stat().st_dev != self.root.stat().st_dev:
                _fail("publication staging 必須與 workspace 同一 filesystem")
            for index, parts in enumerate(sorted(changed)):
                data = files[parts]
                with (stage / str(index)).open("xb") as stream:
                    stream.write(data.data)
                    stream.flush()
                    os.fsync(stream.fileno())
                (stage / str(index)).chmod(data.mode)
            for parts in sorted(set(dirs) | set(directories), key=len):
                if not parts:
                    fd = os.open(self.root, _NOFOLLOW | os.O_DIRECTORY)
                else:
                    parent = opened[parts[:-1]]
                    if parts not in dirs:
                        os.mkdir(parts[-1], 0o755, dir_fd=parent)
                        created.append(parts)
                    fd = os.open(parts[-1], _NOFOLLOW | os.O_DIRECTORY, dir_fd=parent)
                opened[parts] = fd
                if parts in dirs and (os.fstat(fd).st_dev, os.fstat(fd).st_ino) != dirs[parts]:
                    _fail("publication-conflict：ancestor identity 已改變")
            def validate_parent(parts):
                if self.cancelled and self.cancelled():
                    _fail("取消後不發布")
                for length in range(len(parts)):
                    prefix = parts[:length]
                    info = self.root.joinpath(*prefix).lstat()
                    expected = os.fstat(opened[prefix])
                    if not stat.S_ISDIR(info.st_mode) or (info.st_dev, info.st_ino) != (expected.st_dev, expected.st_ino):
                        _fail("publication-conflict：ancestor path 已改變")
                if parts in self.files:
                    info = os.stat(parts[-1], dir_fd=opened[parts[:-1]], follow_symlinks=False)
                    if _stamp(info) != self.files[parts].stamp:
                        _fail("publication-conflict：target 已改變")
                else:
                    try:
                        os.stat(parts[-1], dir_fd=opened[parts[:-1]], follow_symlinks=False)
                    except FileNotFoundError:
                        return
                    _fail("publication-conflict：new target 已存在")
            for index, parts in enumerate(sorted(changed)):
                validate_parent(parts)
                os.replace(stage / str(index), parts[-1], dst_dir_fd=opened[parts[:-1]])
                applied.append((parts, _stamp(os.stat(parts[-1], dir_fd=opened[parts[:-1]], follow_symlinks=False))))
            for parts in sorted(deleted):
                validate_parent(parts)
                os.unlink(parts[-1], dir_fd=opened[parts[:-1]])
                applied.append((parts, None))
            for parts in sorted(set(dirs) - set(directories), key=len, reverse=True):
                if parts:
                    os.rmdir(parts[-1], dir_fd=opened[parts[:-1]])
                    removed_dirs.append(parts)
            return ["/".join(parts) for parts in sorted(changed | deleted)]
        except BaseException:
            # Preserve original contents if a later file fails. Never follow a
            # changed ancestor to attempt a rollback in an unrelated directory.
            for parts in sorted(removed_dirs, key=len):
                os.mkdir(parts[-1], 0o755, dir_fd=opened[parts[:-1]])
                os.close(opened[parts])
                opened[parts] = os.open(parts[-1], _NOFOLLOW | os.O_DIRECTORY, dir_fd=opened[parts[:-1]])
            for parts, published in reversed(applied):
                actual = self.root.joinpath(*parts[:-1]).lstat()
                held = os.fstat(opened[parts[:-1]])
                if not stat.S_ISDIR(actual.st_mode) or (actual.st_dev, actual.st_ino) != (held.st_dev, held.st_ino):
                    continue
                try:
                    current = _stamp(os.stat(parts[-1], dir_fd=opened[parts[:-1]], follow_symlinks=False))
                except FileNotFoundError:
                    current = None
                if current != published:
                    continue  # Keep a concurrent host edit; never overwrite it.
                if parts in self.files:
                    recovery = stage / "restore"
                    recovery.write_bytes(self.files[parts].data)
                    recovery.chmod(self.files[parts].mode)
                    os.replace(recovery, parts[-1], dst_dir_fd=opened[parts[:-1]])
                else:
                    os.unlink(parts[-1], dir_fd=opened[parts[:-1]])
            for parts in reversed(created):
                try:
                    os.rmdir(parts[-1], dir_fd=opened[parts[:-1]])
                except OSError:
                    pass  # A concurrent edit is retained rather than deleted.
            raise
        finally:
            for fd in opened.values():
                os.close(fd)
            shutil.rmtree(stage)
