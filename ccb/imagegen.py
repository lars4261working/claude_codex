"""本機生圖、改圖與遮罩改圖：mflux + MLX 跑 Qwen Image 系列。

安裝與實測資料在 `~/Desktop/qwen_2512/README.md`（2026-08-22 在 M5 Max 上建的）。
這裡只負責「把那份 README 的結論變成程式碼」，不重新發明參數。

**README 第 5 節的兩個坑，一定要跟著設定走**（實測踩過）：

1. mflux 的 `--bake-lora` 預設是 **on**。掛了 Lightning LoRA 之後 bake 下去，
   **文字全部崩壞、整張失焦**。所以只要掛 LoRA 就一定要加 `--no-bake-lora`。
2. Lightning 是 CFG-distilled 的。用 mflux 預設的 guidance 3.5 會**畫面過暗**、
   暗部細節壓死。所以只要掛 LoRA 就一定要 `--guidance 1.0`。

這兩件事互相作用，是最陰險的部分——所以它們在 `build_command()` 裡是綁在一起的
（掛 LoRA ⇒ 兩個旗標一起加），不開放各自調整。

**文字／海報要走另一條路**：8 步 Lightning 的筆畫會糊，README 第 7 節的實測結論是
16 步、**不掛 LoRA**。所以 `text_mode` 不只是換步數，是連 LoRA 一起拿掉。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import threading
import time
from pathlib import Path

RUNNER_NAME = "mflux-generate-qwen"
EDIT_RUNNER_NAME = "mflux-generate-qwen-edit"
MASKED_EDIT_RUNNER_NAME = "qwen_masked_edit_runner.py"
BASE_MODEL = "qwen-image"
EDIT_BASE_MODEL = "qwen-image-edit"
DEFAULT_EDIT_MODEL = "mlx-community/qwen-image-edit-2511-8bit"
DEFAULT_EDIT_LORA = (
    "lightx2v/Qwen-Image-Edit-2511-Lightning:"
    "Qwen-Image-Edit-2511-Lightning-8steps-V1.0-bf16.safetensors"
)
DEFAULT_EDIT_LORA_SCALE = 1.0
DEFAULT_EDIT_STEPS = 8
DEFAULT_EDIT_GUIDANCE = 1.0
# 進度心跳的間隔：一張圖兩分鐘起跳，太久不吭聲會讓人以為當掉了
HEARTBEAT_SECONDS = 15
# tqdm 的「第幾步」：`12/30` 這種。抓最後一個就是當下進度。
_STEP = re.compile(rb"(\d{1,4})/(\d{1,4})")
_PREVIEW_FILE = re.compile(r"^seed_-?\d+_step(\d+)of(\d+)\.png$")
_PNG_HEADER = b"\x89PNG\r\n\x1a\n"
_PNG_END = b"\x00\x00\x00\x00IEND\xaeB\x60\x82"
_PREVIEW_ACTIVE = ".ccb-active"
_PREVIEW_HISTORY_LIMIT = 100
# 失敗時回報多少行輸出（mflux 的 traceback 重點在最後面）
ERROR_TAIL_LINES = 12
# 使用者停止時先讓 runner 正常清理；仍未退出才收掉整個 process group。
_TERMINATE_GRACE_SECONDS = 2.0
_KILL_GRACE_SECONDS = 5.0

# 會讓「文字渲染」變成成敗關鍵的字眼。命中就走 16 步不掛 LoRA（README 第 7 節）。
_TEXT_HINTS = (
    "海報", "poster", "banner", "橫幅", "標題", "字體", "字型", "書法", "毛筆",
    "招牌", "logo", "文字", "slogan", "標語", "封面", "卡片", "菜單", "選單",
    "簡報", "投影片", "傳單", "名片", "廣告",
)
# 「」『』"" 裡的字幾乎一定是要畫上去的字
_QUOTED = re.compile(r"[「『\"“][^」』\"”]{1,40}[」』\"”]")


def wants_text_mode(prompt: str) -> bool:
    """這個 prompt 是不是「文字／海報類」。

    判斷標準取自 README 第 7 節：畫面裡要出現指定的字，就不能用 8 步 Lightning。
    寧可誤判成文字模式——多花一分半鐘，好過拿到一張筆畫糊掉的圖。
    """
    text = prompt or ""
    return bool(_QUOTED.search(text)) or any(h in text.lower() for h in _TEXT_HINTS)


def _find_runner(root, name: str) -> Path | None:
    try:
        candidate = Path(root).expanduser() / ".venv" / "bin" / name
    except (OSError, ValueError):
        return None
    return candidate if candidate.is_file() else None


def find_runner(root) -> Path | None:
    """找 venv 裡的文字生圖入口。"""
    return _find_runner(root, RUNNER_NAME)


def find_edit_runner(root) -> Path | None:
    """找 venv 裡的 Qwen Image Edit 入口。"""
    return _find_runner(root, EDIT_RUNNER_NAME)


def find_masked_edit_runner(root) -> Path | None:
    """找 repo-owned Qwen latent-mask bridge 及可執行它的 image venv。"""
    script = Path(__file__).with_name(MASKED_EDIT_RUNNER_NAME)
    try:
        image_root = Path(root).expanduser()
    except (OSError, ValueError, TypeError):
        return None
    if (not script.is_file() or not _image_python(image_root).is_file()
            or find_edit_runner(image_root) is None):
        return None
    return script


def build_command(runner: Path, cfg: dict, prompt: str, out: Path, *,
                  text_mode: bool) -> list[str]:
    """組 mflux 的指令列。掛 LoRA 與那兩個旗標是綁在一起的，見模組說明。"""
    steps = int(cfg.get("image_text_steps" if text_mode else "image_steps") or 8)
    cmd = [str(runner),
           "-m", str(cfg.get("image_model") or ""),
           "--base-model", BASE_MODEL]
    lora = str(cfg.get("image_lora") or "").strip()
    if not text_mode and lora:
        cmd += ["--lora", lora, "1.0",
                # 這兩個不是可選項：見模組說明的坑 1 與坑 2
                "--no-bake-lora",
                "--guidance", "1.0"]
    cmd += ["--prompt", prompt,
            "--steps", str(steps),
            "--width", str(int(cfg.get("image_width") or 1328)),
            "--height", str(int(cfg.get("image_height") or 1328)),
            "--metadata", "--output", str(out)]
    return cmd


def build_edit_command(runner: Path, cfg: dict, prompt: str,
                       source_paths: list[Path], out: Path) -> list[str]:
    """組自然語言改圖命令；原圖是必要輸入，不能退化成文生圖。"""
    steps = int(cfg.get("image_edit_steps") or DEFAULT_EDIT_STEPS)
    model = str(cfg.get("image_edit_model") or DEFAULT_EDIT_MODEL)
    # 用 dict.get(key, default)，不是 `or default`：空字串是使用者明確關掉
    # Lightning、退回 30-step 基礎模型的開關，不能被偷偷換回預設 LoRA。
    lora = str(cfg.get("image_edit_lora", DEFAULT_EDIT_LORA) or "").strip()
    lora_scale = float(cfg.get("image_edit_lora_scale")
                       or DEFAULT_EDIT_LORA_SCALE)
    # Lightning 是 CFG-distilled；只要掛著就鎖 1.0，不能讓舊的 2.5 fallback
    # 設定把畫面弄壞。沒掛 LoRA 時才尊重基礎模型的 guidance 設定。
    guidance = (DEFAULT_EDIT_GUIDANCE if lora else
                float(cfg.get("image_edit_guidance") or DEFAULT_EDIT_GUIDANCE))
    cmd = [str(runner),
           "-m", model,
           "--base-model", EDIT_BASE_MODEL]
    if lora:
        cmd += ["--lora", lora, str(lora_scale),
                # 量化模型 bake Lightning 曾把畫面畫壞；保留 runtime adapter。
                "--no-bake-lora"]
    cmd += ["--prompt", prompt,
            "--steps", str(steps),
            "--guidance", str(guidance),
            "--image-paths", *(str(path) for path in source_paths),
            # 不指定 width / height：mflux 會依第一張原圖保留長寬比
            "--metadata", "--output", str(out)]
    return cmd


def build_masked_edit_command(python: Path, runner: Path, cfg: dict,
                              prompt: str, source_path: Path,
                              mask_path: Path, out: Path, *,
                              width: int, height: int) -> list[str]:
    """組 Qwen per-step latent-mask 命令，沿用 ordinary edit 的模型/LoRA。"""
    edit_cmd = build_edit_command(
        runner, cfg, prompt, [source_path], out)
    return [str(python), *edit_cmd,
            "--mask-path", str(mask_path),
            "--width", str(int(width)),
            "--height", str(int(height))]


def _image_python(root: Path) -> Path:
    return root / ".venv" / "bin" / "python"


def _mask_helper(root: Path, *args: str) -> tuple[dict | None, str | None]:
    """Run Pillow work inside the image venv; ccb's own Python stays stdlib-only."""
    python = _image_python(root)
    helper = Path(__file__).with_name("image_mask.py")
    if not python.is_file():
        return None, f"找不到圖片環境 Python：{python}"
    try:
        completed = subprocess.run(
            [str(python), str(helper), *args],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, timeout=60, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, f"遮罩預處理無法執行：{exc}"
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "未知錯誤").strip()
        return None, f"遮罩驗證失敗：{detail}"
    try:
        payload = json.loads(completed.stdout)
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        return None, f"遮罩預處理回傳無效資料：{exc}"
    if not isinstance(payload, dict):
        return None, "遮罩預處理回傳格式錯誤"
    return payload, None


