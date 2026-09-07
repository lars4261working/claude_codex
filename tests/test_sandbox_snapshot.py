"""Host-side publication adversaries; no container dependency."""
import io
import os
from pathlib import Path
import tarfile
import tempfile
import threading
import time
import unittest
from unittest import mock

from ccb.agent.process_sandbox import ScratchLease
from ccb.agent.process_sandbox.contracts import SandboxError
from ccb.agent.process_sandbox.snapshot import File, WorkspaceCopy, inventory, read_archive


class SnapshotTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.root = self.base / 'workspace'
        self.root.mkdir()
        (self.root / 'a').write_text('old')
        (self.root / '.git').mkdir()
        (self.root / '.git/HEAD').write_text('private')
        self.protected = (self.root / '.git',)

    def copy(self):
        return WorkspaceCopy(self.root, self.protected)

    def test_publish_add_edit_delete_and_preserve_protected(self):
        original_inode = (self.root / 'a').stat().st_ino
        c = self.copy()
        c.publish({('a',): File(b'new', 0o640), ('d','b'): File(b'added', 0o644)}, {(), ('d',)})
        self.assertEqual((self.root / 'a').read_text(), 'new')
        self.assertNotEqual((self.root / 'a').stat().st_ino, original_inode)
        self.assertEqual((self.root / '.git/HEAD').read_text(), 'private')
        self.copy().publish({}, {()})
        self.assertFalse((self.root / 'a').exists())
        self.assertFalse((self.root / 'd').exists())

    def test_links_and_special_files_cannot_enter_snapshot(self):
        outside = self.base / 'outside'; outside.write_text('keep')
        for create in (lambda p: p.symlink_to(outside), lambda p: os.link(outside,p), lambda p: os.mkfifo(p)):
            p = self.root / 'alias'; create(p)
            with self.assertRaises(SandboxError): self.copy()
            p.unlink()
        self.assertEqual(outside.read_text(),'keep')

    def test_read_root_inside_protected_tree_is_refused_before_reads(self):
        child=self.root/'.git/private';child.mkdir();(child/'secret').write_text('private')
        for root in (self.root/'.git',child):
            with mock.patch('ccb.agent.process_sandbox.snapshot.os.open',side_effect=AssertionError('must not read')) as opened:
                with self.assertRaisesRegex(SandboxError,'受保護'):
                    inventory(root,protected=self.protected)
                opened.assert_not_called()

    def test_concurrent_hardlink_symlink_and_edit_refuse_publication(self):
        outside = self.base / 'outside'; outside.write_text('keep')
        for mode in ('hardlink', 'symlink', 'edit'):
            c = self.copy(); target = self.root / 'a'; target.unlink()
            if mode == 'hardlink': os.link(outside,target)
            elif mode == 'symlink': target.symlink_to(outside)
            else: target.write_text('user edit')
            with self.assertRaises(SandboxError): c.publish({('a',):File(b'bad',0o644)}, {()})
            self.assertEqual(outside.read_text(),'keep')
            target.unlink();target.write_text('old')

    def test_renamed_ancestor_and_cancel_are_conflicts(self):
        c = self.copy(); self.root.rename(self.base/'moved'); self.root.mkdir()
        with self.assertRaises(SandboxError): c.publish({}, {()})
        self.assertEqual((self.base/'moved/a').read_text(),'old')
        with self.assertRaises(SandboxError):
            WorkspaceCopy(self.root, (), cancelled=lambda:True).publish({}, {()})

    def test_second_file_failure_rolls_back_prior_change(self):
        (self.root/'b').write_text('old b'); c=self.copy()
        replace=os.replace
        def fail_second(src,dst,**kwargs):
            if dst=='b': raise OSError('injected publication failure')
            return replace(src,dst,**kwargs)
        with mock.patch('ccb.agent.process_sandbox.snapshot.os.replace',side_effect=fail_second):
            with self.assertRaises(OSError):
                c.publish({('a',):File(b'new',0o644),('b',):File(b'new b',0o644)}, {()})
        self.assertEqual((self.root/'a').read_text(),'old')
        self.assertEqual((self.root/'b').read_text(),'old b')

    def test_rollback_preserves_a_newer_host_edit(self):
        (self.root/'b').write_text('old b'); c=self.copy(); replace=os.replace
        def fail_second(src,dst,**kwargs):
            if dst=='b':
                (self.root/'a').write_text('new user edit')
                raise OSError('injected')
            return replace(src,dst,**kwargs)
        with mock.patch('ccb.agent.process_sandbox.snapshot.os.replace',side_effect=fail_second):
            with self.assertRaises(OSError): c.publish({('a',):File(b'new',0o644),('b',):File(b'new',0o644)}, {()})
        self.assertEqual((self.root/'a').read_text(),'new user edit')

    def test_archive_refuses_escape_links_duplicates_protected_and_conflicts(self):
        cases=[('../outside',tarfile.REGTYPE),('/outside',tarfile.REGTYPE),
               ('link',tarfile.SYMTYPE),('hard',tarfile.LNKTYPE),('fifo',tarfile.FIFOTYPE),
               ('.git/HEAD',tarfile.REGTYPE)]
        for name,kind in cases:
            archive=self.base/'bad.tar'
            with tarfile.open(archive,'w') as t:
                item=tarfile.TarInfo(name);item.type=kind;item.linkname='../outside';t.addfile(item)
            with self.assertRaises(SandboxError): read_archive(archive,protected=[('.git',)])
        for names in (('a','a'),('a','a/b')):
            with tarfile.open(archive,'w') as t:
                for name in names:t.addfile(tarfile.TarInfo(name))
            with self.assertRaises(SandboxError):read_archive(archive)

    def test_byte_bound_and_actual_readback(self):
        with mock.patch('ccb.agent.process_sandbox.snapshot.MAX_FILE_BYTES',2):
            with self.assertRaises(SandboxError):self.copy()
        f,d=inventory(self.root,protected=self.protected)
        self.assertEqual(f[('a',)].data,b'old')
        self.assertEqual(set(d),{()})

    def test_scratch_waits_for_children_and_reports_worker_before_settlement(self):
        released=threading.Event(); job=mock.Mock(children_ready=released.is_set)
        lease=ScratchLease();p=lease.acquire();lease.release_after(job)
        self.assertTrue(p.exists());self.assertFalse(lease.report().released)
        released.set();lease._worker.join(2)
        self.assertTrue(lease.report().released);self.assertFalse(p.exists())

    def test_scratch_cleanup_failure_is_retryable(self):
        lease=ScratchLease();lease.acquire();job=mock.Mock(children_ready=lambda:True)
        with mock.patch('ccb.agent.process_sandbox.shutil.rmtree',side_effect=OSError('busy')):
            lease.release_after(job);lease._worker.join(2)
        self.assertFalse(lease.report().released)
        lease.release_after(job);lease._worker.join(2)
        self.assertTrue(lease.report().released)
