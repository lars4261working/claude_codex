"""Explicit local Podman provider with copied data and owned container cleanup."""
from __future__ import annotations

import dataclasses
import json
import os
from pathlib import Path
import re
import shutil
import threading
import time
import uuid

from ...jobs.manager import ResourceLease, current_job, child_job
from ...jobs.processes import ProcessRequest, ProcessScope
from ...jobs.records import CleanupReport
from .contracts import (Axis, EnforcementReport, ErrorCode, SandboxError,
                        SandboxPlan, identity, policy_digest)
from .snapshot import WorkspaceCopy, inventory, materialize, MAX_BYTES

ABI = '1'
WARDEN = '/usr/local/lib/ccb/warden.py'
LABEL = 'io.ccb.owner'
_ID = re.compile(r'(?:sha256:)?[0-9a-f]{64}\Z')


class ContainerLease:
    def __init__(self, provider, name, token, scratch, should_stop):
        self.provider, self.name, self.token = provider, name, token
        self.scratch, self.should_stop = scratch, should_stop
        self.cid = None
        self.acquired = self.removed = self.body_done = False
        self.cancelled = threading.Event()
        self.scopes = []
        self.lock = threading.RLock()
        self.cleanup_lock = threading.Lock()
        self.issues = ()

    def stop_requested(self):
        return self.cancelled.is_set() or bool(self.should_stop and self.should_stop())

    def command(self, args, *, timeout=15, cancel=True, on_chunk=None, output_bytes=8192):
        scope = ProcessScope(ProcessRequest(tuple(self.provider.prefix) + tuple(args),
            self.scratch, env=self.provider.environment, timeout=timeout,
            output_bytes=output_bytes, cleanup_timeout=3, producer='sandbox-control'))
        with self.lock:
            self.scopes = [s for s in self.scopes if not s.cleanup_report().released]
            self.scopes.append(scope)
        result = scope.run(should_stop=self.stop_requested if cancel else None, on_chunk=on_chunk)
        if not result.cleanup.released:
            raise SandboxError(ErrorCode.CLEANUP, 'Podman control process 尚未釋放')
        return result

    def checked(self, args, **kwargs):
        result = self.command(args, **kwargs)
        if result.stopped or result.timed_out or result.returncode:
            raise SandboxError(ErrorCode.START, 'Podman operation 未完成：' +
                ' '.join(args[:2]) + '；' + result.stderr[-800:])
        return result.stdout

    def cleanup(self):
        with self.cleanup_lock:
            try:
                with self.lock:
                    scopes = list(self.scopes)
                for scope in scopes:
                    if not scope.cleanup_report().released:
                        scope.cancel()
                        scope._wait_cleanup(time.monotonic() + 3)
                if self.acquired and not self.removed:
                    target = self.cid or self.name
                    exists = self.command(('container', 'exists', target), cancel=False)
                    if exists.returncode == 0:
                        raw = self.checked(('inspect', '--format',
                            '{"Id":{{json .ID}},"Labels":{{json .Config.Labels}}}', target), cancel=False)
                        row = json.loads(raw)
                        if (row.get('Labels') or {}).get(LABEL) != self.token:
                            raise SandboxError(ErrorCode.CLEANUP, 'container owner identity 不符')
                        if self.cid is not None and row['Id'] != self.cid:
                            raise SandboxError(ErrorCode.CLEANUP, 'container identity 已改變')
                        self.cid = row['Id']
                        self.checked(('rm', '--force', '--time', '1', self.cid), cancel=False)
                        exists = self.command(('container', 'exists', self.cid), cancel=False)
                    if exists.returncode != 1:
                        raise SandboxError(ErrorCode.CLEANUP, '無法確認 container 已移除')
                    self.removed = True
                self.issues = ()
            except BaseException:
                self.issues = ('container_cleanup_unconfirmed',)
                raise

    def cancel(self):
        self.cancelled.set()
        with self.lock:
            scopes = list(self.scopes)
        for scope in scopes:
            if not scope.done.is_set():
                scope.cancel()
        if self.body_done:
            self.cleanup()

    def report(self):
        with self.lock:
            reports = [s.cleanup_report() for s in self.scopes]
        gone = not self.acquired or self.removed
        return CleanupReport('oci-container', scope='owned container/PID namespace and control processes',
            acquired=self.acquired, children_released=gone, leases_released=gone,
            handles_released=all(r.released for r in reports),
            pipes_drained=all(r.pipes_drained for r in reports),
            threads_quiescent=all(r.threads_quiescent for r in reports), issues=self.issues)