def _resolve_input_image(raw, label: str) -> tuple[Path | None, str | None]:
    try:
        path = Path(raw).expanduser().resolve()
    except (OSError, ValueError, TypeError):
        return None, f"{label}路徑無效：{raw}"
    if not path.is_file():
        return None, f"找不到{label}：{path}"
    return path, None


def _preview_directory(root: Path, out: Path) -> Path:
    return root / "output" / ".ccb-previews" / out.stem


def _enable_previews(cfg: dict, cmd: list[str], root: Path,
                     out: Path) -> Path | None:
    if not bool(cfg.get("image_preview_enabled", False)):
        return None
    directory = _preview_directory(root, out)
    try:
        directory.mkdir(parents=True, exist_ok=True)
        (directory / _PREVIEW_ACTIVE).write_text(
            f"{os.getpid()}\n", encoding="ascii")
    except OSError:
        # Preview is an observer: failure to create its staging area must not
        # turn an otherwise valid image request into a failed inference.
        return None
    _prune_preview_history(directory.parent, preserve=directory)
    cmd += ["--stepwise-image-output-dir", str(directory)]
    return directory


def _preview_owner_alive(marker: Path) -> bool:
    """Keep another live ccb process's preview directory out of pruning."""
    try:
        pid = int(marker.read_text(encoding="ascii").strip())
    except (OSError, TypeError, ValueError):
        return False
    if pid < 1:
        return False
    if os.name != "posix":
        return True
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except (PermissionError, OSError):
        return True


