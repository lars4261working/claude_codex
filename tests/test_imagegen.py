"""本機生圖測試：全部用假的 mflux 執行檔，不載入任何真模型、不畫任何圖。

真權重端到端另外跑（見 docs/測試清單.md）——這裡只鎖住「指令怎麼組、
失敗怎麼回報、停止有沒有用」這些一旦寫錯就會安靜壞掉的地方。
"""

import os
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ccb import imagegen
from ccb.config import DEFAULTS


def _fake_root(script: str) -> Path:
    """造一個假的生圖環境：.venv/bin/mflux-generate-qwen 是一段 shell。"""
    root = Path(tempfile.mkdtemp(prefix="ccb-img-"))
    binary = root / ".venv" / "bin" / imagegen.RUNNER_NAME
    binary.parent.mkdir(parents=True)
    binary.write_text("#!/bin/bash\n" + textwrap.dedent(script), encoding="utf-8")
    binary.chmod(0o755)
    return root


def _cfg(root: Path, **over) -> dict:
    cfg = dict(DEFAULTS)
    cfg["image_root"] = str(root)
    cfg.update(over)
    return cfg


class TextModeTest(unittest.TestCase):
    """文字／海報類要走 16 步不掛 LoRA——8 步 Lightning 的筆畫會糊。"""

    def test_quoted_text_counts_as_text_mode(self):
        self.assertTrue(imagegen.wants_text_mode("招牌上寫著「靜心茶寮」"))
        self.assertTrue(imagegen.wants_text_mode('看板寫 "SPRING SALE"'))

    def test_poster_words_count(self):
        for prompt in ("一張春季特賣海報", "設計一個 logo", "做張 banner",
                       "書法字體練習"):
            self.assertTrue(imagegen.wants_text_mode(prompt), prompt)

    def test_plain_scenes_do_not(self):
        for prompt in ("一隻貓坐在窗台上", "京都的雨天街景", "a red sports car"):
            self.assertFalse(imagegen.wants_text_mode(prompt), prompt)


class CommandTest(unittest.TestCase):
    """兩個坑（README 第 5 節）一旦漏掉就是安靜地畫壞，測試必須鎖死。"""

    def _cmd(self, text_mode):
        return imagegen.build_command(Path("/x/mflux"), DEFAULTS, "貓",
                                      Path("/tmp/o.png"), text_mode=text_mode)

    def test_lora_always_comes_with_both_flags(self):
        cmd = self._cmd(False)
        self.assertIn("--lora", cmd)
        self.assertIn("--no-bake-lora", cmd)
        self.assertEqual(cmd[cmd.index("--guidance") + 1], "1.0")

    def test_text_mode_drops_the_lora_entirely(self):
        """不是只換步數——16 步仍掛 LoRA 的話文字照樣糊。"""
        cmd = self._cmd(True)
        self.assertNotIn("--lora", cmd)
        self.assertNotIn("--no-bake-lora", cmd)
        self.assertNotIn("--guidance", cmd)
        self.assertEqual(cmd[cmd.index("--steps") + 1], "16")

    def test_fast_mode_uses_eight_steps(self):
        self.assertEqual(self._cmd(False)[self._cmd(False).index("--steps") + 1], "8")

    def test_output_and_metadata_are_always_requested(self):
        cmd = self._cmd(False)
        self.assertIn("--metadata", cmd)
        self.assertEqual(cmd[cmd.index("--output") + 1], "/tmp/o.png")


class OutputPathTest(unittest.TestCase):
    def test_names_never_collide(self):
        """圖片複製進對話資料夾時**沿用原檔名**，撞名就會拿到上一張圖。"""
        with tempfile.TemporaryDirectory() as tmp:
            first = imagegen.output_path(tmp, "20260823_010203")
            first.write_bytes(b"x")
            second = imagegen.output_path(tmp, "20260823_010203")
            self.assertNotEqual(first, second)


class GenerateTest(unittest.TestCase):
    def test_missing_environment_says_how_to_fix_it(self):
        cfg = _cfg(Path(tempfile.mkdtemp()))
        path, error = imagegen.generate(cfg, "貓")
        self.assertIsNone(path)
        self.assertIn("image_root", error)
        self.assertIn("README", error)

    def test_empty_prompt_is_refused_with_an_example(self):
        path, error = imagegen.generate(_cfg(Path(tempfile.mkdtemp())), "   ")
        self.assertIsNone(path)
        self.assertIn("/image", error)

    def test_successful_run_returns_the_file(self):
        root = _fake_root("""
            while [[ $# -gt 0 ]]; do
              [[ "$1" == "--output" ]] && OUT="$2"
              shift
            done
            printf 'fake' > "$OUT"
        """)
        acts = []
        path, error = imagegen.generate(_cfg(root), "一隻貓",
                                        on_activity=acts.append)
        self.assertIsNone(error)
        self.assertTrue(path.is_file())
        self.assertTrue(any("8 步" in a for a in acts), acts)

    def test_failure_reports_the_tail_of_the_output(self):
        root = _fake_root("""
            echo "Traceback (most recent call last):"
            echo "RuntimeError: 出事了"
            exit 3
        """)
        path, error = imagegen.generate(_cfg(root), "一隻貓")
        self.assertIsNone(path)
        self.assertIn("退出碼 3", error)
        self.assertIn("RuntimeError: 出事了", error, "錯誤內容要看得到")

    def test_exit_zero_without_a_file_is_still_a_failure(self):
        root = _fake_root("exit 0")
        path, error = imagegen.generate(_cfg(root), "一隻貓")
        self.assertIsNone(path)
        self.assertIn("找不到輸出檔", error)

    def test_stop_kills_the_process(self):
        """一個吃 39 GB 的孤兒行程比什麼都糟——按了停止就要馬上放手。"""
        root = _fake_root("sleep 30")
        stop = threading.Event()
        threading.Timer(0.6, stop.set).start()
        started = time.time()
        path, error = imagegen.generate(_cfg(root), "一隻貓",
                                        should_stop=stop.is_set)
        self.assertIsNone(path)
        self.assertIn("停止", error)
        self.assertLess(time.time() - started, 10, "應該馬上收掉，不是等它跑完")

    def test_timeout_is_enforced(self):
        root = _fake_root("sleep 30")
        path, error = imagegen.generate(_cfg(root, image_timeout=1), "一隻貓")
        self.assertIsNone(path)
        self.assertIn("超過 1 秒", error)

    def test_text_mode_can_be_forced_either_way(self):
        root = _fake_root("""
            while [[ $# -gt 0 ]]; do
              [[ "$1" == "--output" ]] && OUT="$2"
              [[ "$1" == "--steps" ]] && echo "steps=$2" >&2
              shift
            done
            printf 'fake' > "$OUT"
        """)
        acts = []
        imagegen.generate(_cfg(root), "招牌寫著「茶」", text_mode=False,
                          on_activity=acts.append)
        self.assertTrue(any("8 步" in a for a in acts), acts)
        acts.clear()
        imagegen.generate(_cfg(root), "一隻貓", text_mode=True,
                          on_activity=acts.append)
        self.assertTrue(any("16 步" in a for a in acts), acts)


if __name__ == "__main__":
    unittest.main()
