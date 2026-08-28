"""Adversarial tests for writable-worker tool/process isolation."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from ccb.agent.git_safety import safe_git_env
from ccb.agent.sandbox import Workspace
from ccb.agent.tools import ToolContext, _worker_python_argv, execute
from ccb.agent.workers import GitAdapter


def _git(root: Path, *argv: str) -> str:
    proc = subprocess.run(
        ["git", *argv], cwd=root, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=True)
    return proc.stdout


def _repo(root: Path, content: str) -> None:
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "security-tests@example.invalid")
    _git(root, "config", "user.name", "ccb security tests")
    (root / "safe.txt").write_text(content, encoding="utf-8")
    _git(root, "add", "--", ".")
    _git(root, "commit", "-qm", "base")


class WritableWorkerSecurityTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="ccb-worker-security-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    @staticmethod
    def _worker_ctx(root: Path, *, scopes=None, should_stop=None) -> ToolContext:
        return ToolContext(
            Workspace(root, permission="workspace-write",
                      write_scopes=scopes, deny_git_admin=True),
            allowed_tools=frozenset({
                "read_file", "list_dir", "glob_files", "search_text",
                "write_file", "edit_file", "apply_patch",
                "git_status", "git_diff", "run_tests",
            }),
            worker_mode=True, should_stop=should_stop,
        )

    def test_git_environment_cannot_redirect_worker_apply_to_main(self):
        main = self.root / "main"
        worker = self.root / "worker"
        _repo(main, "MAIN\n")
        _repo(worker, "WORKER\n")
        ctx = self._worker_ctx(worker, scopes=["safe.txt"])
        patch = (
            "diff --git a/safe.txt b/safe.txt\n"
            "--- a/safe.txt\n"
            "+++ b/safe.txt\n"
            "@@ -1 +1 @@\n"
            "-WORKER\n"
            "+CHANGED\n"
        )
        hostile = {
            "GIT_DIR": str(main / ".git"),
            "GIT_WORK_TREE": str(main),
            "GIT_INDEX_FILE": str(main / ".git" / "index"),
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "core.worktree",
            "GIT_CONFIG_VALUE_0": str(main),
        }
        with mock.patch.dict(os.environ, hostile, clear=False):
            output, failed = execute(ctx, "apply_patch", {"patch": patch})
        self.assertFalse(failed, output)
        self.assertEqual((worker / "safe.txt").read_text(), "CHANGED\n")
        self.assertEqual((main / "safe.txt").read_text(), "MAIN\n")
        self.assertEqual(_git(main, "status", "--porcelain"), "")

    def test_all_inherited_git_environment_is_scrubbed_for_both_adapters(self):
        repo = self.root / "repo"
        _repo(repo, "SAFE\n")
        trace = self.root / "outside-trace.log"
        trace2 = self.root / "outside-trace2.log"
        hostile = {
            "GIT_DIR": "/outside/repo",
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "core.worktree",
            "GIT_CONFIG_VALUE_0": "/outside/worktree",
            "GIT_CONFIG_SYSTEM": "/outside/system-config",
            "GIT_CONFIG_GLOBAL": "/outside/global-config",
            "GIT_EXEC_PATH": "/outside/exec",
            "GIT_TRACE": str(trace),
            "GIT_TRACE2_EVENT": str(trace2),
        }
        with mock.patch.dict(os.environ, hostile, clear=False):
            tool_env = safe_git_env()
            adapter = GitAdapter(repo)
            core_env = adapter._env()
            adapter.identity()
            output, failed = execute(
                self._worker_ctx(repo, scopes=["safe.txt"]), "git_status", {})
        self.assertFalse(failed, output)
        self.assertFalse(trace.exists())
        self.assertFalse(trace2.exists())
        for env in (tool_env, core_env):
            for key in hostile:
                if key == "GIT_CONFIG_GLOBAL":
                    self.assertEqual(env[key], "/dev/null")
                else:
                    self.assertNotIn(key, env)
            self.assertEqual(env["GIT_CONFIG_NOSYSTEM"], "1")
            self.assertEqual(env["GIT_NO_REPLACE_OBJECTS"], "1")

    def test_git_admin_symlink_and_special_files_never_enter_worker_output(self):
        workspace = self.root / "checkout"
        workspace.mkdir()
        external = self.root / "outside-secret.txt"
        secret = "NEVER-LEAK-MAIN-GIT-PATH"
        external.write_text(secret, encoding="utf-8")
        (workspace / ".git").write_text(
            f"gitdir: {self.root}/main/.git/worktrees/worker\n",
            encoding="utf-8")
        os.symlink(workspace / ".git", workspace / "admin-link")
        os.symlink(external, workspace / "leak.txt")
        os.mkfifo(workspace / "blocked.fifo")
        (workspace / "normal.txt").write_text("ordinary\n", encoding="utf-8")
        ctx = self._worker_ctx(workspace, scopes=["normal.txt"])

        output, failed = execute(ctx, "read_file", {"path": ".git"})
        self.assertTrue(failed)
        self.assertIn("control", output)
        output, failed = execute(ctx, "read_file", {"path": "admin-link"})
        self.assertTrue(failed)
        self.assertIn("control", output)
        output, failed = execute(
            ctx, "write_file", {"path": "admin-link", "content": "PWNED"})
        self.assertTrue(failed)
        self.assertIn("control", output)
        output, failed = execute(ctx, "read_file", {"path": "leak.txt"})
        self.assertTrue(failed)
        self.assertNotIn(secret, output)

        searched, failed = execute(ctx, "search_text", {"pattern": "NEVER-LEAK"})
        self.assertFalse(failed, searched)
        self.assertNotIn(secret, searched)
        listed, failed = execute(ctx, "list_dir", {"path": "."})
        self.assertFalse(failed, listed)
        self.assertNotIn(".git", listed)
        self.assertIn("symlink，未跟隨", listed)
        self.assertIn("special file，未讀取", listed)
        globbed, failed = execute(ctx, "glob_files", {"pattern": "*"})
        self.assertFalse(failed, globbed)
        self.assertNotIn("leak.txt", globbed)
        self.assertNotIn("admin-link", globbed)
        self.assertNotIn("blocked.fifo", globbed)

        control_ctx = self._worker_ctx(workspace, scopes=["src/"])
        output, failed = execute(control_ctx, "write_file", {
            "path": "src/.gitattributes", "content": "*.txt filter=evil\n"})
        self.assertTrue(failed)
        self.assertIn("control", output)

    def test_worker_search_treats_regex_as_literal_and_cannot_backtrack(self):
        workspace = self.root / "checkout"
        workspace.mkdir()
        (workspace / "input.txt").write_text("a" * 200_000 + "X\n",
                                             encoding="utf-8")
        ctx = self._worker_ctx(workspace, scopes=["input.txt"])
        before = time.monotonic()
        output, failed = execute(ctx, "search_text", {"pattern": "(a+)+$"})
        elapsed = time.monotonic() - before
        self.assertFalse(failed, output)
        self.assertIn("找不到符合", output)
        self.assertLess(elapsed, 0.5)

    def test_worker_tests_fail_closed_without_verified_macos_sandbox(self):
        workspace = self.root / "checkout"
        workspace.mkdir()
        ctx = self._worker_ctx(workspace, scopes=["test_sample.py"])
        scenarios = (
            ("non-darwin", "linux", True),
            ("missing-sandbox-exec", "darwin", False),
        )
        for label, platform, sandbox_exists in scenarios:
            with self.subTest(label=label), \
                    mock.patch("ccb.agent.tools.sys.platform", platform), \
                    mock.patch("ccb.agent.tools.Path.is_file",
                               return_value=sandbox_exists), \
                    mock.patch("ccb.agent.tools.subprocess.Popen") as popen:
                output, failed = execute(
                    ctx, "run_tests", {"command": "python3 -m unittest"})
            self.assertTrue(failed, output)
            self.assertIn("fail closed", output)
            popen.assert_not_called()

    def test_worker_tests_reject_custom_environment_without_execution(self):
        workspace = self.root / "checkout"
        workspace.mkdir()
        ctx = self._worker_ctx(workspace, scopes=["test_sample.py"])
        marker = "worker-env-must-not-leak"
        with mock.patch("ccb.agent.tools.subprocess.Popen") as popen:
            output, failed = execute(ctx, "run_tests", {
                "command": f"CUSTOM_SECRET={marker} python3 -m unittest",
            })
        self.assertTrue(failed, output)
        self.assertIn("不接受自訂環境變數", output)
        self.assertNotIn(marker, output)
        popen.assert_not_called()

    def test_worker_tests_reject_non_python_runner_without_execution(self):
        workspace = self.root / "checkout"
        workspace.mkdir()
        ctx = self._worker_ctx(workspace, scopes=["package.json"])
        with mock.patch("ccb.agent.tools.sys.platform", "darwin"), \
                mock.patch("ccb.agent.tools.Path.is_file", return_value=True), \
                mock.patch("ccb.agent.tools.subprocess.Popen") as popen:
            output, failed = execute(
                ctx, "run_tests", {"command": "npm test"})
        self.assertTrue(failed, output)
        self.assertIn("只允許 Python unittest/pytest", output)
        popen.assert_not_called()

    def test_worker_pytest_runner_uses_canonical_python_module(self):
        python = str(Path(sys.executable).resolve())
        self.assertEqual(
            _worker_python_argv(["pytest", "-q", "tests/test_sample.py"]),
            [python, "-m", "pytest", "-q", "tests/test_sample.py"],
        )
        self.assertEqual(
            _worker_python_argv(["py.test", "-x"]),
            [python, "-m", "pytest", "-x"],
        )

    @unittest.skipUnless(sys.platform == "darwin", "requires macOS sandbox-exec")
    def test_worker_python_tests_cannot_write_main_use_network_spawn_or_read_secret_env(self):
        workspace = self.root / "checkout"
        workspace.mkdir()
        outside = self.root / "main-marker.txt"
        outside.write_text("UNCHANGED\n", encoding="utf-8")
        (workspace / ".git").write_text("SECRET-GITDIR\n", encoding="utf-8")
        (workspace / "safe.txt").write_text("UNCHANGED\n", encoding="utf-8")
        test_file = workspace / "test_escape.py"
        test_file.write_text(
            "import os, socket, subprocess, tempfile, unittest\n"
            "from pathlib import Path\n"
            "class Isolation(unittest.TestCase):\n"
            " def test_filesystem(self):\n"
            f"  with self.assertRaises(PermissionError): Path({str(outside)!r}).write_text('PWNED')\n"
            f"  with self.assertRaises(PermissionError): Path({str(outside)!r}).read_text()\n"
            "  with self.assertRaises(PermissionError): Path('safe.txt').write_text('PWNED')\n"
            "  with tempfile.NamedTemporaryFile() as handle: handle.write(b'allowed')\n"
            " def test_git_admin(self):\n"
            "  with self.assertRaises(PermissionError): Path('.git').read_text()\n"
            " def test_external_reads(self):\n"
            "  for path in ('/private/etc/hosts', '/Library/Keychains/System.keychain'):\n"
            # 不先用 exists() 探測：sandbox-exec 連 stat() 都擋，而 Path.exists()
            # 只吞 ENOENT/ENOTDIR/EBADF/ELOOP，EPERM 會直接往外拋，探測本身就先炸
            # 了。直接讀，兩種例外都代表讀不到——沙箱擋下，或檔案本來就不在。
            "   with self.assertRaises((PermissionError, FileNotFoundError)):"
            " Path(path).read_bytes()\n"
            "  with self.assertRaises(PermissionError): list(Path('/usr/local').iterdir())\n"
            " def test_environment(self):\n"
            "  self.assertNotIn('HF_TOKEN', os.environ)\n"
            " def test_network(self):\n"
            "  with self.assertRaises(PermissionError): socket.socket().connect(('127.0.0.1', 9))\n"
            " def test_spawn(self):\n"
            "  with self.assertRaises(PermissionError): subprocess.run(['/bin/echo', 'PWNED'])\n"
            "  if hasattr(os, 'fork'):\n"
            "   with self.assertRaises(PermissionError): os.fork()\n"
            "if __name__ == '__main__': unittest.main()\n",
            encoding="utf-8")
        ctx = self._worker_ctx(workspace, scopes=["test_escape.py"])
        with mock.patch.dict(os.environ, {"HF_TOKEN": "must-not-cross-boundary"}):
            output, failed = execute(
                ctx, "run_tests", {"command": "python3 test_escape.py -v"})
        self.assertFalse(failed, output)
        self.assertIn("exit=0", output)
        self.assertEqual(outside.read_text(), "UNCHANGED\n")
        self.assertTrue(ctx.events[-1].ok)

    @unittest.skipUnless(sys.platform == "darwin", "requires macOS sandbox-exec")
    def test_worker_test_output_is_drained_with_a_hard_memory_bound(self):
        workspace = self.root / "checkout"
        workspace.mkdir()
        (workspace / "test_output.py").write_text(
            "import unittest\n"
            "print('X' * 2000000)\n"
            "class Output(unittest.TestCase):\n"
            " def test_ok(self): self.assertTrue(True)\n"
            "if __name__ == '__main__': unittest.main()\n",
            encoding="utf-8")
        ctx = self._worker_ctx(workspace, scopes=["test_output.py"])
        output, failed = execute(
            ctx, "run_tests", {"command": "python3 test_output.py -v"})
        self.assertFalse(failed, output)
        self.assertIn("exit=0", output)
        self.assertIn("output truncated by ccb", output)
        self.assertLess(len(output), 20_000)

    @unittest.skipUnless(sys.platform == "darwin", "requires macOS sandbox-exec")
    def test_stop_terminates_worker_test_process_group(self):
        workspace = self.root / "checkout"
        workspace.mkdir()
        (workspace / "test_slow.py").write_text(
            "import time, unittest\n"
            "class Slow(unittest.TestCase):\n"
            " def test_slow(self): time.sleep(30)\n"
            "if __name__ == '__main__': unittest.main()\n",
            encoding="utf-8")
        stop = threading.Event()
        ctx = self._worker_ctx(
            workspace, scopes=["test_slow.py"], should_stop=stop.is_set)
        box = {}
        thread = threading.Thread(target=lambda: box.setdefault(
            "value", execute(ctx, "run_tests", {
                "command": "python3 test_slow.py -v", "timeout": "60"})))
        before = time.monotonic()
        thread.start()
        time.sleep(0.35)
        stop.set()
        thread.join(2)
        elapsed = time.monotonic() - before
        self.assertFalse(thread.is_alive())
        output, failed = box["value"]
        self.assertFalse(failed)
        self.assertIn("停止", output)
        self.assertLess(elapsed, 2)
        self.assertFalse(ctx.events[-1].ok)


if __name__ == "__main__":
    unittest.main()