def _prune_preview_history(parent: Path, *, preserve: Path | None = None) -> None:
    """Bound terminal job preview directories while never touching live jobs."""
    try:
        base = parent.resolve()
        entries = list(parent.iterdir())
    except (OSError, ValueError):
        return
    terminal: list[tuple[float, Path]] = []
    preserved = None
    if preserve is not None:
        try:
            preserved = preserve.resolve()
        except (OSError, ValueError):
            preserved = None
    for directory in entries:
        try:
            resolved = directory.resolve()
            if (resolved == preserved or resolved.parent != base
                    or directory.is_symlink() or not directory.is_dir()
                    or not directory.name.startswith("ccb-")):
                continue
            marker = directory / _PREVIEW_ACTIVE
            if marker.is_file() and _preview_owner_alive(marker):
                continue
            marker.unlink(missing_ok=True)
            terminal.append((directory.stat().st_mtime, directory))
        except OSError:
            continue
    keep_other = max(0, _PREVIEW_HISTORY_LIMIT - (1 if preserved else 0))
    for _mtime, directory in sorted(terminal, reverse=True)[keep_other:]:
        try:
            shutil.rmtree(directory)
        except OSError:
            pass


def _compact_preview_directory(directory: Path | None,
                               keep: Path | None) -> None:
    """At terminal keep only the latest served PNG, not all steps/composite."""
    if directory is None:
        return
    try:
        base = directory.resolve()
        keep_resolved = keep.resolve() if keep is not None else None
        for entry in directory.iterdir():
            resolved = entry.resolve()
            if resolved == keep_resolved and entry.is_file() and not entry.is_symlink():
                continue
            if entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry)
            else:
                entry.unlink(missing_ok=True)
        if keep_resolved is None:
            directory.rmdir()
        else:
            _prune_preview_history(base.parent, preserve=base)
    except (OSError, ValueError):
        pass


