"""本機生圖：mflux + MLX 跑 Qwen-Image-2512。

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

import re
import subprocess
import threading
import time
from pathlib import Path

RUNNER_NAME = "mflux-generate-qwen"
BASE_MODEL = "qwen-image"
# 進度心跳的間隔：一張圖兩分鐘起跳，太久不吭聲會讓人以為當掉了
HEARTBEAT_SECONDS = 15
# 失敗時回報多少行輸出（mflux 的 traceback 重點在最後面）
ERROR_TAIL_LINES = 12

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


def find_runner(root) -> Path | None:
    """找 venv 裡的 mflux 進入點。沒有就回 None，由呼叫端給安裝提示。"""
    try:
        candidate = Path(root).expanduser() / ".venv" / "bin" / RUNNER_NAME
    except (OSError, ValueError):
        return None
    return candidate if candidate.is_file() else None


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
             on_activity=None, should_stop=None) -> tuple[Path | None, str | None]:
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

    def say(text: str) -> None:
        if on_activity:
            try:
                on_activity(text)
            except Exception:            # noqa: BLE001 —— UI 出事不該拖垮生圖
                pass

    out = output_path(root / "output")
    cmd = build_command(runner, cfg, prompt, out, text_mode=text_mode)
    steps = cmd[cmd.index("--steps") + 1]
    say(f"本機生圖：{steps} 步"
        + ("（文字／海報模式：不掛 LoRA，筆畫才不會糊）" if text_mode
           else "（Lightning LoRA）"))

    try:
        proc = subprocess.Popen(cmd, cwd=str(root), stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True,
                                errors="replace")
    except OSError as exc:
        return None, f"啟動生圖失敗：{exc}"

    collected: list[str] = []

    def drain() -> None:
        # **關管線的事只能由這個執行緒做。** 它會阻塞在 read() 上並握著緩衝區的
        # 鎖；別的執行緒呼叫 close() 會去搶那把鎖，於是一路卡到子行程放開管線為止
        # ——被 kill 掉的 bash 還有孫行程（sleep）握著它，實測卡了快一分鐘。
        try:
            for line in proc.stdout:          # type: ignore[union-attr]
                collected.append(line.rstrip())
                del collected[:-200]          # 只留尾巴，進度條會刷出上萬行
        except (OSError, ValueError):
            pass
        finally:
            try:
                proc.stdout.close()           # type: ignore[union-attr]
            except (OSError, ValueError):
                pass

    threading.Thread(target=drain, daemon=True).start()

    timeout = int(cfg.get("image_timeout") or 1800)
    started = time.time()
    beat = started
    while proc.poll() is None:
        time.sleep(0.5)
        now = time.time()
        if should_stop is not None and should_stop():
            _kill(proc)
            return None, "已由使用者停止"
        if now - started > timeout:
            _kill(proc)
            return None, f"生圖超過 {timeout} 秒仍未完成，已中止"
        if now - beat >= HEARTBEAT_SECONDS:
            beat = now
            say(f"生圖中… 已經 {int(now - started)} 秒")

    if proc.returncode != 0:
        tail = "\n".join(collected[-ERROR_TAIL_LINES:]) or "（沒有輸出）"
        return None, f"生圖失敗（退出碼 {proc.returncode}）：\n{tail}"
    if not out.is_file():
        return None, f"生圖結束但找不到輸出檔：{out}"
    say(f"完成，耗時 {int(time.time() - started)} 秒")
    return out, None


def _kill(proc) -> None:
    """先禮後兵：terminate 收不掉就 kill。

    留著一個吃 39 GB 的孤兒行程比什麼都糟——使用者按了停止就是要它馬上放手。
    """
    try:
        proc.terminate()
        proc.wait(timeout=5)
    except (subprocess.TimeoutExpired, OSError):
        try:
            proc.kill()
        except OSError:
            pass
