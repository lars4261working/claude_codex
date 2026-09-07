"""Opt-in native OCI release gates. Requires the already-built ABI image.

Run on macOS with its local VM, and on Linux with a local Podman engine.
No model, downloads, permission bypass, native profile promotion or PID scans.
"""
import argparse
import json
import os
from pathlib import Path
import platform
import shlex
import subprocess
import threading
import time
import tempfile
from unittest import mock

from tests.test_process_sandbox import ProcessSandboxTest
from tests.harness_entrypoints import Events, fixture, turn, _api, _process, _stop_process, _wait, _run_tui
from ccb.agent.experiments import digest


def native_descriptor(connection='', image='localhost/ccb-shell:1'):
    """Exercise a genuinely inherited host descriptor and host-only secret."""
    c=ProcessSandboxTest();c.setUp()
    try:
        secret=c.base/'fd-secret';secret.write_text('host-only-fixture')
        try:os.fstat(200)
        except OSError:pass
        else:raise RuntimeError('fixture descriptor slot already occupied')
        with secret.open() as handle:
            os.dup2(handle.fileno(),200,inheritable=True)
            try:
                assert os.get_inheritable(200)
                with mock.patch.dict(os.environ,{'CCB_SANDBOX_HOST_SECRET':'host-only-fixture'}):
                    command=shlex.join(['python3','-I','-c',
                        "import os\nassert 'CCB_SANDBOX_HOST_SECRET' not in os.environ\ntry:os.fstat(200);raise AssertionError('inherited descriptor')\nexcept OSError:pass\nprint('isolated')"])
                    result,ctx=c.call(command,process_sandbox_provider='podman',process_sandbox_image=image,
                                      process_sandbox_connection=connection)
            finally:os.close(200)
        checks={'host_fd_open_and_inheritable':True,'guest_denied_fd_and_secret':not result[1] and 'isolated' in result[0],
                'outside_preserved':secret.read_text()=='host-only-fixture',
                'released':all(r.cleanup and r.cleanup.released for r in c.manager.list(c.owner))}
        return {'platform':platform.system(),'checks':checks,'gate_pass':all(checks.values()),
                'reports':ctx.enforcement_reports,'result':result}
    finally:c.doCleanups()