def _cleanup_masked_edit_work_dir(root: Path, directory: Path) -> None:
    """Delete only this invocation's controlled masked-edit staging."""
    try:
        base = (root / "output" / ".ccb-masked-edit").resolve()
        target = directory.resolve()
        if (target.parent != base or not target.name.startswith("ccb-")
                or target.is_symlink()):
            return
        shutil.rmtree(target)
        try:
            base.rmdir()
        except OSError:
            pass
    except OSError:
        pass


def _stop_requested(callback) -> bool:
    if callback is None:
        return False
    try:
        return bool(callback())
    except Exception:  # noqa: BLE001 - a broken observer must not spawn/kill work
        return False


def output_path(out_dir, stamp: str | None = None) -> Path:
    """產一個唯一的輸出檔名。

    要唯一是因為圖片會被複製進 `images_dir/<對話 id>/` 且**沿用原檔名**
    （`engine.store_image`），撞名就會拿到上一張圖。
    """
    stamp = stamp or time.strftime("%Y%m%d_%H%M%S")
    directory = Path(out_dir).expanduser()
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"ccb-{stamp}.png"
    serial = 1
    while path.exists():
        serial += 1
        path = directory / f"ccb-{stamp}-{serial}.png"
    return path


def generate(cfg: dict, prompt: str, *, text_mode: bool | None = None,
             free_memory=None,
             on_activity=None, should_stop=None,
             on_progress=None, on_preview=None) -> tuple[Path | None, str | None]:
    """跑一次生圖。回傳 (圖片路徑, 錯誤訊息)，兩者必有一個是 None。

    **不讀子行程的輸出來報進度**：mflux 用 tqdm，進度條是用 `\\r` 蓋回去的，
    沒有換行——照行讀會整整兩分鐘卡在同一個 readline。所以輸出丟給背景執行緒
    收著（失敗時要拿來報錯），進度由這裡自己按時間發心跳。
    """
    prompt = (prompt or "").strip()
    if not prompt:
        return None, "請描述你要的畫面，例如：/image 一隻貓坐在窗台上，逆光，淺景深"
    root = Path(str(cfg.get("image_root") or "")).expanduser()
    runner = find_runner(root)
    if runner is None:
        return None, (f"找不到本機生圖環境（{root}/.venv/bin/{RUNNER_NAME}）。"
                      f"請確認 image_root 設定，或依該資料夾的 README 安裝 mflux。")
    if text_mode is None:
        text_mode = wants_text_mode(prompt)

    out = output_path(root / "output")
    cmd = build_command(runner, cfg, prompt, out, text_mode=text_mode)
    preview_dir = _enable_previews(cfg, cmd, root, out)
    steps = cmd[cmd.index("--steps") + 1]
    started_message = (f"本機生圖：{steps} 步"
                       + ("（文字／海報模式：不掛 LoRA，筆畫才不會糊）"
                          if text_mode else "（Lightning LoRA）"))
    return _run_command(
        cfg, root, cmd, out, started_message=started_message,
        progress_label="生圖", timeout_key="image_timeout",
        on_activity=on_activity, should_stop=should_stop,
        free_memory=free_memory, on_progress=on_progress,
        on_preview=on_preview, preview_dir=preview_dir)


