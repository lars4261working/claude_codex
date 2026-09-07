"""Trusted OCI control process; immutable in the image, never in the workspace."""
import ctypes
import json
import os
from pathlib import Path
import signal
import stat
import sys
import tarfile
import time

STATE = Path('/run/ccb')
UID = 65532


def drain(*_):
    # Namespace PID 1 and the caller are excluded from kill(-1). The command
    # loses root and every capability before exec, so it cannot signal PID 1.
    deadline = time.monotonic() + 10
    while True:
        try:
            os.kill(-1, signal.SIGKILL)
        except ProcessLookupError:
            pass
        while True:
            try:
                pid, _ = os.waitpid(-1, os.WNOHANG)
                if not pid:
                    break
            except ChildProcessError:
                break
            except InterruptedError:
                continue
        # Engine exec processes can have an outside parent. ECHILD alone is
        # insufficient: inspect only this private namespace, never host PIDs.
        remaining = [p for p in Path('/proc').iterdir() if p.name.isdigit() and p.name != '1']
        if not remaining:
            break
        if time.monotonic() > deadline:
            return  # No receipt: the host must remove the container or fail.
        time.sleep(.01)
    (STATE / 'drained').write_text('drained')


def export(root):
    if (STATE / 'drained').read_text() != 'drained':
        raise RuntimeError('container descendants are not drained')
    total = count = 0
    with tarfile.open(fileobj=sys.stdout.buffer, mode='w|') as archive:
        for folder, dirs, files in os.walk(root, followlinks=False):
            for name in sorted(dirs + files):
                path = Path(folder) / name
                info = path.lstat()
                count += 1
                if count > 10000:
                    raise RuntimeError('export entry limit')
                if stat.S_ISDIR(info.st_mode):
                    item = tarfile.TarInfo(str(path.relative_to(root)))
                    item.type = tarfile.DIRTYPE
                elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                    total += info.st_size
                    if info.st_size > 16 * 1024**2 or total > 64 * 1024**2:
                        raise RuntimeError('export byte limit')
                    item = tarfile.TarInfo(str(path.relative_to(root)))
                    item.size = info.st_size
                else:
                    raise RuntimeError('export refuses link/device/FIFO')
                item.mode = stat.S_IMODE(info.st_mode) & 0o777
                if item.isfile():
                    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                    with os.fdopen(fd, 'rb') as stream:
                        archive.addfile(item, stream)
                else:
                    archive.addfile(item)


if len(sys.argv) == 1:
    if os.getpid() != 1 or os.getuid() != 0:
        raise RuntimeError('warden must be root namespace PID 1')
    # A same-UID process still cannot ptrace the control process.
    if ctypes.CDLL(None).prctl(4, 0, 0, 0, 0) != 0:
        raise RuntimeError('cannot disable control-process dumping')
    STATE.mkdir(mode=0o700, exist_ok=True)
    signal.signal(signal.SIGUSR1, drain)
    (STATE / 'ready').write_text('ready')
    while True:
        signal.pause()
elif sys.argv[1] == 'run':
    argv = json.loads(sys.argv[2])
    if not isinstance(argv, list) or not argv or any(not isinstance(s, str) for s in argv):
        raise ValueError('argv')
    (STATE / 'drained').unlink(missing_ok=True)
    os.setgroups([])
    os.setgid(UID)
    os.setuid(UID)
    for line in Path('/proc/self/status').read_text().splitlines():
        if line.startswith(('CapEff:', 'CapPrm:', 'CapAmb:')) and int(line.split()[1], 16):
            raise RuntimeError('command retained capabilities')
    os.execvpe(argv[0], argv, dict(os.environ))
elif sys.argv[1] == 'seed':
    root = Path(sys.argv[2])
    os.chown(root, UID, UID)
    for folder, dirs, files in os.walk(root, followlinks=False):
        for name in dirs + files:
            path = Path(folder) / name
            if path.is_symlink():
                raise RuntimeError('seed contains link')
            os.chown(path, UID, UID, follow_symlinks=False)
elif sys.argv[1] == 'export':
    export(Path(sys.argv[2]))
else:
    raise ValueError('unknown control operation')
