"""ccb tui 啟動/退出煙霧測試（pty，不送訊息、不呼叫模型）。

curses 需要真實 TTY；環境無法建立 pty/curses 時自動跳過，避免無謂失敗。
"""

import os
import select
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, ROOT)


def _pty_available() -> bool:
    try:
        import pty  # noqa: F401
        return hasattr(os, "openpty")
    except ImportError:
        return False


@unittest.skipUnless(_pty_available(), "此環境無 pty，略過 curses 煙霧測試")
class TuiSmokeTest(unittest.TestCase):
    def test_launch_and_quit(self):
        import pty
        import subprocess

        proj = Path(tempfile.mkdtemp(prefix="ccb-tui-t-"))
        (proj / ".ai-shared").mkdir()
        # 這個測試驗的是主畫面與退出，用 --no-splash 跳過啟動畫面；
        # 啟動畫面本身由 test_startup_screen_shows_project_and_choices 驗。
        code = (f"import sys; sys.path.insert(0, {ROOT!r}); "
                f"from ccb.cli import main; "
                f"sys.exit(main(['tui', '--no-splash']))")

        master, slave = pty.openpty()
        env = dict(os.environ, TERM="xterm-256color", LINES="24", COLUMNS="80")
        try:
            p = subprocess.Popen([sys.executable, "-c", code], cwd=str(proj),
                                 stdin=slave, stdout=slave, stderr=slave, env=env)
        except OSError:
            os.close(master); os.close(slave)
            self.skipTest("無法啟動子行程")
        os.close(slave)

        time.sleep(1.0)
        # 讀開場輸出，確認 curses 有畫出標題
        buf = b""
        end = time.time() + 2
        while time.time() < end:
            r, _, _ = select.select([master], [], [], 0.2)
            if r:
                try:
                    buf += os.read(master, 65536)
                except OSError:
                    break
        rendered = buf.decode("utf-8", "replace")

        os.write(master, "/quit\r".encode())
        # curses 會在每個輸入字元後重畫；等退出時也要持續清掉
        # PTY 輸出，否則 macOS 的較小 buffer 會讓子行程卡在 write()。
        deadline = time.time() + 6
        while p.poll() is None and time.time() < deadline:
            r, _, _ = select.select([master], [], [], 0.1)
            if r:
                try:
                    os.read(master, 65536)
                except OSError:
                    break
        if p.poll() is None:
            p.kill()
            p.wait(timeout=2)
            os.close(master)
            self.fail("ccb tui 未在時限內退出")
        rc = p.returncode
        os.close(master)

        self.assertEqual(rc, 0, "應乾淨退出")
        self.assertIn("ccb tui", rendered, "應畫出標題列")

    def test_mouse_wheel_scrolls_up(self):
        import json
        import pty
        import re
        import subprocess

        proj = Path(tempfile.mkdtemp(prefix="ccb-tui-w-"))
        chat = proj / ".ai-shared" / "chat"
        chat.mkdir(parents=True)
        msgs = []
        for i in range(40):
            msgs.append({"role": "user", "text": f"第{i:02d}則問題", "ts": 0})
            msgs.append({"role": "assistant", "backend": "claude", "model": "haiku",
                         "text": f"第{i:02d}則回覆", "ts": 0, "ok": True})
        (chat / "w0001.json").write_text(json.dumps(
            {"id": "w0001", "title": "捲動", "created": 0, "updated": 9,
             "messages": msgs,
             "backends": {"claude": {"session_id": None, "seen": 0},
                          "codex": {"session_id": None, "seen": 0}}},
            ensure_ascii=False), encoding="utf-8")

        code = (f"import sys; sys.path.insert(0, {ROOT!r}); "
                f"from ccb.cli import main; "
                f"sys.exit(main(['tui', '--no-splash']))")
        master, slave = pty.openpty()
        env = dict(os.environ, TERM="xterm-256color", LINES="20", COLUMNS="80")
        try:
            p = subprocess.Popen([sys.executable, "-c", code], cwd=str(proj),
                                 stdin=slave, stdout=slave, stderr=slave, env=env)
        except OSError:
            os.close(master); os.close(slave)
            self.skipTest("無法啟動子行程")
        os.close(slave)

        def drain(t):
            buf = b""
            end = time.time() + t
            while time.time() < end:
                r, _, _ = select.select([master], [], [], 0.15)
                if r:
                    try:
                        buf += os.read(master, 65536)
                    except OSError:
                        break
            return re.sub(r"\x1b\[[0-9;?<]*[A-Za-z]", " ",
                          buf.decode("utf-8", "replace"))

        time.sleep(1.0)
        before = drain(0.8)
        for _ in range(70):                       # 注入 SGR 滾輪上捲（Cb=64）
            os.write(master, b"\x1b[<64;10;5M")
            time.sleep(0.02)
        after_up = drain(0.8)
        for _ in range(70):                       # 再滾輪下捲（Cb=65）回到底
            os.write(master, b"\x1b[<65;10;5M")
            time.sleep(0.02)
        after_down = drain(0.8)
        os.write(master, "/quit\r".encode())
        try:
            p.wait(timeout=6)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait(timeout=2)
        os.close(master)

        self.assertIn("第39則", before, "初始應停在最新訊息")
        self.assertNotIn("第00則", before)
        self.assertIn("第00則", after_up, "滾輪上捲應露出最舊訊息")
        self.assertIn("第39則", after_down, "滾輪下捲應捲回最新訊息")
        self.assertNotIn("第00則", after_down)


    def test_startup_screen_shows_project_and_choices(self):
        """開 ccb tui 時要先看到「在哪個資料夾、用哪個 AI、要接哪個對話」。

        舊版一開就直接載入最近的對話、什麼都不問，很容易在不知情的情況下
        接續一段不相干的舊對話——而且連目前用哪個後端都沒顯示。
        """
        import json
        import pty
        import re
        import subprocess

        proj = Path(tempfile.mkdtemp(prefix="ccb-tui-s-"))
        chat = proj / ".ai-shared" / "chat"
        chat.mkdir(parents=True)
        (chat / "s0001.json").write_text(json.dumps(
            {"id": "s0001", "title": "先前的對話", "created": 0, "updated": 9,
             "messages": [{"role": "user", "text": "舊問題", "ts": 0},
                          {"role": "assistant", "backend": "qwen",
                           "model": "Qwen3.8-27B", "text": "舊回覆",
                           "ts": 0, "ok": True}],
             "ui": {"mode": "qwen", "model": "Qwen3.8-27B"},
             "backends": {}}, ensure_ascii=False), encoding="utf-8")

        code = (f"import sys; sys.path.insert(0, {ROOT!r}); "
                f"from ccb.cli import main; sys.exit(main(['tui']))")
        master, slave = pty.openpty()
        env = dict(os.environ, TERM="xterm-256color", LINES="30", COLUMNS="100")
        try:
            p = subprocess.Popen([sys.executable, "-c", code], cwd=str(proj),
                                 stdin=slave, stdout=slave, stderr=slave, env=env)
        except OSError:
            os.close(master); os.close(slave)
            self.skipTest("無法啟動子行程")
        os.close(slave)

        time.sleep(1.2)
        buf = b""
        end = time.time() + 1.5
        while time.time() < end:
            r, _, _ = select.select([master], [], [], 0.15)
            if r:
                try:
                    buf += os.read(master, 65536)
                except OSError:
                    break
        screen = re.sub(r"\x1b\[[0-9;?<]*[A-Za-z]", " ",
                        buf.decode("utf-8", "replace"))

        # 收工：Esc 關掉啟動畫面 → /quit
        os.write(master, b"\x1b")
        time.sleep(0.3)
        os.write(master, "/quit\r".encode())
        deadline = time.time() + 6
        while p.poll() is None and time.time() < deadline:
            r, _, _ = select.select([master], [], [], 0.1)
            if r:
                try:
                    os.read(master, 65536)
                except OSError:
                    break
        if p.poll() is None:
            p.kill(); p.wait(timeout=2)
        os.close(master)

        self.assertIn("專案", screen, "啟動畫面要顯示目前作用在哪個資料夾")
        self.assertIn(proj.name, screen, "要看得到實際的專案路徑")
        self.assertIn("Qwen", screen, "要顯示目前用哪個 AI（此對話記住的是 Qwen）")
        self.assertIn("繼續上次對話", screen, "要能選擇繼續")
        self.assertIn("開一個新對話", screen, "要能選擇開新的")


    def test_bracketed_paste_does_not_submit_each_line(self):
        """貼上三行文字要變成「一則三行的訊息」，不是三則。

        用 pty 灌真正的 bracketed paste 序列，驗 _next_key 對
        \x1b[200~ / \x1b[201~ 的解析——這段沒辦法用單元測試涵蓋。
        比對的是**存下來的訊息內容**而不是螢幕文字：curses 會在字元之間塞
        游標定位與字集切換序列，比對畫面太脆弱。
        """
        import json
        import pty
        import subprocess

        proj = Path(tempfile.mkdtemp(prefix="ccb-tui-p-"))
        (proj / ".ai-shared").mkdir()
        # 用假後端，才能真的按下 Enter 送出而不去呼叫 claude/codex
        code = (f"import sys; sys.path.insert(0, {ROOT!r}); "
                f"import ccb.chat.engine as e; "
                f"from tests.fake_backend import make_fake; "
                f"f = make_fake(reply='ok', session_id=None); "
                f"e.BACKEND_CLASSES = {{'claude': f, 'codex': f, 'qwen': f}}; "
                f"from ccb.cli import main; "
                f"sys.exit(main(['tui', '--no-splash']))")
        master, slave = pty.openpty()
        env = dict(os.environ, TERM="xterm-256color", LINES="24", COLUMNS="80")
        try:
            p = subprocess.Popen([sys.executable, "-c", code], cwd=str(proj),
                                 stdin=slave, stdout=slave, stderr=slave, env=env)
        except OSError:
            os.close(master); os.close(slave)
            self.skipTest("無法啟動子行程")
        os.close(slave)

        def pump(t):
            end_at = time.time() + t
            while time.time() < end_at:
                r, _, _ = select.select([master], [], [], 0.1)
                if r:
                    try:
                        os.read(master, 65536)
                    except OSError:
                        break

        time.sleep(1.2)
        pump(0.6)
        os.write(master, "/claude\r".encode())   # 固定後端，避開自動路由
        time.sleep(0.4)
        pump(0.4)
        # 終端機貼上時把內容包在 200~/201~ 之間，行尾是 \r
        os.write(master, "\x1b[200~PASTEA\rPASTEB\rPASTEC\x1b[201~".encode())
        time.sleep(0.8)
        pump(0.5)
        os.write(master, b"\r")                  # 這一下才是真的送出
        time.sleep(1.2)
        pump(1.0)
        os.write(master, "/quit\r".encode())
        deadline = time.time() + 6
        while p.poll() is None and time.time() < deadline:
            r, _, _ = select.select([master], [], [], 0.1)
            if r:
                try:
                    os.read(master, 65536)
                except OSError:
                    break
        if p.poll() is None:
            p.kill(); p.wait(timeout=2)
        os.close(master)

        files = list((proj / ".ai-shared" / "chat").glob("*.json"))
        self.assertTrue(files, "應該有一則訊息被送出")
        data = json.loads(files[0].read_text(encoding="utf-8"))
        users = [m["text"] for m in data["messages"] if m["role"] == "user"]
        self.assertEqual(len(users), 1,
                         f"貼上的三行應該只送出一則，實際送出 {len(users)} 則：{users}")
        self.assertEqual(users[0], "PASTEA\nPASTEB\nPASTEC",
                         "三行要原樣保留在同一則訊息裡")


if __name__ == "__main__":
    unittest.main()