def edit(cfg: dict, prompt: str, source_paths, *, free_memory=None,
         on_activity=None, should_stop=None,
         on_progress=None, on_preview=None) -> tuple[Path | None, str | None]:
    """用 Qwen Image Edit 修改原圖，保留未要求變更的內容。"""
    prompt = (prompt or "").strip()
    if not prompt:
        return None, "請描述要修改什麼，例如：只把裙子改成黑色直筒長褲，其他不變"

    sources: list[Path] = []
    for raw in list(source_paths or [])[:4]:
        try:
            path = Path(raw).expanduser().resolve()
        except (OSError, ValueError, TypeError):
            return None, f"原圖路徑無效：{raw}"
        if not path.is_file():
            return None, f"找不到原圖：{path}"
        sources.append(path)
    if not sources:
        return None, "沒有可編輯的原圖；請先把圖片附在訊息裡"

    root = Path(str(cfg.get("image_root") or "")).expanduser()
    runner = find_edit_runner(root)
    if runner is None:
        return None, (f"找不到本機改圖入口（{root}/.venv/bin/{EDIT_RUNNER_NAME}）。"
                      f"請更新 image_root 裡的 mflux；不要改用文生圖冒充修改。")

    out = output_path(root / "output")
    cmd = build_edit_command(runner, cfg, prompt, sources, out)
    preview_dir = _enable_previews(cfg, cmd, root, out)
    steps = cmd[cmd.index("--steps") + 1]
    mode = "Lightning LoRA" if "--lora" in cmd else "基礎模型（無 LoRA）"
    return _run_command(
        cfg, root, cmd, out,
        started_message=(f"本機改圖：{steps} 步（Qwen-Image-Edit，{mode}，"
                         f"原圖 {len(sources)} 張）"),
        progress_label="改圖", timeout_key="image_edit_timeout",
        on_activity=on_activity, should_stop=should_stop,
        free_memory=free_memory, on_progress=on_progress,
        on_preview=on_preview, preview_dir=preview_dir)


def fill(cfg: dict, prompt: str, source_path, mask_path, *, free_memory=None,
         on_activity=None, should_stop=None,
         on_progress=None, on_preview=None) -> tuple[Path | None, str | None]:
    """Qwen per-step latent-mask edit plus an exact black-pixel fence.

    ``fill`` remains the public/job compatibility name.  It does not discover
    or invoke FLUX: the configured Qwen Image Edit model and LoRA do all model
    inference, while the repo runner applies the mask inside every denoise step.
    """
    prompt = (prompt or "").strip()
    if not prompt:
        return None, "請描述遮罩區域要改成什麼"
    source, error = _resolve_input_image(source_path, "原圖")
    if error:
        return None, error
    mask, error = _resolve_input_image(mask_path, "遮罩")
    if error:
        return None, error
    assert source is not None and mask is not None

    root = Path(str(cfg.get("image_root") or "")).expanduser()
    runner = find_masked_edit_runner(root)
    if runner is None:
        return None, ("找不到 Qwen 遮罩改圖入口。請確認 "
                      f"{root}/.venv/bin/{EDIT_RUNNER_NAME}、圖片環境 Python 與 "
                      f"repo 內 {MASKED_EDIT_RUNNER_NAME} 都存在；不會退回文生圖、"
                      "輸出後才裁貼或 FLUX。")

    out = output_path(root / "output")
    work_dir = root / "output" / ".ccb-masked-edit" / out.stem
    prepared_source = work_dir / "source.png"
    prepared_mask = work_dir / "mask.png"
    try:
        prepared, error = _mask_helper(
            root, "prepare", str(source), str(mask),
            str(prepared_source), str(prepared_mask))
        if error:
            return None, error
        if _stop_requested(should_stop):
            return None, "已由使用者停止"
        try:
            width = int(prepared["width"])  # type: ignore[index]
            height = int(prepared["height"])  # type: ignore[index]
            original_width = int(prepared.get("original_width", width))
            original_height = int(prepared.get("original_height", height))
        except (KeyError, TypeError, ValueError):
            return None, "遮罩預處理沒有回傳有效尺寸"
        if (width < 1 or height < 1 or original_width < 1 or original_height < 1
                or original_width > width or original_height > height
                or width % 16 or height % 16 or not prepared_source.is_file()
                or not prepared_mask.is_file()):
            return None, "遮罩預處理沒有產生有效的 16 倍數同尺寸工作檔"

        generated = work_dir / "generated.png"
        cmd = build_masked_edit_command(
            _image_python(root), runner, cfg, prompt,
            prepared_source, prepared_mask, generated,
            width=width, height=height)
        preview_dir = _enable_previews(cfg, cmd, root, out)
        steps = cmd[cmd.index("--steps") + 1]
        generated_path, error = _run_command(
            cfg, root, cmd, generated,
            started_message=(f"本機遮罩改圖：{steps} 步（Qwen-Image-Edit，"
                             "每步 latent mask；白色重繪、黑色終圖逐像素保留）"),
            progress_label="遮罩改圖", timeout_key="image_edit_timeout",
            on_activity=on_activity, should_stop=should_stop,
            free_memory=free_memory, on_progress=on_progress,
            on_preview=on_preview, preview_dir=preview_dir,
            finished_label="Qwen 遮罩推論階段完成")
        if error or generated_path is None:
            return None, error or "遮罩重繪沒有產生輸出"

        # The Qwen runner received the mask during every denoising step.  The
        # additional pixel fence guarantees exact black-area preservation even
        # though VAE receptive fields cross the latent-mask boundary.
        _, composite_error = _mask_helper(
            root, "composite", str(prepared_source), str(prepared_mask),
            str(generated_path), str(out),
            str(original_width), str(original_height))
        if composite_error:
            return None, ("Qwen 遮罩推論已完成，但無法套用黑區保留邊界："
                          f"{composite_error}")
        if not out.is_file():
            return None, f"遮罩重繪完成但找不到最終輸出檔：{out}"
        if on_activity is not None:
            try:
                on_activity("Qwen 遮罩改圖完成（黑區逐像素保留邊界已套用）")
            except Exception:  # noqa: BLE001 - UI observer is non-fatal
                pass
        return out, None
    finally:
        _cleanup_masked_edit_work_dir(root, work_dir)


