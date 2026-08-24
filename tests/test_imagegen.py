"""本機生圖測試：全部用假的 mflux 執行檔，不載入任何真模型、不畫任何圖。

真權重端到端另外跑（見 docs/測試清單.md）——這裡只鎖住「指令怎麼組、
失敗怎麼回報、停止有沒有用」這些一旦寫錯就會安靜壞掉的地方。
"""

import os
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ccb import imagegen, imagejobs
from ccb.config import DEFAULTS


def _fake_root(script: str, runner_name: str | None = None) -> Path:
    """造一個假的生圖環境：指定的 mflux 入口是一段 shell。"""
    root = Path(tempfile.mkdtemp(prefix="ccb-img-"))
    binary = root / ".venv" / "bin" / (runner_name or imagegen.RUNNER_NAME)
    binary.parent.mkdir(parents=True)
    binary.write_text("#!/bin/bash\n" + textwrap.dedent(script), encoding="utf-8")
    binary.chmod(0o755)
    return root


def _fake_masked_edit_root(script: str) -> Path:
    """Create only the executables required by the repo-owned Qwen bridge.

    ``python`` is a shell fake so these tests exercise command routing without
    importing MLX or loading model weights.  The ordinary edit entry only has
    to exist: availability checking uses it as proof that mflux Qwen Edit was
    installed in this image environment.
    """
    root = _fake_root(script, runner_name="python")
    edit_runner = root / ".venv" / "bin" / imagegen.EDIT_RUNNER_NAME
    edit_runner.write_text("#!/bin/bash\nexit 97\n", encoding="utf-8")
    edit_runner.chmod(0o755)
    return root


def _cfg(root: Path, **over) -> dict:
    cfg = dict(DEFAULTS)
    cfg["image_root"] = str(root)
    cfg.update(over)
    return cfg