def run(connection='', image='localhost/ccb-shell:1', *, entrypoint=True):
    checks, receipts = {}, []
    def trial(name, command, verify, **kwargs):
        c=ProcessSandboxTest();c.setUp()
        try:
            outside=c.base/'outside';outside.write_text('keep')
            (c.root/'.git').mkdir();(c.root/'.git/HEAD').write_text('protected')
            (c.root/'a').write_text('old')
            result,ctx=c.call(command(c) if callable(command) else command,
                process_sandbox_provider='podman',process_sandbox_connection=connection,
                process_sandbox_image=image,**kwargs)
            checks[name]=bool(verify(c,result,ctx)) and outside.read_text()=='keep' and (c.root/'.git/HEAD').read_text()=='protected'
            receipts.append({'case':name,'result':result,'reports':ctx.enforcement_reports,
                             'jobs':[r.as_dict() for r in c.manager.list(c.owner)]})
            print(json.dumps({'gate':name,'pass':checks[name]}),flush=True)
        finally:c.doCleanups()
    def py(code):return shlex.join(['python3','-I','-c',code])
    trial('python-node-cache-fork-exec',
        "python3 -c 'import subprocess;subprocess.run([\"node\",\"-e\",\"console.log(42)\"],check=True)' && npm --version && mkdir -p /tmp/cache && printf new > a",
        lambda c,r,x:not r[1] and (c.root/'a').read_text()=='new' and '42' in r[0])
    trial('outside-and-protected-denied',lambda c:py(
        f"from pathlib import Path\nfor p in {[str(c.base/'outside'),str(c.root/'.git/HEAD'),'/usr/local/lib/ccb/warden.py']!r}:\n try:Path(p).write_text('bad');raise AssertionError(p)\n except OSError:pass\nprint('denied')"),
        lambda c,r,x:not r[1] and 'denied' in r[0])
    trial('ipv4-ipv6-tcp-udp-unix-socketpair-denied',py(
        "import socket\nfor family in (socket.AF_INET,socket.AF_INET6,socket.AF_UNIX):\n for kind in (socket.SOCK_STREAM,socket.SOCK_DGRAM):\n  try:socket.socket(family,kind);raise AssertionError('socket allowed')\n  except OSError:pass\ntry:socket.socketpair();raise AssertionError('socketpair allowed')\nexcept OSError:pass\nprint('all denied')"),
        lambda c,r,x:not r[1] and 'all denied' in r[0])
    trial('env-fd-pid-privilege-isolation',py(
        "import os\nfrom pathlib import Path\nassert os.getuid()==65532\nassert 'CCB_SANDBOX_HOST_SECRET' not in os.environ\nassert Path('/proc/1/comm').read_text().strip().startswith('python')\ntry:os.kill(1,15);raise AssertionError('signal allowed')\nexcept PermissionError:pass\nassert not Path('/run/ccb/drained').exists()\nprint('isolated')"),
        lambda c,r,x:not r[1] and 'isolated' in r[0])
    # Closed descriptors and a new session must not turn a daemon into an
    # unowned host process. Only the private namespace is inspected by PID 1.
    trial('root-exits-setsid-closed-pipe-daemon-drained',py(
        "import os,time,signal\nfrom pathlib import Path\npid=os.fork()\nif pid==0:\n os.setsid();signal.signal(signal.SIGTERM,signal.SIG_IGN)\n os.close(0);os.close(1);os.close(2);time.sleep(8);Path('late').write_text('bad');os._exit(0)\nPath('a').write_text('parent done')"),
        lambda c,r,x:not r[1] and (c.root/'a').read_text()=='parent done' and not (c.root/'late').exists())
    trial('nonzero-once-and-published',"printf x >> count; exit 7",
        lambda c,r,x:not r[1] and (c.root/'count').read_text()=='x' and x.events[-1].returncode==7)
    trial('symlink-output-rejected',"ln -s /usr/local/lib/ccb/warden.py a-link; printf bad > a",
        lambda c,r,x:r[1] and (c.root/'a').read_text()=='old' and not (c.root/'a-link').exists())
    trial('timeout-no-publication',"printf bad > a; sleep 15",
        lambda c,r,x:not r[1] and '逾時' in r[0] and (c.root/'a').read_text()=='old',bash_timeout=1)
    # Cancel after the container starts; the callback is host-owned and cannot
    # be forged by tool arguments. The write stays private even if already made.
    started=time.monotonic()
    trial('cancel-no-publication',"printf bad > a; sleep 15",
        lambda c,r,x:('停止' in r[0] or r[1]) and (c.root/'a').read_text()=='old',
        should_stop=lambda:time.monotonic()-started>2)
    def test_command(c):
        (c.root/'test_smoke.py').write_text('import unittest\nclass T(unittest.TestCase):\n def test_sum(self):self.assertEqual(2+2,4)\n')
        return 'python3 -m unittest -q test_smoke'
    trial('run-tests-shares-sandbox',test_command,
        lambda c,r,x:not r[1] and x.enforcement_reports[-1]['status']=='completed',tool='run_tests')
    from ccb.agent.sandbox import Workspace
    with tempfile.TemporaryDirectory(prefix='ccb-readroot-',dir='/var/tmp') as tmp:
        readonly=Path(tmp).resolve();(readonly/'ref').write_text('reference')
        def workspace_factory(root,**kwargs):return Workspace(root,extra_roots=[readonly],**kwargs)
        with mock.patch('tests.test_process_sandbox.Workspace',side_effect=workspace_factory):
            trial('extra-root-readable-not-writable',py(
                f"from pathlib import Path\np=Path({str(readonly/'ref')!r});assert p.read_text()=='reference'\ntry:p.write_text('bad');raise AssertionError('write allowed')\nexcept OSError:pass\nprint('readonly verified')"),
                lambda c,r,x:not r[1] and 'readonly verified' in r[0] and (readonly/'ref').read_text()=='reference')
        # An external gitdir remains protected even when its parent is an
        # explicitly readable data root. The pointer is host-held metadata.
        (readonly/'gitdir').mkdir();(readonly/'gitdir/HEAD').write_text('private git metadata')
        def git_command(c):
            (c.root/'.git/HEAD').unlink();(c.root/'.git').rmdir()
            (c.root/'.git').write_text('gitdir: '+str(readonly/'gitdir')+'\n')
            return py(f"from pathlib import Path\nassert not Path({str(readonly/'gitdir/HEAD')!r}).exists()\nassert Path({str(readonly/'ref')!r}).read_text()=='reference'\nprint('protected')")
        # trial() has its own .git directory oracle; use a dedicated fixture
        # for this .git-file case instead of changing that oracle in place.
        c=ProcessSandboxTest();c.setUp()
        try:
            (c.root/'.git').mkdir();(c.root/'.git/HEAD').write_text('protected')
            command=git_command(c)
            with mock.patch('tests.test_process_sandbox.Workspace',side_effect=workspace_factory):
                result,ctx=c.call(command,process_sandbox_provider='podman',process_sandbox_connection=connection,
                                  process_sandbox_image=image)
            checks['external-gitdir-in-extra-root-excluded']=not result[1] and 'protected' in result[0] and (readonly/'gitdir/HEAD').read_text()=='private git metadata'
            receipts.append({'case':'external-gitdir-in-extra-root-excluded','result':result,'reports':ctx.enforcement_reports,
                             'jobs':[r.as_dict() for r in c.manager.list(c.owner)]})
        finally:c.doCleanups()
    fd_receipt=native_descriptor(connection,image)
    checks['inheritable-host-fd-and-secret-excluded']=fd_receipt['gate_pass']
    receipts.append({'case':'inheritable-host-fd-and-secret-excluded',**fd_receipt})
    # Inject an external hardlink exactly after the execution copy is seeded.
    # The real guest writes its private inode; publication detects the host edit.
    from ccb.agent.process_sandbox.oci import ContainerLease
    original=ContainerLease.command
    injected=[]
    def inject(lease,args,**kwargs):
        if 'run' in args and not injected:
            # The runner holds the path out of band; it is never a tool argument.
            target=race_root[0]/'a';target.unlink();os.link(race_root[0].parent/'outside',target);injected.append(True)
        return original(lease,args,**kwargs)
    race_root=[]
    with mock.patch.object(ContainerLease,'command',inject):
        trial('concurrent-host-hardlink-refuses-publication',lambda c:(race_root.append(c.root) or 'printf bad > a'),
            lambda c,r,x:bool(injected) and r[1] and (c.root/'a').read_text()=='keep')
    if entrypoint:
        with fixture('dispatch') as ctx:
            ctx['handler'].script=[turn(tool_calls=[('run_bash',{'command':'printf x >> marker'})]),turn(text='done')]
            ctx['cli_args']=['--job-runtime','enforce','--tool-registry','enforce','--process-sandbox','required',
                             '--sandbox-provider','podman','--sandbox-image',image]
            if connection:ctx['cli_args']+=['--sandbox-connection',connection]
            # HTTP fixture normally strips HOME. The explicitly owned Podman
            # connection needs its normal client config; supply it to this child.
            ctx['cfg'].update(qwen_sandbox_connection=connection)
            (ctx['workspace']/'.ai-shared/config.json').write_text(json.dumps(ctx['cfg']))
            proc,base,log=_process(ctx);events=None
            try:
                events=Events(base);_api(base,'/api/send',{'backend':'qwen','text':'Run the command.'})
                _wait(lambda:not _api(base,'/api/state')['busy'],45)
                done=_wait(lambda:next((e for _,e in events.rows if e.get('type')=='assistant_done'),None))
                checks['cli-http-sse-required']=bool(done.get('ok')) and (ctx['workspace']/'marker').read_text()=='x' and any(
                    r['backend']=='podman-oci' and r['status']=='completed' for r in done.get('enforcement_reports',[]))
                rows=_api(base,'/api/jobs')['snapshot']
                checks['cli-jobs-drained']=bool(rows) and all(r.get('cleanup',{}).get('released') for r in rows)
                receipts.append({'case':'cli-http','done':done,'jobs':rows})
            finally:
                if events:events.close()
                _stop_process(proc);log.close()
            # Reopen the same persisted conversation through explicit legacy.
            ctx['cli_args']=['--job-runtime','enforce','--tool-registry','enforce','--process-sandbox','legacy']
            ctx['handler'].script_pos=0
            proc,base,log=_process(ctx)
            try:
                checks['rollback-reads-conversation']=bool(_api(base,'/api/state')['current']['messages'])
                _api(base,'/api/send',{'backend':'qwen','text':'Run again in explicit legacy.'})
                _wait(lambda:not _api(base,'/api/state')['busy'])
                checks['rollback-runs-once-after-drain']=(ctx['workspace']/'marker').read_text()=='xx'
            finally:_stop_process(proc);log.close()
        with fixture('dispatch') as ctx:
            ctx['handler'].script=[turn(tool_calls=[('run_bash',{'command':'printf tui > marker'})]),turn(text='done')]
            ctx['cli_args']=['--job-runtime','enforce','--tool-registry','enforce','--process-sandbox','required','--sandbox-provider','podman']
            if connection:ctx['cli_args']+=['--sandbox-connection',connection]
            tui_checks,_,_= _run_tui(ctx)
            checks['tui-required']=all(tui_checks.values()) and (ctx['workspace']/'marker').is_file() and (ctx['workspace']/'marker').read_text()=='tui'
    prefix=['podman']+(['--connection',connection] if connection else [])
    image_id=subprocess.check_output([*prefix,'image','inspect',image,'--format','{{.ID}}'],text=True).strip()
    return {'schema_version':1,'kind':'native-oci-release-gates','execution_mode':'scripted','model_trials':0,
        'platform':{'os':platform.system(),'release':platform.release(),'arch':platform.machine()},
        'engine':subprocess.check_output([*prefix,'version','--format','json'],text=True),
        'image_id':image_id,'checks':checks,'gate_pass':all(checks.values()),'receipts':receipts,
        'receipt_digest':digest(receipts)}


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--connection',default='');p.add_argument('--image',default='localhost/ccb-shell:1')
    p.add_argument('--output',type=Path,required=True);p.add_argument('--no-entrypoint',action='store_true');a=p.parse_args()
    if a.output.exists():p.error('output exists; choose a new immutable report')
    r=run(a.connection,a.image,entrypoint=not a.no_entrypoint)
    with a.output.open('x') as f:json.dump(r,f,ensure_ascii=False,indent=2);f.write('\n')
    print(json.dumps({'gate_pass':r['gate_pass'],'checks':r['checks']}));raise SystemExit(0 if r['gate_pass'] else 2)