def _run_command(cfg: dict, root: Path, cmd: list[str], out: Path, *,
                 started_message: str, progress_label: str, timeout_key: str,
                 on_activity=None, should_stop=None,
                 free_memory=None, on_progress=None, on_preview=None,
                 preview_dir: Path | None = None,
                 finished_label: str = "完成") -> tuple[Path | None, str | None]:
    """執行一個 mflux 命令；生圖與改圖共用停止、逾時、心跳與錯誤處理。"""
    def say(text: str) -> None:
        if on_activity:
            try:
                on_activity(text)
            except Exception:            # noqa: BLE001 —— UI 出事不該拖垮生圖
                pass

    last_preview_step = -1
    last_preview_path: Path | None = None

    def finish_preview() -> None:
        _compact_preview_directory(preview_dir, last_preview_path)

    if _stop_requested(should_stop):
        finish_preview()
        return None, "已由使用者停止"

    say(started_message)
    total_steps = 0
    try:
        total_steps = int(cmd[cmd.index("--steps") + 1])
    except (ValueError, IndexError):
        pass

    def report_progress(step: int | None, elapsed: float) -> None:
        if on_progress is None:
            return
        try:
            on_progress(step, total_steps or None, max(0.0, elapsed))
        except Exception:                       # noqa: BLE001 —— UI/job callback 不拖垮推論
            pass

    report_progress(None, 0.0)

    def report_preview(elapsed: float) -> None:
        nonlocal last_preview_step, last_preview_path
        if on_preview is None or preview_dir is None:
            return
        candidate = _latest_complete_preview(preview_dir, last_preview_step)
        if candidate is None:
            return
        path, step, total = candidate
        # Advance before invoking the observer: a broken UI must not be retried
        # every 0.5s with the same bitmap for the rest of a long inference.
        last_preview_step = step
        last_preview_path = path
        try:
            on_preview(path, step, total, max(0.0, elapsed))
        except Exception:               # noqa: BLE001 - preview observer is non-fatal
            return

    # 先把 LLM 的權重放掉再開跑。兩顆 MLX 疊在一起會競爭記憶體頻寬並推進 swap；
    # 後續乾淨重跑證明 30-step 改圖本身也很慢（1328² 實測 2063 秒），所以這不是
    # 唯一根因，但仍是不必要的額外成本。這是可逆的：server 還活著，下一次對話
    # 請求會自己重載（見 R-I4）。
    if free_memory is not None:
        try:
            if free_memory():
                say("已先放掉 LLM 的權重，把記憶體讓給這次算圖（等一下會自己重載）")
        except Exception:                # noqa: BLE001 —— 放不掉就照跑，不要卡住
            pass

    if _stop_requested(should_stop):
        finish_preview()
        return None, "已由使用者停止"

    try:
        # 不要 text=True：底下要用 os.read() 逐塊讀原始位元組
        proc = subprocess.Popen(
            cmd, cwd=str(root), stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            # mflux 入口可能再啟動 Python/MLX 子孫。POSIX 下把整棵 runner
            # 放進獨立 session，取消時才不會只收掉最外層 shell。
            start_new_session=(os.name == "posix"),
        )
    except OSError as exc:
        finish_preview()
        return None, f"啟動生圖失敗：{exc}"

    collected: list[str] = []
    progress = {"step": ""}

    def drain() -> None:
        # **關管線的事只能由這個執行緒做。** 它會阻塞在 read() 上並握著緩衝區的
        # 鎖；別的執行緒呼叫 close() 會去搶那把鎖，於是一路卡到子行程放開管線為止
        # ——被 kill 掉的 bash 還有孫行程（sleep）握著它，實測卡了快一分鐘。
        # **逐塊讀，不是逐行**：mflux 的進度條用 `\r` 蓋回去，整段推論可能一個
        # 換行都沒有——逐行讀會一路卡到結束，也就抓不到「現在第幾步」。
        buffer = b""
        try:
            while True:
                chunk = os.read(proc.stdout.fileno(), 4096)   # type: ignore[union-attr]
                if not chunk:
                    break
                buffer += chunk
                found = _STEP.findall(buffer)
                if found:
                    progress["step"] = (found[-1][0] + b"/" + found[-1][1]).decode()
                pieces = buffer.replace(b"\r", b"\n").split(b"\n")
                buffer = pieces.pop()
                collected.extend(piece.decode("utf-8", "replace")
                                 for piece in pieces if piece.strip())
                del collected[:-200]          # 只留尾巴，進度條會刷出上萬行
        except (OSError, ValueError):
            pass
        finally:
            try:
                proc.stdout.close()           # type: ignore[union-attr]
            except (OSError, ValueError):
                pass

    drain_thread = threading.Thread(target=drain, daemon=True)
    drain_thread.start()

    timeout = int(cfg.get(timeout_key) or cfg.get("image_timeout") or 1800)
    started = time.time()
    beat = started
    last_structured_step = ""
    while proc.poll() is None:
        time.sleep(0.5)
        now = time.time()
        report_preview(now - started)
        if _stop_requested(should_stop):
            _kill(proc)
            drain_thread.join(timeout=_KILL_GRACE_SECONDS)
            report_progress(_step_number(progress["step"]), now - started)
            finish_preview()
            return None, "已由使用者停止"
        if now - started > timeout:
            _kill(proc)
            drain_thread.join(timeout=_KILL_GRACE_SECONDS)
            report_progress(_step_number(progress["step"]), now - started)
            finish_preview()
            return None, f"{progress_label}超過 {timeout} 秒仍未完成，已中止"
        if progress["step"] and progress["step"] != last_structured_step:
            last_structured_step = progress["step"]
            report_progress(_step_number(last_structured_step), now - started)
        if now - beat >= HEARTBEAT_SECONDS:
            beat = now
            step = progress["step"]
            say(f"{progress_label}中…" + (f" 第 {step} 步" if step else "")
                + f"（已 {int(now - started)} 秒）")
            report_progress(_step_number(step), now - started)

    drain_thread.join(timeout=1.0)
    report_preview(time.time() - started)
    if proc.returncode != 0:
        tail = "\n".join(collected[-ERROR_TAIL_LINES:]) or "（沒有輸出）"
        finish_preview()
        return None, f"{progress_label}失敗（退出碼 {proc.returncode}）：\n{tail}"
    if not out.is_file():
        finish_preview()
        return None, f"{progress_label}結束但找不到輸出檔：{out}"
    elapsed = time.time() - started
    report_progress(total_steps or _step_number(progress["step"]), elapsed)
    say(f"{finished_label}，耗時 {int(elapsed)} 秒")
    finish_preview()
    return out, None