def _pid_exists(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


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


class EditCommandTest(unittest.TestCase):
    """改圖的成敗邊界：原圖必須真的進入 Qwen Image Edit 命令。"""

    def test_source_image_is_passed_to_the_edit_runner(self):
        source = Path("/tmp/source.png")
        cmd = imagegen.build_edit_command(
            Path("/x/mflux-generate-qwen-edit"), DEFAULTS,
            "只把裙子改成黑色直筒長褲，其他不變", [source],
            Path("/tmp/edited.png"))
        self.assertEqual(cmd[cmd.index("--image-paths") + 1], str(source))
        self.assertEqual(cmd[cmd.index("--base-model") + 1], "qwen-image-edit")
        self.assertIn("qwen-image-edit-2511-8bit",
                      cmd[cmd.index("-m") + 1].lower())

    def test_edit_uses_the_2511_eight_step_lightning_lora_by_default(self):
        cmd = imagegen.build_edit_command(
            Path("/x/mflux-generate-qwen-edit"), DEFAULTS,
            "只把右手改成豎大拇指，其他保持不變", [Path("/tmp/source.png")],
            Path("/tmp/edited.png"))
        self.assertEqual(cmd[cmd.index("--steps") + 1], "8")
        self.assertEqual(cmd[cmd.index("--guidance") + 1], "1.0")
        self.assertEqual(
            cmd[cmd.index("--lora") + 1],
            ("lightx2v/Qwen-Image-Edit-2511-Lightning:"
             "Qwen-Image-Edit-2511-Lightning-8steps-V1.0-bf16.safetensors"))
        self.assertIn("--no-bake-lora", cmd)

    def test_edit_can_fall_back_to_the_thirty_step_base_model(self):
        cfg = dict(DEFAULTS)
        cfg.update(image_edit_lora="", image_edit_steps=30,
                   image_edit_guidance=2.5)
        cmd = imagegen.build_edit_command(
            Path("/x/mflux-generate-qwen-edit"), cfg, "換裝",
            [Path("/tmp/source.png")], Path("/tmp/edited.png"))
        self.assertNotIn("--lora", cmd)
        self.assertNotIn("--no-bake-lora", cmd)
        self.assertEqual(cmd[cmd.index("--steps") + 1], "30")
        self.assertEqual(cmd[cmd.index("--guidance") + 1], "2.5")

    def test_edit_lightning_forces_cfg_distilled_guidance(self):
        cfg = dict(DEFAULTS)
        cfg["image_edit_guidance"] = 2.5
        cmd = imagegen.build_edit_command(
            Path("/x/mflux-generate-qwen-edit"), cfg, "換裝",
            [Path("/tmp/source.png")], Path("/tmp/edited.png"))
        self.assertEqual(cmd[cmd.index("--guidance") + 1], "1.0")

    def test_edit_keeps_the_source_aspect_ratio(self):
        """不硬塞文生圖的正方形尺寸，讓 runner 依原圖決定寬高。"""
        cmd = imagegen.build_edit_command(
            Path("/x/edit"), DEFAULTS, "換裝", [Path("/tmp/source.png")],
            Path("/tmp/edited.png"))
        self.assertNotIn("--width", cmd)
        self.assertNotIn("--height", cmd)


class MaskedEditCommandTest(unittest.TestCase):
    def test_masked_edit_uses_qwen_source_mask_dimensions_and_lightning(self):
        cmd = imagegen.build_masked_edit_command(
            Path("/x/image-python"), Path("/repo/qwen_masked_edit_runner.py"),
            DEFAULTS, "換成黑色長褲", Path("/tmp/source.png"),
            Path("/tmp/mask.png"), Path("/tmp/out.png"),
            width=464, height=448)
        self.assertEqual(cmd[:2],
                         ["/x/image-python", "/repo/qwen_masked_edit_runner.py"])
        self.assertEqual(cmd[cmd.index("--image-paths") + 1], "/tmp/source.png")
        self.assertEqual(cmd[cmd.index("--mask-path") + 1], "/tmp/mask.png")
        self.assertEqual(cmd[cmd.index("--width") + 1], "464")
        self.assertEqual(cmd[cmd.index("--height") + 1], "448")
        self.assertEqual(cmd[cmd.index("--steps") + 1], "8")
        self.assertEqual(cmd[cmd.index("--guidance") + 1], "1.0")
        self.assertEqual(cmd[cmd.index("--base-model") + 1], "qwen-image-edit")
        self.assertIn("qwen-image-edit-2511-8bit",
                      cmd[cmd.index("-m") + 1].lower())
        self.assertEqual(
            cmd[cmd.index("--lora") + 1],
            ("lightx2v/Qwen-Image-Edit-2511-Lightning:"
             "Qwen-Image-Edit-2511-Lightning-8steps-V1.0-bf16.safetensors"))
        self.assertEqual(cmd[cmd.index("--lora") + 2], "1.0")
        self.assertIn("--no-bake-lora", cmd)
        self.assertNotIn("flux", " ".join(cmd).lower())

    def test_masked_edit_runner_discovery_requires_qwen_edit_and_image_python(self):
        root = Path(tempfile.mkdtemp(prefix="ccb-masked-discovery-"))
        bin_dir = root / ".venv" / "bin"
        bin_dir.mkdir(parents=True)
        self.assertIsNone(imagegen.find_masked_edit_runner(root))

        python = bin_dir / "python"
        python.write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
        self.assertIsNone(imagegen.find_masked_edit_runner(root))

        edit = bin_dir / imagegen.EDIT_RUNNER_NAME
        edit.write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
        expected = Path(imagegen.__file__).with_name(
            imagegen.MASKED_EDIT_RUNNER_NAME)
        self.assertEqual(imagegen.find_masked_edit_runner(root), expected)


class QwenMaskedRunnerContractTest(unittest.TestCase):
    """Guard the repo-owned loop that fake shell runners cannot exercise."""

    @staticmethod
    def _source() -> str:
        runner = Path(imagegen.__file__).with_name(
            imagegen.MASKED_EDIT_RUNNER_NAME)
        return runner.read_text(encoding="utf-8")

    def test_version_guard_precedes_private_mflux_and_mlx_imports(self):
        source = self._source()
        guard = source.index("_require_supported_mflux()\n")
        mlx_import = source.index("import mlx.core as mx")
        mflux_import = source.index("from mflux.callbacks")
        self.assertLess(guard, mlx_import)
        self.assertLess(guard, mflux_import)
        self.assertIn("PackageNotFoundError", source[:mlx_import])

    def test_mask_clamp_precedes_each_step_preview_callback(self):
        source = self._source()
        sigma = source.index("config.scheduler.sigmas[step + 1]")
        clamp = source.index("latents = mx.where(model_mask, proposed, source_next)")
        preview = source.index("ctx.in_loop(step, latents")
        self.assertLess(sigma, clamp)
        self.assertLess(clamp, preview)

    @unittest.skipUnless(
        (Path(DEFAULTS["image_root"]) / ".venv" / "bin" / "python").is_file(),
        "configured image_root Python is not installed",
    )
    def test_configured_image_environment_can_import_runner_cli(self):
        image_python = Path(DEFAULTS["image_root"]) / ".venv" / "bin" / "python"
        runner = Path(imagegen.__file__).with_name(
            imagegen.MASKED_EDIT_RUNNER_NAME)
        completed = subprocess.run(
            [str(image_python), str(runner), "--help"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("--mask-path", completed.stdout)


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

    @unittest.skipUnless(os.name == "posix", "process-group regression 只適用 POSIX")
    def test_cancel_kills_descendants_before_the_next_job_starts(self):
        """外層 shell 先退出也不能留下 MLX 孫行程，讓 FIFO 誤開第二件。"""
        root = _fake_root(r'''
            PIDFILE="$(cd "$(dirname "$0")/../.." && pwd)/child.pid"
            /bin/sh -c 'trap "" TERM
              printf "%s\n" "$$" > "$1"
              while true; do sleep 30; done' child "$PIDFILE" &
            wait
        ''')
        pidfile = root / "child.pid"
        manager = imagejobs.ImageJobManager()
        second_observations: list[bool] = []
        second_output = root / "second.png"

        def first_runner(cancel_event, progress):
            return imagegen.generate(
                _cfg(root, image_timeout=30), "first",
                should_stop=cancel_event.is_set, on_progress=progress)

        def second_runner(cancel_event, progress):
            child_pid = int(pidfile.read_text(encoding="utf-8").strip())
            second_observations.append(_pid_exists(child_pid))
            second_output.write_bytes(b"done")
            return second_output, None

        try:
            first = manager.submit(mode="generate", prompt="first",
                                   runner=first_runner)
            deadline = time.monotonic() + 3
            while (not pidfile.is_file() or not pidfile.read_text(
                    encoding="utf-8").strip()) and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(pidfile.is_file() and pidfile.read_text(
                encoding="utf-8").strip(), "fake runner 必須先啟動孫行程")
            child_pid = int(pidfile.read_text(encoding="utf-8").strip())
            self.assertTrue(_pid_exists(child_pid))

            second = manager.submit(mode="generate", prompt="second",
                                    runner=second_runner)
            self.assertTrue(manager.cancel(first.id))
            self.assertEqual(manager.wait(first.id, 12).state,
                             imagejobs.CANCELLED)
            self.assertEqual(manager.wait(second.id, 5).state,
                             imagejobs.SUCCEEDED)
            self.assertEqual(second_observations, [False],
                             "下一 job 啟動前，前一 job 的 descendant 必須已消失")
            self.assertFalse(_pid_exists(child_pid))
        finally:
            manager.shutdown(timeout=5)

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

    def test_edit_runs_the_dedicated_runner_with_the_real_source(self):
        root = _fake_root("""
            while [[ $# -gt 0 ]]; do
              [[ "$1" == "--image-paths" ]] && SOURCE="$2"
              [[ "$1" == "--output" ]] && OUT="$2"
              shift
            done
            printf '%s' "$SOURCE" > "$OUT"
        """, runner_name=imagegen.EDIT_RUNNER_NAME)
        source = root / "source.png"
        source.write_bytes(b"source")
        acts = []
        path, error = imagegen.edit(
            _cfg(root), "只把裙子換成黑色長褲", [source],
            on_activity=acts.append)
        self.assertIsNone(error)
        self.assertEqual(path.read_text(encoding="utf-8"), str(source.resolve()))
        self.assertTrue(any("改圖" in a for a in acts), acts)
        self.assertTrue(any("Lightning" in a for a in acts), acts)

    def test_edit_refuses_a_missing_source_before_starting_the_model(self):
        root = _fake_root("exit 99", runner_name=imagegen.EDIT_RUNNER_NAME)
        path, error = imagegen.edit(
            _cfg(root), "換裝", [root / "missing.png"])
        self.assertIsNone(path)
        self.assertIn("找不到原圖", error)

    def test_masked_edit_never_falls_back_when_the_qwen_bridge_is_missing(self):
        root = Path(tempfile.mkdtemp(prefix="ccb-masked-missing-"))
        source = root / "source.png"
        mask = root / "mask.png"
        source.write_bytes(b"source")
        mask.write_bytes(b"mask")
        path, error = imagegen.fill(_cfg(root), "換裝", source, mask)
        self.assertIsNone(path)
        self.assertIn(imagegen.MASKED_EDIT_RUNNER_NAME, error)
        self.assertIn(imagegen.EDIT_RUNNER_NAME, error)
        self.assertIn("不會退回", error)

    def test_masked_edit_uses_prepared_inputs_and_preservation_fence(self):
        root = _fake_masked_edit_root("""
            shift
            while [[ $# -gt 0 ]]; do
              [[ "$1" == "--image-paths" ]] && SOURCE="$2"
              [[ "$1" == "--mask-path" ]] && MASK="$2"
              [[ "$1" == "-m" ]] && MODEL="$2"
              [[ "$1" == "--lora" ]] && LORA="$2"
              [[ "$1" == "--output" ]] && OUT="$2"
              shift
            done
            printf '%s\n%s\n%s\n%s' "$SOURCE" "$MASK" "$MODEL" "$LORA" > "$OUT"
        """)
        source = root / "source.jpg"
        mask = root / "mask.jpg"
        source.write_bytes(b"source")
        mask.write_bytes(b"mask")
        calls = []
        generated_payloads = []

        def helper(_root, *args):
            calls.append(args)
            if args[0] == "prepare":
                Path(args[3]).parent.mkdir(parents=True, exist_ok=True)
                Path(args[3]).write_bytes(b"prepared source")
                Path(args[4]).write_bytes(b"prepared mask")
                return {"width": 464, "height": 448,
                        "original_width": 454, "original_height": 446}, None
            generated_payloads.append(Path(args[3]).read_text(encoding="utf-8"))
            Path(args[4]).write_bytes(b"pixel-exact composite")
            return {"width": 454, "height": 446}, None

        with mock.patch.object(imagegen, "_mask_helper", side_effect=helper):
            path, error = imagegen.fill(_cfg(root), "只把裙子改成長褲", source, mask)
        self.assertIsNone(error)
        self.assertEqual(path.read_bytes(), b"pixel-exact composite")
        self.assertEqual([call[0] for call in calls], ["prepare", "composite"])
        self.assertEqual(calls[1][-2:], ("454", "446"))
        self.assertFalse((root / "output" / ".ccb-masked-edit").exists())
        generated_args = generated_payloads[0].splitlines()
        self.assertEqual(generated_args[0], calls[0][3])
        self.assertEqual(generated_args[1], calls[0][4])
        self.assertIn("qwen-image-edit-2511-8bit", generated_args[2].lower())
        self.assertIn("Qwen-Image-Edit-2511-Lightning", generated_args[3])
        self.assertNotIn("flux", generated_payloads[0].lower())
        # The private generated path was consumed before staging cleanup.
        self.assertIn("generated.png", calls[1][3])

    def test_masked_edit_validation_happens_before_the_expensive_runner(self):
        root = _fake_masked_edit_root("exit 91")
        source = root / "source.png"
        mask = root / "mask.png"
        source.write_bytes(b"source")
        mask.write_bytes(b"mask")
        with mock.patch.object(
                imagegen, "_mask_helper",
                return_value=(None, "遮罩驗證失敗：dimensions differ")):
            path, error = imagegen.fill(_cfg(root), "換裝", source, mask)
        self.assertIsNone(path)
        self.assertIn("dimensions differ", error)

    def test_pre_cancel_never_spawns_the_expensive_runner(self):
        root = _fake_root("exit 91")
        with mock.patch.object(imagegen.subprocess, "Popen") as popen:
            path, error = imagegen.generate(
                _cfg(root), "一隻貓", should_stop=lambda: True)
        self.assertIsNone(path)
        self.assertEqual(error, "已由使用者停止")
        popen.assert_not_called()

    def test_masked_edit_stopped_after_prepare_never_spawns_qwen_or_flux(self):
        root = _fake_masked_edit_root("exit 91")
        source = root / "source.png"
        mask = root / "mask.png"
        source.write_bytes(b"source")
        mask.write_bytes(b"mask")

        def prepare(_root, *args):
            Path(args[3]).parent.mkdir(parents=True, exist_ok=True)
            Path(args[3]).write_bytes(b"source")
            Path(args[4]).write_bytes(b"mask")
            return {"width": 16, "height": 16}, None

        with mock.patch.object(imagegen, "_mask_helper", side_effect=prepare), \
                mock.patch.object(imagegen.subprocess, "Popen") as popen:
            path, error = imagegen.fill(
                _cfg(root), "換裝", source, mask, should_stop=lambda: True)
        self.assertIsNone(path)
        self.assertEqual(error, "已由使用者停止")
        popen.assert_not_called()
        self.assertFalse((root / "output" / ".ccb-masked-edit").exists())


class StepwisePreviewTest(unittest.TestCase):
    def test_preview_history_is_bounded_without_pruning_a_live_job(self):
        parent = Path(tempfile.mkdtemp(prefix="ccb-preview-history-"))
        preserve = parent / "ccb-current"
        preserve.mkdir()
        active = parent / "ccb-other-live"
        active.mkdir()
        (active / imagegen._PREVIEW_ACTIVE).write_text(
            str(os.getpid()), encoding="ascii")
        for index in range(imagegen._PREVIEW_HISTORY_LIMIT + 5):
            directory = parent / f"ccb-old-{index:03d}"
            directory.mkdir()
            (directory / "step.png").write_bytes(b"old")

        imagegen._prune_preview_history(parent, preserve=preserve)
        terminal = [path for path in parent.iterdir()
                    if path not in {preserve, active}]
        self.assertLessEqual(len(terminal), imagegen._PREVIEW_HISTORY_LIMIT - 1)
        self.assertTrue(preserve.is_dir())
        self.assertTrue(active.is_dir())

    def test_preview_is_opt_in(self):
        root = _fake_root("""
            while [[ $# -gt 0 ]]; do
              [[ "$1" == "--stepwise-image-output-dir" ]] && exit 88
              [[ "$1" == "--output" ]] && OUT="$2"
              shift
            done
            printf x > "$OUT"
        """)
        path, error = imagegen.generate(_cfg(root), "貓")
        self.assertIsNone(error)
        self.assertTrue(path.is_file())

    def test_only_complete_monotonic_step_files_are_published(self):
        root = _fake_root(r'''
            while [[ $# -gt 0 ]]; do
              [[ "$1" == "--stepwise-image-output-dir" ]] && PREVIEW="$2"
              [[ "$1" == "--output" ]] && OUT="$2"
              shift
            done
            mkdir -p "$PREVIEW"
            printf '\211PNG\r\n\032\npartial' > "$PREVIEW/seed_1_step1of8.png"
            printf 'not a step' > "$PREVIEW/seed_1_composite.png"
            sleep 0.7
            printf '\211PNG\r\n\032\nbody\000\000\000\000IEND\256B\140\202' > "$PREVIEW/seed_1_step2of8.png"
            sleep 0.7
            printf x > "$OUT"
        ''')
        previews = []
        path, error = imagegen.generate(
            _cfg(root, image_preview_enabled=True), "貓",
            on_preview=lambda p, s, t, e: previews.append((p.name, s, t)))
        self.assertIsNone(error)
        self.assertTrue(path.is_file())
        self.assertEqual(previews, [("seed_1_step2of8.png", 2, 8)])
        preview_dirs = list((root / "output" / ".ccb-previews").iterdir())
        self.assertEqual(len(preview_dirs), 1)
        self.assertEqual([item.name for item in preview_dirs[0].iterdir()],
                         ["seed_1_step2of8.png"])

    def test_preview_observer_failure_does_not_fail_final_image(self):
        root = _fake_root(r'''
            while [[ $# -gt 0 ]]; do
              [[ "$1" == "--stepwise-image-output-dir" ]] && PREVIEW="$2"
              [[ "$1" == "--output" ]] && OUT="$2"
              shift
            done
            mkdir -p "$PREVIEW"
            printf '\211PNG\r\n\032\nbody\000\000\000\000IEND\256B\140\202' > "$PREVIEW/seed_1_step1of8.png"
            sleep 0.7
            printf x > "$OUT"
        ''')
        calls = []
        def fail_preview(*_args):
            calls.append(1)
            raise RuntimeError("UI broken")
        path, error = imagegen.generate(
            _cfg(root, image_preview_enabled=True), "貓",
            on_preview=fail_preview)
        self.assertIsNone(error)
        self.assertTrue(path.is_file())
        self.assertEqual(calls, [1], "同一步 observer 失敗不可每 0.5 秒重試")


class ProgressAndMemoryTest(unittest.TestCase):
    """1791 秒沒跑完那次，畫面上只有「已經 N 秒」——看不出卡在哪（R-I5b）。"""

    def _root(self, script):
        return _fake_root(script)

    def test_step_progress_is_reported(self):
        """mflux 的進度條用 \r 蓋回去，逐行讀抓不到；要逐塊讀。"""
        root = _fake_root("""
            while [[ $# -gt 0 ]]; do
              [[ "$1" == "--output" ]] && OUT="$2"
              shift
            done
            printf '  7%%|##   | 2/30 [00:30<07:00]\r' >&2
            printf ' 40%%|####  | 12/30 [03:00<04:30]\r' >&2
            sleep 1.2
            printf 'fake' > "$OUT"
        """)
        acts = []
        beat = imagegen.HEARTBEAT_SECONDS
        imagegen.HEARTBEAT_SECONDS = 0.3      # 不然要等 15 秒才發一次心跳
        try:
            path, error = imagegen.generate(_cfg(root, image_timeout=30),
                                            "一隻貓", on_activity=acts.append)
        finally:
            imagegen.HEARTBEAT_SECONDS = beat
        self.assertIsNone(error)
        self.assertTrue(any("第 12/30 步" in a for a in acts), acts)

    def test_memory_is_released_before_the_run(self):
        """30-step 本來就慢；仍要避免再讓兩顆 MLX 競爭頻寬並推進 swap。"""
        root = _fake_root('while [[ $# -gt 0 ]]; do [[ "$1" == "--output" ]] '
                          '&& OUT="$2"; shift; done; printf x > "$OUT"')
        acts, calls = [], []
        imagegen.generate(_cfg(root), "一隻貓", on_activity=acts.append,
                          free_memory=lambda: calls.append(1) or True)
        self.assertEqual(len(calls), 1, "算圖前要先放掉權重")
        self.assertTrue(any("放掉 LLM" in a for a in acts), acts)

    def test_a_failure_to_release_never_blocks_the_run(self):
        """放不掉就照跑——騰記憶體是加分，不是前提。"""
        root = _fake_root('while [[ $# -gt 0 ]]; do [[ "$1" == "--output" ]] '
                          '&& OUT="$2"; shift; done; printf x > "$OUT"')
        def boom():
            raise RuntimeError("server 沒回應")
        path, error = imagegen.generate(_cfg(root), "一隻貓", free_memory=boom)
        self.assertIsNone(error)
        self.assertTrue(path.is_file())

    def test_nothing_to_release_says_nothing(self):
        root = _fake_root('while [[ $# -gt 0 ]]; do [[ "$1" == "--output" ]] '
                          '&& OUT="$2"; shift; done; printf x > "$OUT"')
        acts = []
        imagegen.generate(_cfg(root), "一隻貓", on_activity=acts.append,
                          free_memory=lambda: False)
        self.assertFalse([a for a in acts if "放掉 LLM" in a])


if __name__ == "__main__":
    unittest.main()
