"""backends.py 測試：用假 CLI stub 驗證串流解析、指令組裝、錯誤與停止。

絕不呼叫真實模型——find_claude/find_codex 一律 monkeypatch 到 stub。
"""

import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import ccb.chat.backends as backends
from tests.fake_cli import make_cli, read_argv


def claude_events(text="回覆", sid="sess-1", with_init=True, tool=None):
    lines = []
    if with_init:
        lines.append(json.dumps({"type": "system", "subtype": "init",
                                 "session_id": sid}))
    if tool:
        lines.append(json.dumps({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": tool}]}}))
    lines.append(json.dumps({"type": "assistant", "message": {"content": [
        {"type": "text", "text": text}]}}))
    lines.append(json.dumps({"type": "result", "subtype": "success",
                             "result": text, "is_error": False}))
    return lines


def codex_events(text="回覆", tid="thread-1", with_start=True):
    lines = []
    if with_start:
        lines.append(json.dumps({"type": "thread.started", "thread_id": tid}))
    lines.append(json.dumps({"type": "item.completed", "item": {
        "type": "agent_message", "text": text}}))
    lines.append(json.dumps({"type": "turn.completed"}))
    return lines


class BackendsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ccb-be-"))
        self._orig = (backends.find_claude, backends.find_codex)

    def tearDown(self):
        backends.find_claude, backends.find_codex = self._orig

    def _collect(self, backend):
        events = []
        return backend, events, (lambda k, p: events.append((k, p)))

    # ---------- 正常流 ----------
    def test_claude_happy_path(self):
        cli = make_cli(self.tmp, claude_events("你好", sid="s9", tool="Read"))
        backends.find_claude = lambda: str(cli)
        b, events, cb = self._collect(backends.ClaudeBackend())
        r = b.run("問", "opus", None, ".", {"permission": "default"}, cb)
        self.assertTrue(r["ok"])
        self.assertEqual(r["text"], "你好")
        self.assertEqual(r["session_id"], "s9")
        self.assertIn(("delta", "你好"), events)
        self.assertTrue(any(k == "activity" for k, _ in events))
        # 指令組裝：--model opus、-- 分隔
        argv = read_argv(cli)
        self.assertIn("--model", argv)
        self.assertIn("opus", argv)
        self.assertEqual(argv[-2:], ["--", "問"])

    def test_codex_happy_path_and_resume_cmd(self):
        cli = make_cli(self.tmp, codex_events("嗨", tid="t7"))
        backends.find_codex = lambda: str(cli)
        b, events, cb = self._collect(backends.CodexBackend())
        r = b.run("問", "gpt-5", "old-tid", ".", {"sandbox": "read-only"}, cb)
        self.assertTrue(r["ok"])
        self.assertEqual(r["session_id"], "t7")
        argv = read_argv(cli)
        # resume 子指令 + -- 分隔 + prompt 在最後
        self.assertIn("resume", argv)
        self.assertEqual(argv[-3:], ["old-tid", "--", "問"])
        self.assertIn("-s", argv)

    # ---------- 錯誤路徑 ----------
    def test_non_dict_json_lines_ignored(self):
        cli = make_cli(self.tmp, ['123', '"x"', '[1,2]'] + codex_events("正常"))
        backends.find_codex = lambda: str(cli)
        b, _, cb = self._collect(backends.CodexBackend())
        r = b.run("問", None, None, ".", {}, cb)
        self.assertTrue(r["ok"])
        self.assertEqual(r["text"], "正常")

    def test_garbage_lines_ignored(self):
        cli = make_cli(self.tmp, ['not json', ''] + codex_events("ok"))
        backends.find_codex = lambda: str(cli)
        b, _, cb = self._collect(backends.CodexBackend())
        self.assertTrue(b.run("問", None, None, ".", {}, cb)["ok"])

    def test_binary_missing(self):
        backends.find_codex = lambda: None
        b, _, cb = self._collect(backends.CodexBackend())
        r = b.run("問", None, None, ".", {}, cb)
        self.assertFalse(r["ok"])
        self.assertIn("找不到", r["error"])

    def test_popen_failure_returns_dict(self):
        backends.find_codex = lambda: "/no/such/binary"
        b, _, cb = self._collect(backends.CodexBackend())
        r = b.run("問", None, None, ".", {}, cb)
        self.assertFalse(r["ok"])
        self.assertIn("無法啟動", r["error"])

    def test_bad_cwd_returns_dict(self):
        cli = make_cli(self.tmp, codex_events())
        backends.find_codex = lambda: str(cli)
        b, _, cb = self._collect(backends.CodexBackend())
        r = b.run("問", None, None, "/no/such/cwd", {}, cb)
        self.assertFalse(r["ok"])
        self.assertIn("無法啟動", r["error"])

    def test_nonzero_exit_is_failure(self):
        cli = make_cli(self.tmp, codex_events(), exit_code=3)
        backends.find_codex = lambda: str(cli)
        b, _, cb = self._collect(backends.CodexBackend())
        r = b.run("問", None, None, ".", {}, cb)
        self.assertFalse(r["ok"])

    def test_codex_turn_failed_message_extracted(self):
        cli = make_cli(self.tmp, [
            json.dumps({"type": "thread.started", "thread_id": "t1"}),
            json.dumps({"type": "turn.failed",
                        "error": {"message": "額度不足"}}),
        ])
        backends.find_codex = lambda: str(cli)
        b, _, cb = self._collect(backends.CodexBackend())
        r = b.run("問", None, None, ".", {}, cb)
        self.assertFalse(r["ok"])
        self.assertIn("額度不足", r["error"])

    def test_transient_error_events_do_not_fail_completed_turn(self):
        # codex 常在成功回合中夾帶可重試的 error 事件（websocket 500）；
        # 只要 turn.completed 且 exit 0，就該回報成功
        cli = make_cli(self.tmp, [
            json.dumps({"type": "thread.started", "thread_id": "t1"}),
            json.dumps({"type": "error", "message": "連線重試"}),
            json.dumps({"type": "error"}),
            json.dumps({"type": "item.completed", "item": {
                "type": "agent_message", "text": "正常"}}),
            json.dumps({"type": "turn.completed"}),
        ], exit_code=0)
        backends.find_codex = lambda: str(cli)
        b, _, cb = self._collect(backends.CodexBackend())
        r = b.run("問", None, None, ".", {}, cb)
        self.assertTrue(r["ok"], r.get("error"))
        self.assertEqual(r["text"], "正常")

    def test_transient_error_without_completion_is_failure(self):
        # 有 error 事件但整回合沒完成 → 失敗，並把錯誤訊息浮上來
        cli = make_cli(self.tmp, [
            json.dumps({"type": "thread.started", "thread_id": "t1"}),
            json.dumps({"type": "error", "message": "連不上"}),
        ], exit_code=1)
        backends.find_codex = lambda: str(cli)
        b, _, cb = self._collect(backends.CodexBackend())
        r = b.run("問", None, None, ".", {}, cb)
        self.assertFalse(r["ok"])
        self.assertIn("連不上", r["error"])

    def test_resume_failed_when_no_init(self):
        # 有 session_id 但沒印 init/thread.started、且非零退出 → resume_failed
        cli = make_cli(self.tmp, [
            json.dumps({"type": "item.completed", "item": {
                "type": "agent_message", "text": ""}})], exit_code=1)
        backends.find_codex = lambda: str(cli)
        b, _, cb = self._collect(backends.CodexBackend())
        r = b.run("問", None, "stale-tid", ".", {}, cb)
        self.assertFalse(r["ok"])
        self.assertTrue(r["resume_failed"])

    def test_on_event_exception_does_not_crash(self):
        cli = make_cli(self.tmp, codex_events("ok"))
        backends.find_codex = lambda: str(cli)
        b = backends.CodexBackend()
        r = b.run("問", None, None, ".", {},
                  lambda k, p: (_ for _ in ()).throw(RuntimeError("boom")))
        self.assertTrue(r["ok"])

    def test_large_stderr_no_deadlock(self):
        cli = make_cli(self.tmp, codex_events("ok"), stderr_bytes=2_000_000)
        backends.find_codex = lambda: str(cli)
        b, _, cb = self._collect(backends.CodexBackend())
        r = b.run("問", None, None, ".", {}, cb)   # 若死鎖，測試會逾時
        self.assertTrue(r["ok"])

    def test_dash_prompt_padded_for_codex(self):
        cli = make_cli(self.tmp, codex_events("ok"))
        backends.find_codex = lambda: str(cli)
        b, _, cb = self._collect(backends.CodexBackend())
        b.run("-", None, None, ".", {}, cb)
        argv = read_argv(cli)
        self.assertEqual(argv[-1], "- ")   # 不是裸 "-"

    # ---------- 停止 ----------
    def test_stop_kills_slow_process(self):
        # 慢速逐行輸出；stop() 後應以「已停止」收尾且不會拖到跑完
        cli = make_cli(self.tmp, codex_events("慢"), sleep_between=2.0)
        backends.find_codex = lambda: str(cli)
        b, _, cb = self._collect(backends.CodexBackend())
        result_box = {}
        t = threading.Thread(
            target=lambda: result_box.update(r=b.run("問", None, None, ".", {}, cb)))
        t.start()
        time.sleep(0.5)
        b.stop()
        t.join(timeout=8)
        self.assertFalse(t.is_alive(), "stop() 未能及時終止")
        self.assertFalse(result_box["r"]["ok"])

    def test_stop_escalates_to_sigkill(self):
        # 忽略 SIGTERM 的行程，stop() 需在 grace 後 SIGKILL
        cli = make_cli(self.tmp, codex_events("x"), ignore_sigterm=True)
        backends.find_codex = lambda: str(cli)
        b, _, cb = self._collect(backends.CodexBackend())
        result_box = {}
        t = threading.Thread(
            target=lambda: result_box.update(r=b.run("問", None, None, ".", {}, cb)))
        t.start()
        time.sleep(0.5)
        b.stop()
        t.join(timeout=10)   # SIGKILL 升級約 3 秒後生效
        self.assertFalse(t.is_alive(), "SIGKILL 升級失敗，行程未被終止")

    def test_stop_before_run_still_escalates(self):
        # stop() 早於 run()（engine 在後端建立前收到停止的路徑）：忽略 SIGTERM 也要被 SIGKILL 收掉
        cli = make_cli(self.tmp, codex_events("x"), ignore_sigterm=True)
        backends.find_codex = lambda: str(cli)
        b, _, cb = self._collect(backends.CodexBackend())
        b.stop()                      # 先停，再跑
        result_box = {}
        t = threading.Thread(
            target=lambda: result_box.update(r=b.run("問", None, None, ".", {}, cb)))
        t.start()
        t.join(timeout=10)
        self.assertFalse(t.is_alive(), "早停路徑未升級 SIGKILL，run() 卡死")
        self.assertFalse(result_box["r"]["ok"])


if __name__ == "__main__":
    unittest.main()