def _latest_complete_preview(
    directory: Path,
    after_step: int = -1,
) -> tuple[Path, int, int] | None:
    """Return the newest complete mflux step PNG, ignoring composite/partials."""
    try:
        entries = list(directory.iterdir())
    except (FileNotFoundError, NotADirectoryError, PermissionError, OSError):
        return None
    candidates: list[tuple[int, float, Path, int]] = []
    for path in entries:
        if path.is_symlink():
            continue
        match = _PREVIEW_FILE.fullmatch(path.name)
        if match is None:
            continue
        step = int(match.group(1))
        total = int(match.group(2))
        if step < 1 or step <= after_step or total < 1 or step > total:
            continue
        try:
            stat = path.stat()
        except OSError:
            continue
        if not path.is_file() or stat.st_size < len(_PNG_HEADER) + len(_PNG_END):
            continue
        try:
            with path.open("rb") as handle:
                if handle.read(len(_PNG_HEADER)) != _PNG_HEADER:
                    continue
                handle.seek(-len(_PNG_END), os.SEEK_END)
                if handle.read(len(_PNG_END)) != _PNG_END:
                    continue
        except (OSError, ValueError):
            continue
        candidates.append((step, stat.st_mtime, path, total))
    if not candidates:
        return None
    step, _mtime, path, total = max(candidates, key=lambda item: (item[0], item[1]))
    return path, step, total