class PodmanProvider:
    def __init__(self, *, image='localhost/ccb-shell:1', connection=''):
        if not isinstance(image, str) or not image or image.startswith('-') or len(image) > 256:
            raise SandboxError(ErrorCode.DEPENDENCY, 'invalid sandbox image')
        if not isinstance(connection, str) or (connection and not re.fullmatch(r'[A-Za-z0-9_.-]{1,100}', connection)):
            raise SandboxError(ErrorCode.DEPENDENCY, 'invalid Podman connection')
        path = shutil.which('podman')
        if not path:
            raise SandboxError(ErrorCode.UNAVAILABLE, '需要已安裝的 Podman；不會自動安裝')
        self.executable = Path(path).resolve(strict=True)
        info = self.executable.stat()
        if info.st_uid not in (0, os.getuid()) or info.st_mode & 0o022:
            raise SandboxError(ErrorCode.UNAVAILABLE, 'Podman executable 不可信')
        self.image, self.connection = image, connection
        self.prefix = [str(self.executable)] + (['--connection', connection] if connection else [])
        self.environment = {k: os.environ[k] for k in ('HOME', 'USER', 'LANG', 'LC_ALL', 'TMPDIR', 'XDG_RUNTIME_DIR') if k in os.environ}
        self.environment['PATH'] = '/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin'

    def probe(self, scratch):
        with child_job('oci-probe') as job:
            if job is None:
                raise SandboxError(ErrorCode.DEPENDENCY, 'OCI probe requires a Job')
            probe = ContainerLease(self, '', '', scratch, None)
            job.attach(ResourceLease('oci-probe', probe.report, probe.cancel))
            try:
                return self._probe(probe)
            finally:
                probe.body_done = True
                probe.cleanup()

    def _probe(self, probe):
        connections = json.loads(probe.checked(('system', 'connection', 'list', '--format', 'json')))
        selected = next((c for c in connections if c.get('Name') == self.connection), None) if self.connection else next((c for c in connections if c.get('Default')), None)
        if self.connection and not selected:
            raise SandboxError(ErrorCode.UNAVAILABLE, '指定的本機 Podman connection 不存在')
        if selected:
            from urllib.parse import urlsplit
            uri = urlsplit(selected['URI'])
            if uri.scheme != 'unix' and not (uri.scheme == 'ssh' and uri.hostname in {'127.0.0.1', 'localhost', '::1'}):
                raise SandboxError(ErrorCode.UNAVAILABLE, 'sandbox 僅允許本機 engine/VM connection')
        data = json.loads(probe.checked(('image', 'inspect', '--format',
            '{"Id":{{json .ID}},"Labels":{{json .Labels}},"Architecture":{{json .Architecture}}}', self.image)))
        image_id = data['Id']
        if not _ID.fullmatch(image_id) or data.get('Labels', {}).get('io.ccb.sandbox.abi') != ABI:
            raise SandboxError(ErrorCode.UNAVAILABLE, '需要已建置的 ccb sandbox ABI 1 image')
        if data.get('Architecture') != 'arm64':
            raise SandboxError(ErrorCode.UNAVAILABLE, '此版 native release gate 僅驗證 Linux arm64 image')
        version = json.loads(probe.checked(('version', '--format', 'json')))
        return image_id, str(version.get('Server', {}).get('Version', 'unknown')), str(data.get('Architecture', 'unknown'))

    def plan(self, request):
        for path in (request.workspace, *request.read_roots):
            if any(c in str(path) for c in (':', ',', '\n')) or path == Path('/'):
                raise SandboxError(ErrorCode.DENIED, 'workspace/read root 無法安全映射為 container mount')
            reserved = ('/usr', '/bin', '/sbin', '/lib', '/lib64', '/etc', '/proc', '/sys', '/dev', '/run', '/root')
            if any(path == Path(p) or path.is_relative_to(p) or Path(p).is_relative_to(path) for p in reserved):
                raise SandboxError(ErrorCode.DENIED, '資料路徑與不可變 runtime/control tree 重疊')
        if request.workspace == Path('/tmp') or any(p == Path('/tmp') or p.is_relative_to('/tmp') for p in request.read_roots):
            raise SandboxError(ErrorCode.DENIED, '資料路徑與 guest temporary mount 重疊')
        image_id, version, arch = self.probe(request.scratch)
        policy = json.loads(Path(__file__).with_name('seccomp.json').read_text())
        if not request.allow_network:
            for rule in policy['syscalls']:
                if rule['action'] == 'SCMP_ACT_ALLOW':
                    rule['names'] = [n for n in rule['names'] if n not in (
                        'socket', 'socketpair', 'socketcall', 'io_uring_setup',
                        'io_uring_enter', 'io_uring_register')]
            policy['syscalls'] = [r for r in policy['syscalls'] if r['names']]
        profile = request.scratch / 'seccomp.json'
        profile.write_text(json.dumps(policy))
        token = uuid.uuid4().hex
        name = 'ccb-sandbox-' + token
        argv = [*self.prefix, 'create', '--pull=never', '--name', name, '--label', LABEL + '=' + token,
            '--read-only', '--read-only-tmpfs=false', '--network=' + ('private' if request.allow_network else 'none'),
            '--cap-drop=ALL', '--cap-add=CHOWN,DAC_OVERRIDE,FOWNER,KILL,SETUID,SETGID',
            '--security-opt=no-new-privileges', '--security-opt=seccomp=' + str(profile),
            '--pid=private', '--ipc=private', '--pids-limit=128', '--memory=1g', '--memory-swap=1g',
            '--cpus=2', '--ulimit=nofile=256:256', '--ulimit=fsize=33554432:33554432',
            '--tmpfs', str(request.workspace) + ':rw,exec,nosuid,nodev,size=256m,mode=0777',
            '--tmpfs', '/tmp:rw,nosuid,nodev,size=32m,mode=1777',
            '--tmpfs', '/run/ccb:rw,nosuid,nodev,size=1m,mode=0700',
            '--workdir', str(request.workspace), '--env=CCB_AGENT=1', '--env=HOME=/tmp',
            '--env=TMPDIR=/tmp', '--env=XDG_CACHE_HOME=/tmp/cache', '--env=npm_config_cache=/tmp/npm',
            '--env=PYTHONDONTWRITEBYTECODE=1', image_id]
        scope = 'Linux image runtime plus copied declared data; no writable host mount'
        axes = tuple(Axis(n, 'not_requested' if n == 'network' and request.allow_network else 'full', detail)
            for n, detail in (
                ('fs_read', scope), ('fs_write', 'private bounded tmpfs; host publication validates changes'),
                ('network', 'socket/socketpair denied for all families; no inherited host sockets'),
                ('process_visibility', 'private Linux PID/IPC namespaces'),
                ('descendant_cleanup', 'warden namespace drain plus verified container removal')))
        report = EnforcementReport('podman-oci', version + '/abi-' + ABI + '/' + arch, 'required', axes,
            request.required, policy_digest({'argv': argv, 'seccomp': policy, 'image': image_id}),
            issues=('Linux runtime; host-specific executables and symlink/special-file workspaces are not supported',))
        identities = tuple((str(p), identity(p)) for p in (request.workspace, self.executable, profile))
        return SandboxPlan(request, tuple(argv), report, identities)

    def execute(self, plan, process, should_stop):
        with child_job('oci-container'):
            return self._execute(plan, process, should_stop)

    def _execute(self, plan, process, should_stop):
        started = time.monotonic()
        request = plan.request
        name = plan.argv[plan.argv.index('--name') + 1]
        token = name.removeprefix('ccb-sandbox-')
        lease = ContainerLease(self, name, token, request.scratch, should_stop)
        job = current_job()
        if job is None:
            raise SandboxError(ErrorCode.DEPENDENCY, 'OCI requires an active Job')
        job.attach(ResourceLease('oci-container', lease.report, lease.cancel))
        try:
            workspace = WorkspaceCopy(request.workspace, request.protected, cancelled=lease.stop_requested)
            seed = request.scratch / 'seed'
            workspace.seed(seed)
            readonly = request.scratch / 'readonly'
            for root in request.read_roots:
                if root == request.workspace or root.is_relative_to(request.workspace) or request.workspace.is_relative_to(root):
                    raise SandboxError(ErrorCode.DENIED, 'readonly root 與 workspace 重疊')
                files, dirs = inventory(root, protected=request.protected, cancelled=lease.stop_requested)
                target = readonly / str(root).lstrip('/')
                materialize(files, dirs, target)
                for folder, subdirs, entries in os.walk(readonly):
                    Path(folder).chmod(0o755)
                    for entry in entries:
                        path = Path(folder) / entry
                        path.chmod(0o444 | (path.stat().st_mode & 0o111))
            lease.acquired = True
            cid = lease.checked(plan.argv[len(self.prefix):]).strip()
            if not re.fullmatch('[0-9a-f]{64}', cid):
                raise SandboxError(ErrorCode.START, 'invalid container identity')
            lease.cid = cid
            if readonly.exists():
                lease.checked(('cp', str(readonly) + '/.', cid + ':/'))
            lease.checked(('start', cid))
            lease.checked(('exec', cid, 'python3', '-I', '-c', "from pathlib import Path;assert Path('/run/ccb/ready').read_text()=='ready'"))
            lease.checked(('cp', str(seed) + '/.', cid + ':' + str(request.workspace)))
            lease.checked(('exec', cid, 'python3', '-I', WARDEN, 'seed', str(request.workspace)))
            result = lease.command(('exec', cid, 'python3', '-I', WARDEN, 'run', json.dumps(request.argv)),
                timeout=process.timeout, output_bytes=process.output_bytes)
            if not (result.stopped or result.timed_out or lease.stop_requested()):
                lease.checked(('kill', '--signal', 'USR1', cid))
                # Signal delivery precedes drain completion. Poll a root-only
                # receipt; this never repeats the untrusted command.
                deadline = time.monotonic() + 5
                while True:
                    ready = lease.command(('exec', cid, 'python3', '-I', '-c',
                        "from pathlib import Path;assert Path('/run/ccb/drained').read_text()=='drained'"))
                    if ready.returncode == 0:
                        break
                    if time.monotonic() >= deadline:
                        raise SandboxError(ErrorCode.CLEANUP, 'namespace descendants 未確認釋放')
                archive = request.scratch / 'result.tar'
                size, overflow, capture_errors = 0, threading.Event(), []
                with archive.open('xb') as stream:
                    def capture(label, chunk):
                        nonlocal size
                        if label == 'stdout':
                            size += len(chunk)
                            if size > MAX_BYTES + 16 * 1024 * 1024:
                                overflow.set()
                                lease.cancelled.set()
                            elif not overflow.is_set():
                                try:
                                    stream.write(chunk)
                                except OSError as exc:
                                    capture_errors.append(exc)
                                    lease.cancelled.set()
                    lease.checked(('exec', cid, 'python3', '-I', WARDEN, 'export', str(request.workspace)),
                                  on_chunk=capture, timeout=30, output_bytes=1024)
                if overflow.is_set():
                    raise SandboxError(ErrorCode.DENIED, 'container archive 超過上限')
                if capture_errors:
                    raise SandboxError(ErrorCode.START, 'container archive 寫入失敗')
                files, dirs = workspace.decode(archive)
                lease.cleanup()
                workspace.publish(files, dirs, stage_parent=request.scratch)
            return dataclasses.replace(result, stopped=result.stopped or lease.stop_requested(),
                                       elapsed=time.monotonic() - started)
        finally:
            lease.body_done = True
            lease.cleanup()
