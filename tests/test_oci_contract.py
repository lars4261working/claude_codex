"""Failure ownership and native admission policy without engine dependencies."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from ccb.agent.process_sandbox.oci import ContainerLease, PodmanProvider, LABEL
from ccb.agent.process_sandbox.contracts import SandboxError
from ccb.jobs.manager import JobManager, ResourceLease
from ccb.jobs.records import JobState
from tests import test_process_sandbox as fixtures


class OciContractTest(unittest.TestCase):
    def test_owner_mismatch_holds_job_until_explicit_cleanup_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager=JobManager(Path(tmp),mode='enforce',cleanup_deadline=.03)
            try:
                owner=manager.owner('fixture','turn');job=manager.begin(owner,'sandbox')
                lease=ContainerLease(None,'owned-name','owner-token',Path(tmp),None)
                lease.acquired=lease.body_done=True;lease.cid='a'*64
                state={'exists':True,'label':'another-owner'}
                lease.command=lambda *a,**k:SimpleNamespace(returncode=0 if state['exists'] else 1)
                def checked(args,**kwargs):
                    if args[0]=='inspect':return json.dumps({'Id':lease.cid,'Labels':{LABEL:state['label']}})
                    if args[0]=='rm':state['exists']=False;return ''
                    raise AssertionError(args)
                lease.checked=checked
                job.attach(ResourceLease('container',lease.report,lease.cancel))
                with self.assertRaisesRegex(SandboxError,'owner identity'):lease.cleanup()
                job.finish();row=job.wait(.1)
                self.assertEqual(row.state,JobState.CLEANUP_FAILED)
                self.assertFalse(row.cleanup.released)
                self.assertTrue(state['exists'])
                state['label']='owner-token'
                self.assertTrue(manager.retry_cleanup(owner,job.id))
                row=job.wait(2)
                self.assertTrue(row.cleanup.released)
                self.assertFalse(state['exists'])
            finally:manager.shutdown(2)

    def test_engine_error_is_not_container_absence(self):
        lease=ContainerLease(None,'name','token',Path('/tmp'),None)
        lease.acquired=True
        lease.command=lambda *a,**k:SimpleNamespace(returncode=125)
        with self.assertRaisesRegex(SandboxError,'無法確認'):lease.cleanup()
        self.assertFalse(lease.report().released)
        lease.command=lambda *a,**k:SimpleNamespace(returncode=1)
        lease.cleanup();self.assertTrue(lease.report().released)

    def test_reserved_read_roots_cannot_replace_image_control_code(self):
        c=fixtures.ProcessSandboxTest();c.setUp()
        try:
            import dataclasses
            p=object.__new__(PodmanProvider)
            p.probe=mock.Mock(side_effect=AssertionError('must refuse before probe'))
            for root in ('/usr/local/lib/ccb','/proc','/run','/tmp'):
                with self.assertRaises(SandboxError):p.plan(dataclasses.replace(c.request(),read_roots=(Path(root),)))
            p.probe.assert_not_called()
        finally:c.doCleanups()

    def test_network_profile_removes_alternate_socket_entrypoints(self):
        # Assert the emitted policy, including syscall multiplexors which are
        # otherwise easy to miss when testing only 64-bit socket wrappers.
        c=fixtures.ProcessSandboxTest();c.setUp()
        try:
            p=object.__new__(PodmanProvider);p.prefix=['/usr/bin/true'];p.executable=Path('/usr/bin/true')
            p.probe=lambda scratch:('a'*64,'fixture','arm64')
            plan=p.plan(c.request())
            path=next(a.split('=',2)[2] for a in plan.argv if a.startswith('--security-opt=seccomp='))
            policy=json.loads(Path(path).read_text())
            allowed={n for r in policy['syscalls'] if r['action']=='SCMP_ACT_ALLOW' for n in r['names']}
            self.assertTrue(allowed.isdisjoint({'socket','socketpair','socketcall','io_uring_setup','io_uring_enter','io_uring_register'}))
            self.assertEqual(policy['defaultAction'],'SCMP_ACT_ERRNO')
        finally:c.doCleanups()