def _step_number(value: str) -> int | None:
    try:
        return int(str(value).split("/", 1)[0]) if value else None
    except (TypeError, ValueError):
        return None


def _kill(proc) -> None:
    """先禮後兵地收掉 runner 與其子孫，回傳前完成 bounded cleanup。

    POSIX 的 ``Popen`` 會建立獨立 session，因此 process-group id 固定等於
    runner pid。即使最外層 shell 先收到 SIGTERM 退出，也仍要觀察那個 group，
    必要時送 SIGKILL；否則忽略 TERM 的 MLX 孫行程會繼續佔用記憶體，而圖片
    manager 已誤以為可以開始下一件工作。非 POSIX 平台保留直接 child fallback。
    """
    if os.name == "posix":
        pgid = proc.pid
        _signal_group(pgid, signal.SIGTERM)
        if not _wait_process_tree(proc, pgid, _TERMINATE_GRACE_SECONDS):
            _signal_group(pgid, signal.SIGKILL)
            _wait_process_tree(proc, pgid, _KILL_GRACE_SECONDS)
        return

    try:
        proc.terminate()
        proc.wait(timeout=_TERMINATE_GRACE_SECONDS)
    except (subprocess.TimeoutExpired, OSError):
        try:
            proc.kill()
            proc.wait(timeout=_KILL_GRACE_SECONDS)
        except (subprocess.TimeoutExpired, OSError):
            pass


def _signal_group(pgid: int, sig: int) -> None:
    try:
        os.killpg(pgid, sig)
    except (ProcessLookupError, PermissionError, OSError):
        pass


def _group_exists(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _wait_process_tree(proc, pgid: int, timeout: float) -> bool:
    """等 direct child 被 reap 且 process group 消失；不被 parent 提早退出騙過。"""
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        direct_done = proc.poll() is not None
        group_done = not _group_exists(pgid)
        if direct_done and group_done:
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        if not direct_done:
            try:
                proc.wait(timeout=min(0.05, remaining))
                continue
            except (subprocess.TimeoutExpired, OSError):
                pass
        time.sleep(min(0.05, remaining))
