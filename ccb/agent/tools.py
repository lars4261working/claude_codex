"""工具層：Qwen 能實際操作專案的靜態工具註冊表。

為什麼是靜態註冊表＋動態工具包，而且參數型別只有 string / boolean？

* **每回合只給必要工具**：教材（AI-Agent 精讀課 ch4 實驗 4-5）實測，
  工具一多，小模型的選擇準確率會明顯掉下來。所有 schema 在這裡保持靜態，
  backend 只依任務挑選 chat/read/coding/image pack；意圖不明才退回完整集合。

* **參數只用 string / boolean**：mlx_lm 會用 `tool_parsers/qwen3_coder.py`
  解析 Qwen3 的 `<function=名稱><parameter=名稱>值</parameter></function>`
  格式，並**依 schema 的 type 做轉型**。轉型失敗（例如 `int("2000 行")`）
  會讓整個 tool call 被 mlx 靜默丟掉，我們連補救的機會都沒有。
  所以 schema 一律宣告 string（parser 對 string 是原樣回傳、絕不拋例外），
  數字由我們自己用 `_as_int()` 寬鬆轉型。這是刻意的防呆，不是偷懶。

* **schema 必須位元組穩定**：工具定義會進 system prompt 前綴，改一個字元就
  讓 KV cache 全部失效（教材 ch2「KV Cache 三鐵律」）。要改描述請一次改完，
  不要在執行期動態拼接。
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import shlex
import signal
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import limits
from .completion import ToolEvent
from .sandbox import NEED_EXEC, NEED_READ, NEED_WRITE, ToolError, Workspace

# 掃描時一律跳過的目錄名（省時間、也避免把 .git 內容餵給模型）
_SKIP_DIRS = {
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv",
    ".mypy_cache", ".pytest_cache", ".ruff_cache", "dist", "build",
    ".DS_Store", ".idea", ".vscode-test", "site-packages", ".next",
}
_BINARY_EXTS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".pdf", ".zip", ".gz",
    ".bz2", ".xz", ".tar", ".7z", ".mp3", ".mp4", ".mov", ".wav", ".safetensors",
    ".bin", ".pyc", ".so", ".dylib", ".o", ".a", ".class", ".jar", ".woff",
    ".woff2", ".ttf", ".otf", ".npy", ".npz", ".pkl", ".db", ".sqlite",
}


@dataclass
class ToolContext:
    """一個回合內共用的工具狀態。"""

    workspace: Workspace
    # 這個回合已經讀過的檔案 → 讀取當下的 mtime。write_file 用它擋「沒看過就覆寫」
    read_files: dict[str, float] = field(default_factory=dict)
    bash_timeout: int = limits.BASH_DEFAULT_TIMEOUT
    result_max_chars: int = limits.TOOL_RESULT_MAX_CHARS
    # 探索子代理的入口，由 loop 注入（工具層不該知道迴圈長什麼樣子）。
    # 子代理自己的 ctx 一定要是 None——不然它會再派一個子代理，無限往下。
    explore: Callable[[str, str], str] | None = None
    # 本機生圖的入口，同樣由 loop 注入。子代理不會有（它只該找事實，不該花
    # 兩分鐘畫圖），所以它的 ctx 這一格是 None。
    image: Callable[[str, str, str], str] | None = None
    # 這個回合的待辦清單（R-H24）。放在 ctx 而不是全域：一個回合就是一份計畫。
    todos: list[dict] = field(default_factory=list)
    # 問使用者（R-H25）。由 loop 注入，會**擋住**直到有答案或逾時。
    ask: Callable[[str, str], str] | None = None
    # 完成驗證器只信這份有順序的事實紀錄，不從模型措辭或 UI 文字猜測。
    events: list[ToolEvent] = field(default_factory=list)
    _event_details: dict = field(default_factory=dict, repr=False)

    def set_event_details(self, **details) -> None:
        self._event_details.update(details)

    def take_event_details(self) -> dict:
        details = dict(self._event_details)
        self._event_details.clear()
        return details

    def record_event(self, tool: str, ok: bool, **details) -> None:
        allowed = {key: details[key] for key in
                   ("path", "command", "returncode", "timed_out", "artifact",
                    "changed", "test_framework", "tests_passed",
                    "tests_failed", "tests_skipped")
                   if key in details}
        self.events.append(ToolEvent(sequence=len(self.events) + 1,
                                     tool=tool, ok=ok, **allowed))


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict
    need: int                       # sandbox.NEED_READ / NEED_WRITE / NEED_EXEC
    handler: Callable[[ToolContext, dict], str]
    summary: Callable[[dict], str]  # 給 UI 的一行摘要


# --------------------------------------------------------------- 參數小工具

def _arg(args: dict, name: str, default: str = "") -> str:
    value = args.get(name, default)
    if value is None:
        return default
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _require(args: dict, name: str) -> str:
    value = _arg(args, name).strip()
    if not value:
        raise ToolError(f"缺少必要參數 {name}。")
    return value


def _as_int(args: dict, name: str, default: int, low: int, high: int) -> int:
    """寬鬆轉型：模型常會回 "100"、"100 行"、"約 100" 這種東西。"""
    raw = _arg(args, name).strip()
    if not raw:
        return default
    match = re.search(r"-?\d+", raw)
    if not match:
        return default
    try:
        value = int(match.group())
    except ValueError:
        return default
    return max(low, min(high, value))


def _as_bool(args: dict, name: str, default: bool = False) -> bool:
    raw = args.get(name, None)
    if isinstance(raw, bool):
        return raw
    if raw is None:
        return default
    return str(raw).strip().lower() in ("true", "1", "yes", "y", "是", "on")


def _is_probably_binary(path: Path) -> bool:
    if path.suffix.lower() in _BINARY_EXTS:
        return True
    try:
        with path.open("rb") as handle:
            return b"\x00" in handle.read(4096)
    except OSError:
        return False


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise ToolError(f"讀取失敗：{exc}") from exc


def _walk(root: Path, *, follow_symlinks: bool = False):
    """走訪 root 底下的檔案，跳過 _SKIP_DIRS。"""
    for dirpath, dirnames, filenames in os.walk(root, followlinks=follow_symlinks):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS
                       and not d.startswith(".git")]
        for name in filenames:
            yield Path(dirpath) / name


# --------------------------------------------------------------- read_file

def _do_read_file(ctx: ToolContext, args: dict) -> str:
    ws = ctx.workspace
    path = ws.resolve(_require(args, "path"), must_exist=True, must_be_file=True)
    if not path.is_file():
        raise ToolError(f"{ws.display(path)} 是目錄，請改用 list_dir。")
    size = path.stat().st_size
    if size > limits.READ_MAX_FILE_BYTES:
        raise ToolError(
            f"{ws.display(path)} 有 {limits.human_size(size)}，超過單檔讀取上限。"
            f"請改用 search_text 找關鍵字，或用 offset/limit 分段讀。")
    if _is_probably_binary(path):
        raise ToolError(
            f"{ws.display(path)} 看起來是二進位檔（{limits.human_size(size)}），"
            f"不提供內容。")

    offset = _as_int(args, "offset", 1, 1, 10_000_000)
    limit = _as_int(args, "limit", limits.READ_DEFAULT_LINES, 1, limits.READ_MAX_LINES)

    lines = _read_text(path).splitlines()
    total = len(lines)
    start = min(offset, max(total, 1)) - 1
    chunk = lines[start:start + limit]
    ctx.read_files[str(path)] = path.stat().st_mtime

    if not chunk:
        return (f"{ws.display(path)} 共 {total} 行；"
                f"offset={offset} 已超過檔案結尾，沒有內容可讀。")

    rendered = []
    for index, text in enumerate(chunk, start=start + 1):
        if len(text) > limits.READ_MAX_LINE_CHARS:
            text = text[:limits.READ_MAX_LINE_CHARS] + f"…（本行剩餘 {len(text) - limits.READ_MAX_LINE_CHARS} 字元省略）"
        rendered.append(f"{index}\t{text}")

    header = f"{ws.display(path)}（共 {total} 行"
    end = start + len(chunk)
    if start > 0 or end < total:
        header += f"，本次顯示 {start + 1}–{end} 行"
        if end < total:
            header += f"，後面還有 {total - end} 行未讀"
    header += "）"
    return header + "\n" + "\n".join(rendered)


# --------------------------------------------------------------- write_file

def _do_write_file(ctx: ToolContext, args: dict) -> str:
    ws = ctx.workspace
    ws.require(NEED_WRITE, "寫入檔案")
    path = ws.resolve(_require(args, "path"), for_write=True)
    content = _arg(args, "content")
    existed = path.exists()
    original: str | None = None
    if existed:
        if path.is_dir():
            raise ToolError(f"{ws.display(path)} 是目錄，不能當成檔案寫入。")
        # 沒讀過就覆寫是最容易造成資料遺失的一步，硬性擋下（Claude Code 同款規則）
        if str(path) not in ctx.read_files:
            raise ToolError(
                f"{ws.display(path)} 已存在但你這回合還沒讀過它。"
                f"請先用 read_file 讀過再決定要不要覆寫；"
                f"若只是要改其中幾行，用 edit_file 更安全。")
        original = _read_text(path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    except OSError as exc:
        raise ToolError(f"寫入失敗：{exc}") from exc
    ctx.read_files[str(path)] = path.stat().st_mtime
    ctx.set_event_details(path=str(path),
                          changed=not existed or original != content)
    line_count = content.count("\n") + (1 if content and not content.endswith("\n") else 0)
    return (f"已寫入 {ws.display(path)}（{line_count} 行，{len(content)} 字元）。")


# --------------------------------------------------------------- edit_file

def _do_edit_file(ctx: ToolContext, args: dict) -> str:
    ws = ctx.workspace
    ws.require(NEED_WRITE, "修改檔案")
    path = ws.resolve(_require(args, "path"), must_exist=True, must_be_file=True,
                      for_write=True)
    old = _arg(args, "old_text")
    new = _arg(args, "new_text")
    if not old:
        raise ToolError("old_text 不可為空；要建立新檔請用 write_file。")
    if old == new:
        raise ToolError("old_text 與 new_text 相同，這個編輯沒有意義。")

    original = _read_text(path)
    count = original.count(old)
    if count == 0:
        raise ToolError(
            f"在 {ws.display(path)} 找不到 old_text。請先用 read_file 確認實際內容"
            f"（注意縮排與全形/半形空白必須完全一致）。")
    replace_all = _as_bool(args, "replace_all", False)
    if count > 1 and not replace_all:
        raise ToolError(
            f"old_text 在 {ws.display(path)} 出現 {count} 次，無法判斷要改哪一個。"
            f"請多帶前後文讓它唯一，或設 replace_all=true 全部取代。")

    updated = original.replace(old, new) if replace_all else original.replace(old, new, 1)
    try:
        path.write_text(updated, encoding="utf-8")
    except OSError as exc:
        raise ToolError(f"寫入失敗：{exc}") from exc
    ctx.read_files[str(path)] = path.stat().st_mtime
    ctx.set_event_details(path=str(path), changed=True)
    where = f"{count} 處" if replace_all else "1 處"
    return f"已修改 {ws.display(path)}（取代 {where}）。"


# --------------------------------------------------------------- list_dir

def _do_list_dir(ctx: ToolContext, args: dict) -> str:
    ws = ctx.workspace
    path = ws.resolve(_arg(args, "path", ".") or ".", must_exist=True)
    if not path.is_dir():
        raise ToolError(f"{ws.display(path)} 不是目錄，請改用 read_file。")
    try:
        entries = sorted(path.iterdir(),
                         key=lambda p: (not p.is_dir(), p.name.lower()))
    except OSError as exc:
        raise ToolError(f"無法列出目錄：{exc}") from exc

    shown, omitted = limits.clip_lines(entries, limits.LIST_MAX_ENTRIES)
    lines = []
    for entry in shown:
        try:
            if entry.is_dir():
                lines.append(f"{entry.name}/")
            else:
                lines.append(f"{entry.name}\t{limits.human_size(entry.stat().st_size)}")
        except OSError:
            lines.append(f"{entry.name}\t(無法讀取)")
    header = f"{ws.display(path)}/ 共 {len(entries)} 項"
    if omitted:
        header += f"（只顯示前 {limits.LIST_MAX_ENTRIES} 項，省略 {omitted} 項）"
    return header + "\n" + "\n".join(lines) if lines else header + "\n（空目錄）"


# --------------------------------------------------------------- glob_files

def _do_glob_files(ctx: ToolContext, args: dict) -> str:
    ws = ctx.workspace
    pattern = _require(args, "pattern")
    base = ws.resolve(_arg(args, "path", ".") or ".", must_exist=True)
    if not base.is_dir():
        raise ToolError(f"{ws.display(base)} 不是目錄。")
    if pattern.startswith("/"):
        raise ToolError("pattern 請用相對樣式（例如 **/*.py），不要以 / 開頭。")

    matches = []
    for candidate in _walk(base):
        rel = candidate.relative_to(base).as_posix()
        if fnmatch.fnmatch(rel, pattern) or fnmatch.fnmatch(candidate.name, pattern):
            try:
                matches.append((candidate.stat().st_mtime, candidate))
            except OSError:
                continue
    if not matches:
        return f"沒有符合 {pattern} 的檔案（搜尋範圍：{ws.display(base)}/）。"

    matches.sort(key=lambda item: item[0], reverse=True)   # 新到舊，最近改的最相關
    shown, omitted = limits.clip_lines(matches, limits.GLOB_MAX_RESULTS)
    lines = [ws.display(path) for _, path in shown]
    header = f"符合 {pattern} 的檔案共 {len(matches)} 個（依修改時間新到舊）"
    if omitted:
        header += f"，只列前 {limits.GLOB_MAX_RESULTS} 個，省略 {omitted} 個"
    return header + "：\n" + "\n".join(lines)


# --------------------------------------------------------------- search_text

def _do_search_text(ctx: ToolContext, args: dict) -> str:
    ws = ctx.workspace
    pattern = _require(args, "pattern")
    base = ws.resolve(_arg(args, "path", ".") or ".", must_exist=True)
    file_glob = _arg(args, "glob").strip()
    ignore_case = _as_bool(args, "ignore_case", False)
    max_results = _as_int(args, "max_results", limits.GREP_DEFAULT_RESULTS,
                          1, limits.GREP_MAX_RESULTS)
    try:
        regex = re.compile(pattern, re.IGNORECASE if ignore_case else 0)
    except re.error as exc:
        raise ToolError(f"pattern 不是合法的正規表示式：{exc}") from exc

    candidates = [base] if base.is_file() else list(_walk(base))
    hits: list[str] = []
    scanned = 0
    truncated = False
    for candidate in candidates:
        if file_glob and not (fnmatch.fnmatch(candidate.name, file_glob)
                              or fnmatch.fnmatch(
                                  candidate.relative_to(base).as_posix()
                                  if candidate != base else candidate.name,
                                  file_glob)):
            continue
        try:
            if candidate.stat().st_size > limits.GREP_MAX_SCAN_BYTES:
                continue
        except OSError:
            continue
        if _is_probably_binary(candidate):
            continue
        scanned += 1
        try:
            text = candidate.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for number, line in enumerate(text.splitlines(), start=1):
            if regex.search(line):
                if len(line) > limits.GREP_MAX_LINE_CHARS:
                    line = line[:limits.GREP_MAX_LINE_CHARS] + "…（本行截斷）"
                hits.append(f"{ws.display(candidate)}:{number}:{line}")
                if len(hits) >= max_results:
                    truncated = True
                    break
        if truncated:
            break

    if not hits:
        return (f"在 {ws.display(base)}（掃描 {scanned} 個檔案）找不到符合 "
                f"{pattern} 的內容。")
    header = f"找到 {len(hits)} 筆符合 {pattern} 的結果（掃描 {scanned} 個檔案）"
    if truncated:
        header += f"，已達 max_results={max_results} 上限，可能還有更多"
    return header + "：\n" + "\n".join(hits)


# --------------------------------------------------------------- run_bash

def _do_run_bash(ctx: ToolContext, args: dict) -> str:
    ws = ctx.workspace
    ws.require(NEED_EXEC, "執行指令")
    command = _require(args, "command")
    ctx.set_event_details(command=command, returncode=None, timed_out=False)
    ws.check_command(command)
    timeout = _as_int(args, "timeout", ctx.bash_timeout, 1, limits.BASH_MAX_TIMEOUT)

    env = dict(os.environ)
    env["CCB_AGENT"] = "1"          # 讓被呼叫的腳本能認出自己是被代理跑的
    env.pop("CLAUDECODE", None)
    started = time.time()
    try:
        proc = subprocess.run(
            ["/bin/bash", "-c", command],
            cwd=str(ws.root), env=env, timeout=timeout,
            stdin=subprocess.DEVNULL, capture_output=True, text=True,
            errors="replace", start_new_session=True,
        )
    except subprocess.TimeoutExpired as exc:
        ctx.set_event_details(returncode=None, timed_out=True)
        partial = ((exc.stdout or "") if isinstance(exc.stdout, str)
                   else (exc.stdout or b"").decode("utf-8", "replace"))
        return (f"指令逾時（{timeout} 秒）已被中止：{command.strip()[:200]}\n"
                f"逾時前的輸出：\n{limits.clip(partial, 4000)}")
    except OSError as exc:
        raise ToolError(f"無法執行指令：{exc}") from exc

    elapsed = time.time() - started
    ctx.set_event_details(returncode=proc.returncode, timed_out=False)
    parts = [f"$ {command.strip()}",
             f"（退出碼 {proc.returncode}，耗時 {elapsed:.1f} 秒）"]
    stdout = (proc.stdout or "").rstrip()
    stderr = (proc.stderr or "").rstrip()
    if stdout:
        parts.append("stdout:\n" + limits.clip(stdout, limits.BASH_MAX_OUTPUT_CHARS))
    if stderr:
        parts.append("stderr:\n" + limits.clip(stderr, limits.BASH_MAX_OUTPUT_CHARS // 2))
    if not stdout and not stderr:
        parts.append("（沒有任何輸出）")
    return "\n".join(parts)


# --------------------------------------------------------------- apply_patch

def _patch_path(value: str) -> str:
    """Parse one unified-diff header path without accepting timestamps/options."""
    raw = value.strip().split("\t", 1)[0]
    if "\\" in raw:
        raise ToolError("patch 路徑不可含反斜線跳脫；請直接使用 UTF-8 路徑。")
    try:
        pieces = shlex.split(raw)
    except ValueError as exc:
        raise ToolError(f"patch 路徑格式錯誤：{exc}") from exc
    if len(pieces) != 1:
        raise ToolError("patch 路徑含有未引用的空白，請用標準 unified diff 格式。")
    return _strip_patch_prefix(pieces[0])


def _strip_patch_prefix(path: str) -> str:
    if path.startswith(("a/", "b/")):
        path = path[2:]
    return path


def _patch_targets(ctx: ToolContext, patch: str) -> list[Path]:
    """Validate every old/new header before git sees the patch."""
    if "GIT binary patch" in patch or "Binary files " in patch:
        raise ToolError("apply_patch 只接受文字 unified diff，不接受二進位 patch。")
    lines = patch.splitlines()
    targets: list[Path] = []
    pairs = 0
    diff_blocks = 0
    index = 0
    while index < len(lines):
        line = lines[index]
        if line.startswith("diff --git "):
            raw_paths = line[len("diff --git "):]
            if "\\" in raw_paths:
                raise ToolError("diff --git 路徑不可含反斜線跳脫；請直接使用 UTF-8 路徑。")
            try:
                pieces = shlex.split(raw_paths)
            except ValueError as exc:
                raise ToolError(f"diff --git 路徑格式錯誤：{exc}") from exc
            if len(pieces) != 2:
                raise ToolError("diff --git 必須恰好包含舊、新兩個路徑。")
            old = _strip_patch_prefix(pieces[0])
            new = _strip_patch_prefix(pieces[1])
            if old != new:
                raise ToolError("apply_patch 目前不允許重新命名檔案。")
            target = ctx.workspace.resolve(new, for_write=True)
            if target not in targets:
                targets.append(target)
            diff_blocks += 1
            index += 1
            continue
        if line.startswith(("rename from ", "rename to ", "copy from ", "copy to ",
                            "deleted file mode ", "old mode ", "new mode ")):
            raise ToolError("apply_patch 不允許刪除、重新命名、複製或變更檔案模式。")
        if line.startswith("new file mode "):
            mode = line.removeprefix("new file mode ").strip()
            if mode not in {"100644", "100755"}:
                raise ToolError("apply_patch 只允許建立一般文字檔，不允許 symlink/submodule。")
        if not line.startswith("--- "):
            index += 1
            continue
        if index + 1 >= len(lines) or not lines[index + 1].startswith("+++ "):
            raise ToolError("patch 的 --- 後面缺少對應的 +++ 檔案標頭。")
        old = _patch_path(lines[index][4:])
        new = _patch_path(lines[index + 1][4:])
        pairs += 1
        if new == "/dev/null":
            raise ToolError("apply_patch 目前不允許刪除檔案；請明確告知使用者。")
        if old != "/dev/null" and old != new:
            raise ToolError("apply_patch 目前不允許重新命名檔案。")
        target = ctx.workspace.resolve(new, for_write=True)
        if target not in targets:
            targets.append(target)
        index += 2
    if diff_blocks and diff_blocks != pairs:
        raise ToolError("每個 diff --git 區塊都必須有一組 --- / +++ 文字檔標頭。")
    if not pairs or not targets:
        raise ToolError("找不到 unified diff 的 --- / +++ 檔案標頭。")
    return targets


def _git_apply(root: Path, patch: str, *, check: bool) -> subprocess.CompletedProcess:
    cmd = ["git", "apply"]
    if check:
        cmd.append("--check")
    cmd += ["--whitespace=nowarn", "-"]
    try:
        return subprocess.run(cmd, cwd=str(root), input=patch, text=True,
                              encoding="utf-8", errors="replace",
                              stdin=None, capture_output=True, timeout=30)
    except FileNotFoundError as exc:
        raise ToolError("找不到 git，請改用 edit_file / write_file。") from exc
    except subprocess.TimeoutExpired as exc:
        raise ToolError("git apply 超過 30 秒，沒有套用 patch。") from exc
    except OSError as exc:
        raise ToolError(f"無法執行 git apply：{exc}") from exc


def _do_apply_patch(ctx: ToolContext, args: dict) -> str:
    ctx.workspace.require(NEED_WRITE, "套用 patch")
    # 不能走 _require().strip()：unified diff 的 context line 以一個空白開頭，
    # 最後一行剛好是 context 時 strip 會把那個語法空白吃掉，整份 patch 變壞。
    patch = _arg(args, "patch").replace("\r\n", "\n")
    if not patch.strip():
        raise ToolError("缺少必要參數 patch。")
    if not patch.endswith("\n"):
        patch += "\n"
    targets = _patch_targets(ctx, patch)
    before = {path: path.read_bytes() if path.is_file() else None for path in targets}
    checked = _git_apply(ctx.workspace.root, patch, check=True)
    if checked.returncode:
        detail = (checked.stderr or checked.stdout or "git apply --check 失敗").strip()
        raise ToolError("patch 預檢失敗，沒有修改任何檔案：\n" + limits.clip(detail, 4000))
    applied = _git_apply(ctx.workspace.root, patch, check=False)
    if applied.returncode:
        detail = (applied.stderr or applied.stdout or "git apply 失敗").strip()
        raise ToolError("patch 套用失敗：\n" + limits.clip(detail, 4000))
    changed = []
    for path in targets:
        after = path.read_bytes() if path.is_file() else None
        if after != before[path]:
            changed.append(path)
        if path.is_file():
            ctx.read_files[str(path)] = path.stat().st_mtime
    if not changed:
        raise ToolError("patch 指令成功但檔案內容沒有改變。")
    ctx.set_event_details(path=str(changed[0]), changed=True)
    shown = "、".join(ctx.workspace.display(path) for path in changed)
    return f"已原子套用 patch，修改 {len(changed)} 個檔案：{shown}"


# --------------------------------------------------------------- git_status / git_diff

def _run_git(ctx: ToolContext, argv: list[str]) -> str:
    env = dict(os.environ)
    env["GIT_OPTIONAL_LOCKS"] = "0"
    try:
        proc = subprocess.run(["git", "--no-optional-locks", *argv],
                              cwd=str(ctx.workspace.root), env=env,
                              stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, encoding="utf-8", errors="replace",
                              timeout=30)
    except FileNotFoundError as exc:
        raise ToolError("找不到 git 執行檔。") from exc
    except subprocess.TimeoutExpired as exc:
        raise ToolError("git 指令超過 30 秒。") from exc
    except OSError as exc:
        raise ToolError(f"無法執行 git：{exc}") from exc
    if proc.returncode:
        detail = (proc.stderr or proc.stdout or "未知錯誤").strip()
        raise ToolError("git 讀取失敗：" + limits.clip(detail, 3000))
    return proc.stdout.rstrip()


def _relative_git_path(ctx: ToolContext, raw: str) -> str:
    path = ctx.workspace.resolve(raw, must_exist=True)
    try:
        return path.relative_to(ctx.workspace.root).as_posix()
    except ValueError as exc:
        raise ToolError("git 工具只接受專案根目錄內的路徑。") from exc


def _do_git_status(ctx: ToolContext, args: dict) -> str:
    argv = ["status", "--short", "--branch", "--untracked-files=normal"]
    raw = _arg(args, "path").strip()
    if raw:
        argv += ["--", _relative_git_path(ctx, raw)]
    output = _run_git(ctx, argv)
    return output or "工作樹乾淨，沒有未提交變更。"


def _do_git_diff(ctx: ToolContext, args: dict) -> str:
    context = _as_int(args, "context", 3, 0, 20)
    argv = ["diff", "--no-ext-diff", f"--unified={context}"]
    if _as_bool(args, "staged", False):
        argv.append("--cached")
    raw = _arg(args, "path").strip()
    if raw:
        argv += ["--", _relative_git_path(ctx, raw)]
    output = _run_git(ctx, argv)
    return limits.clip(output, limits.BASH_MAX_OUTPUT_CHARS) if output else "沒有差異。"


# --------------------------------------------------------------- run_tests

def _detect_test_command(root: Path) -> tuple[str, str]:
    if (root / "tests" / "run_all.py").is_file():
        return "python-unittest", "python3 tests/run_all.py"
    if any((root / name).is_file() for name in
           ("pytest.ini", "conftest.py", "tox.ini")):
        return "pytest", "python3 -m pytest"
    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        text = _read_text(pyproject)[:100_000]
        if "pytest" in text.lower():
            return "pytest", "python3 -m pytest"
    if (root / "tests").is_dir() and any((root / "tests").glob("test*.py")):
        return "python-unittest", "python3 -m unittest discover -s tests -v"
    package = root / "package.json"
    if package.is_file():
        try:
            data = json.loads(_read_text(package))
        except json.JSONDecodeError:
            data = {}
        if isinstance(data, dict) and isinstance(data.get("scripts"), dict) \
                and data["scripts"].get("test"):
            return "npm", "npm test"
    choices = (
        ("Cargo.toml", "cargo", "cargo test"),
        ("go.mod", "go", "go test ./..."),
        ("Package.swift", "swift", "swift test"),
    )
    for marker, framework, command in choices:
        if (root / marker).is_file():
            return framework, command
    makefile = root / "Makefile"
    if makefile.is_file() and re.search(r"(?m)^test\s*:", _read_text(makefile)):
        return "make", "make test"
    raise ToolError("無法自動判斷測試指令；請在 run_tests 的 command 明確填入。")


def _test_framework(command: str) -> str:
    low = command.lower()
    for needle, name in (("pytest", "pytest"), ("unittest", "python-unittest"),
                         ("npm", "npm"), ("cargo", "cargo"), ("go test", "go"),
                         ("swift test", "swift"), ("xcodebuild", "xcode"),
                         ("make", "make")):
        if needle in low:
            return name
    return "test"


def _parse_test_counts(text: str) -> tuple[int | None, int | None, int | None]:
    passed = failed = skipped = None
    # pytest: "12 passed, 2 failed, 1 skipped"
    for count, label in re.findall(r"(\d+)\s+(passed|failed|errors?|skipped)",
                                   text, re.IGNORECASE):
        value = int(count)
        label = label.lower()
        if label == "passed":
            passed = value
        elif label.startswith("fail") or label.startswith("error"):
            failed = (failed or 0) + value
        elif label == "skipped":
            skipped = value
    # unittest: "Ran 12 tests" plus OK / FAILED (...)
    ran = re.search(r"Ran\s+(\d+)\s+tests?", text, re.IGNORECASE)
    if ran and passed is None:
        total = int(ran.group(1))
        details = re.search(r"FAILED\s*\(([^)]*)\)", text, re.IGNORECASE)
        failures = 0
        if details:
            failures = sum(int(n) for n in re.findall(r"(?:failures|errors)=(\d+)",
                                                       details.group(1)))
        if details:
            failed = failures
            passed = max(0, total - failures)
        elif re.search(r"\bOK\b", text):
            failed, passed = 0, total
    return passed, failed, skipped


def _do_run_tests(ctx: ToolContext, args: dict) -> str:
    ctx.workspace.require(NEED_EXEC, "執行測試")
    command = _arg(args, "command").strip()
    if command:
        from .completion import is_test_command
        if not is_test_command(command):
            raise ToolError("run_tests 只接受可辨識的測試指令；一般指令請用 run_bash。")
        framework = _test_framework(command)
    else:
        framework, command = _detect_test_command(ctx.workspace.root)
    ctx.workspace.check_command(command)
    argv, env_updates = _test_argv(command)
    timeout = _as_int(args, "timeout", ctx.bash_timeout, 1, limits.BASH_MAX_TIMEOUT)
    env = dict(os.environ)
    env.update(env_updates)
    env["CCB_AGENT"] = "1"
    env.pop("CLAUDECODE", None)
    started = time.time()
    try:
        proc = subprocess.run(argv,
                              cwd=str(ctx.workspace.root), env=env,
                              timeout=timeout, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, errors="replace",
                              start_new_session=True)
    except subprocess.TimeoutExpired as exc:
        ctx.set_event_details(command=command, returncode=None, timed_out=True,
                              test_framework=framework)
        partial = ((exc.stdout or "") if isinstance(exc.stdout, str)
                   else (exc.stdout or b"").decode("utf-8", "replace"))
        return (f"測試逾時（{timeout} 秒）已中止；runner={framework}\n"
                + limits.clip(partial, 4000))
    except OSError as exc:
        raise ToolError(f"無法執行測試：{exc}") from exc
    combined = "\n".join(part for part in (proc.stdout, proc.stderr) if part)
    passed, failed, skipped = _parse_test_counts(combined)
    ctx.set_event_details(command=command, returncode=proc.returncode,
                          timed_out=False, test_framework=framework,
                          tests_passed=passed, tests_failed=failed,
                          tests_skipped=skipped)
    counts = []
    for label, value in (("passed", passed), ("failed", failed),
                         ("skipped", skipped)):
        if value is not None:
            counts.append(f"{label}={value}")
    header = (f"測試結果：runner={framework}；exit={proc.returncode}；"
              f"耗時={time.time() - started:.1f}s"
              + ("；" + "；".join(counts) if counts else ""))
    return header + ("\n" + limits.clip(combined.rstrip(),
                                         limits.BASH_MAX_OUTPUT_CHARS)
                     if combined.strip() else "\n（沒有輸出）")


def _test_argv(command: str) -> tuple[list[str], dict[str, str]]:
    """Parse one test command without giving it a shell or control operators."""
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|<>")
        lexer.whitespace_split = True
        lexer.commenters = ""
        tokens = list(lexer)
        if any(token and all(char in ";&|<>" for char in token) for token in tokens):
            raise ToolError("run_tests 不接受 shell 串接、管線或重新導向；請直接執行單一測試 runner。")
        argv = shlex.split(command, posix=True)
    except ValueError as exc:
        raise ToolError(f"測試指令格式錯誤：{exc}") from exc
    env_updates: dict[str, str] = {}
    while argv and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", argv[0], re.DOTALL):
        key, value = argv.pop(0).split("=", 1)
        env_updates[key] = value
    if not argv:
        raise ToolError("測試指令缺少 runner。")
    return argv, env_updates


# --------------------------------------------------------------- 摘要（給 UI）

# 活動列的摘要「不在這裡截斷」的幾個：指令與 prompt 是使用者最想看全文的東西
# （實際要求：「要讓我能點開看內容」）。截斷是**顯示層**的事——渲染層收合成
# 一行、點一下展開（R-U20b）。這裡只把換行壓成空白，讓它排得成一行。
SUMMARY_MAX_CHARS = 4_000


def _short(text: str, n: int = 60) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[:n] + "…"


def _full(text: str) -> str:
    """壓成單行但不截斷（上限只是防呆）。"""
    return _short(text, SUMMARY_MAX_CHARS)


# --------------------------------------------------------------- 工具表

def _do_explore(ctx: ToolContext, args: dict) -> str:
    task = _arg(args, "task").strip()
    if not task:
        raise ToolError("explore 需要 task：要查清楚的那件事")
    if ctx.explore is None:
        raise ToolError("這個回合沒有探索子代理可用，請直接用 read_file / "
                        "search_text 自己查")
    return ctx.explore(task, _arg(args, "focus").strip())


_TODO_MARKS = {"x": "completed", "~": "in_progress", " ": "pending", "": "pending"}
_TODO_LINE = re.compile(r"^\s*(?:[-*]\s*)?\[(.?)\]\s*(.+?)\s*$")
_TODO_SHOW = {"completed": "[x]", "in_progress": "[~]", "pending": "[ ]"}
_TODO_EMPTY = re.compile(r"^\s*(?:[-*]\s*)?\[.?\]\s*$")


def parse_todos(text: str) -> list[dict]:
    """把一行一項的清單解析成 [{status, content}]。

    **刻意用純文字而不是 JSON 陣列**：R-T3 規定參數只能宣告 string/boolean
    （宣告 array 會讓 qwen3_coder parser 靜默丟掉整個 tool call），而且要 27B
    在 XML 參數裡寫出一串合法的巢狀 JSON，錯字機率遠高於寫三行 `[ ] 做什麼`。
    """
    todos: list[dict] = []
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        match = _TODO_LINE.match(line)
        if match:
            status = _TODO_MARKS.get(match.group(1).strip().lower(), "pending")
            content = match.group(2)
        else:
            # 只有標記沒有內容（例如「[ ]   」）——那不是一項，是空行
            if _TODO_EMPTY.match(line):
                continue
            status, content = "pending", line.lstrip("-* ").strip()
        if not content:
            continue
        todos.append({"status": status,
                      "content": limits.clip(content, limits.TODO_MAX_ITEM_CHARS)})
        if len(todos) >= limits.TODO_MAX_ITEMS:
            break
    return todos


def render_todos(todos: list[dict]) -> str:
    return "\n".join(f"{_TODO_SHOW[t['status']]} {t['content']}" for t in todos)


def _do_ask_user(ctx: ToolContext, args: dict) -> str:
    question = _arg(args, "question").strip()
    if not question:
        raise ToolError("ask_user 需要 question：你想問使用者什麼")
    if ctx.ask is None:
        raise ToolError("這個回合沒辦法問使用者。請用你現有的資訊做判斷，"
                        "並在回答裡說明你假設了什麼")
    return ctx.ask(question, _arg(args, "options"))


def _do_todo(ctx: ToolContext, args: dict) -> str:
    todos = parse_todos(_arg(args, "list"))
    if not todos:
        raise ToolError("todo 需要 list：一行一項，例如「[x] 讀原圖」")
    ctx.todos[:] = todos
    done = sum(1 for t in todos if t["status"] == "completed")
    return (f"清單已更新（{done}/{len(todos)} 完成）：\n{render_todos(todos)}\n"
            f"接著做「進行中」那一項。做完一項就再叫一次 todo 把它標成 [x]。")


def _do_generate_image(ctx: ToolContext, args: dict) -> str:
    prompt = _arg(args, "prompt").strip()
    if not prompt:
        raise ToolError("generate_image 需要 prompt：要畫什麼")
    if ctx.image is None:
        raise ToolError("這個回合不能生圖。請告訴使用者可以自己打 "
                        "`/image <描述>`，或切到 /codex 用它的 imagegen")
    return ctx.image(prompt, _arg(args, "text_mode"),
                     _arg(args, "edit_source"))


TOOL_SPECS: tuple[ToolSpec, ...] = (
    ToolSpec(
        name="read_file",
        description=(
            "讀取專案裡某個文字檔的內容，回傳帶行號的文字（格式：行號 tab 內容）。"
            "預設從第 1 行讀最多 2000 行；檔案很長時用 offset/limit 分段讀。"
            "要修改檔案前一定要先用這個工具讀過。二進位檔與超大檔會被拒絕。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string",
                         "description": "檔案路徑，相對於專案根目錄，例如 ccb/cli.py"},
                "offset": {"type": "string",
                           "description": "從第幾行開始讀（1 起算的整數字串），選填，預設 1"},
                "limit": {"type": "string",
                          "description": "最多讀幾行（整數字串），選填，預設 2000"},
            },
            "required": ["path"],
        },
        need=NEED_READ, handler=_do_read_file,
        summary=lambda a: f"read_file {_short(a.get('path', ''))}",
    ),
    ToolSpec(
        name="write_file",
        description=(
            "把完整內容寫入檔案（覆蓋整個檔案），必要時自動建立上層目錄。"
            "只適合建立新檔或整檔重寫；只改幾行請改用 edit_file。"
            "若檔案已存在，必須先用 read_file 讀過才允許覆寫。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "檔案路徑，相對於專案根目錄"},
                "content": {"type": "string", "description": "要寫入的完整檔案內容"},
            },
            "required": ["path", "content"],
        },
        need=NEED_WRITE, handler=_do_write_file,
        summary=lambda a: f"write_file {_short(a.get('path', ''))}",
    ),
    ToolSpec(
        name="edit_file",
        description=(
            "把檔案中的一段文字換成另一段，用來做精準的小幅修改。"
            "old_text 必須和檔案內容逐字相符（含縮排），且預設必須只出現一次；"
            "若會出現多次，請多帶前後文讓它唯一，或設 replace_all=true。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "檔案路徑，相對於專案根目錄"},
                "old_text": {"type": "string", "description": "要被取代的原文（逐字相符）"},
                "new_text": {"type": "string", "description": "取代成的新內容"},
                "replace_all": {"type": "boolean",
                                "description": "是否取代全部出現處，選填，預設 false"},
            },
            "required": ["path", "old_text", "new_text"],
        },
        need=NEED_WRITE, handler=_do_edit_file,
        summary=lambda a: f"edit_file {_short(a.get('path', ''))}",
    ),
    ToolSpec(
        name="list_dir",
        description=(
            "列出某個目錄底下的檔案與子目錄（目錄在前，附檔案大小）。"
            "用來快速了解專案結構；不確定檔案在哪時先用這個或 glob_files。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string",
                         "description": "目錄路徑，相對於專案根目錄，選填，預設為專案根目錄"},
            },
            "required": [],
        },
        need=NEED_READ, handler=_do_list_dir,
        summary=lambda a: f"list_dir {_short(a.get('path', '.') or '.')}",
    ),
    ToolSpec(
        name="glob_files",
        description=(
            "用萬用字元樣式找檔案，結果依修改時間新到舊排序。"
            "例如 pattern='**/*.py' 找所有 Python 檔、pattern='test_*.py' 找測試檔。"
            "只想知道「檔案在哪」時用它，比 search_text 快很多。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "pattern": {"type": "string",
                            "description": "萬用字元樣式，例如 **/*.py 或 README*"},
                "path": {"type": "string",
                         "description": "搜尋起點目錄，選填，預設為專案根目錄"},
            },
            "required": ["pattern"],
        },
        need=NEED_READ, handler=_do_glob_files,
        summary=lambda a: f"glob_files {_short(a.get('pattern', ''))}",
    ),
    ToolSpec(
        name="search_text",
        description=(
            "在專案檔案內容中用正規表示式搜尋，回傳 檔案:行號:該行內容。"
            "要找某個函式、變數、字串出現在哪裡時用它。"
            "可用 glob 限定檔案種類（例如 glob='*.py'）以加快速度。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "pattern": {"type": "string",
                            "description": "正規表示式，例如 def build_prompt"},
                "path": {"type": "string",
                         "description": "搜尋起點目錄或單一檔案，選填，預設為專案根目錄"},
                "glob": {"type": "string",
                         "description": "只搜尋符合此樣式的檔名，例如 *.py，選填"},
                "ignore_case": {"type": "boolean",
                                "description": "是否忽略大小寫，選填，預設 false"},
                "max_results": {"type": "string",
                                "description": "最多回傳幾筆（整數字串），選填，預設 100"},
            },
            "required": ["pattern"],
        },
        need=NEED_READ, handler=_do_search_text,
        summary=lambda a: f"search_text {_full(a.get('pattern', ''))}",
    ),
    ToolSpec(
        name="explore",
        description=(
            "把一件「去查清楚某件事」的工作交給探索子代理。"
            "它會自己讀檔、搜尋（唯讀，不會改任何東西），回來的是一段筆記。"
            "**要看很多檔案才答得出來的問題就用它**——那些檔案內容不會進到你的"
            "上下文，只有筆記會，所以你不會讀到一半就把前面的忘光。"
            "已經知道要看哪一個檔案時直接用 read_file 更快。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "task": {"type": "string",
                         "description": "要查清楚的事，寫成一個具體問題，"
                                        "例如「codex 的 session id 是怎麼解析出來的」"},
                "focus": {"type": "string",
                          "description": "從哪裡開始找的提示，例如 ccb/chat/，選填"},
            },
            "required": ["task"],
        },
        need=NEED_READ, handler=_do_explore,
        summary=lambda a: f"explore {_full(a.get('task', ''))}",
    ),
    ToolSpec(
        name="ask_user",
        description=(
            "**停下來問使用者一個問題，等他回答**。缺一個只有他知道的關鍵資訊時就用它"
            "——例如要用哪個檔案、要改成什麼字、兩種做法選哪一種。"
            "問完會擋住直到他回答，答案會回給你。"
            "**不要為了確認你已經知道的事而問**；也不要一次問一堆，一次問一件。"
            "如果只是你自己查得到的事（檔案內容、目錄結構），去查，不要問。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "question": {"type": "string",
                             "description": "要問的問題，一句話講完"},
                "options": {"type": "string",
                            "description": "建議選項，用 | 分隔，最多 4 個，"
                                           "例如「Studio|Channel|Anime」。"
                                           "沒有明確選項就留空，讓他自由回答"},
            },
            "required": ["question"],
        },
        need=NEED_READ, handler=_do_ask_user,
        # 只留一個短記號：問題本文在提問卡片裡，貼兩次只會洗版
        summary=lambda a: f"ask_user {_short(a.get('question', ''), 24)}",
    ),
    ToolSpec(
        name="todo",
        description=(
            "寫下或更新這個回合的工作清單。**要跑三個步驟以上的任務，動手前先叫一次**；"
            "每完成一項就再叫一次把它標成完成。"
            "清單會出現在每一輪的狀態列裡，所以你隨時看得到自己走到哪、"
            "哪一項已經試過了——這是避免在同一件事上原地打轉最有效的辦法。"
            "單一步驟的小事不需要用。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "list": {"type": "string",
                         "description": "整份清單（會整個取代舊的），一行一項，"
                                        "行首用 [ ] 未開始、[~] 進行中、[x] 已完成。"
                                        "例如：\n[x] 確認圖上的文字是不是可編輯圖層"
                                        "\n[~] 找可用的字型\n[ ] 疊字輸出"},
            },
            "required": ["list"],
        },
        need=NEED_READ, handler=_do_todo,
        summary=lambda a: f"todo {_short(' / '.join(a.get('list', '').split(chr(10))), 70)}",
    ),
    ToolSpec(
        name="generate_image",
        description=(
            "用本機 Qwen-Image 從零生圖，或用 Qwen-Image-Edit 修改附圖，"
            "存檔後直接顯示給使用者。**訊息裡有附圖時預設是精準改圖：原圖會真的"
            "傳給 edit 模型；不要聲稱只能重畫，也不要為是否具備改圖能力詢問使用者。**"
            "**一張要花約兩分鐘**，所以只有在使用者確實要一張圖時才呼叫，"
            "不要為了示範或補充說明而生圖。"
            "prompt 要具體：畫面主體、構圖、光線、風格、材質都寫出來。"
            "**畫面裡沒交代的文字元素，模型會自己編，而且幾乎必為亂碼**——"
            "所以要嘛把每一段文字都用「」寫清楚，要嘛明講背景留白。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "prompt": {"type": "string",
                           "description": "要畫的內容，越具體越好；圖上要出現的"
                                          "字用「」框起來"},
                "text_mode": {"type": "boolean",
                              "description": "畫面裡有指定文字時設 true（會用比較"
                                             "慢但筆畫清楚的設定）。留空會自動判斷"},
                "edit_source": {
                    "type": "boolean",
                    "description": "有附圖且使用者要修改它時設 true。留空時只要"
                                   "訊息有附圖就自動為 true；只有明確要忽略附圖、"
                                   "從零創作時才設 false",
                },
            },
            "required": ["prompt"],
        },
        # 用 NEED_WRITE 當閘門：它會落檔、吃掉 39 GB、跑兩分鐘。read-only
        # 的意思是「你只能看」，那就不該包含這種有實體代價的動作。
        need=NEED_WRITE, handler=_do_generate_image,
        summary=lambda a: f"generate_image {_full(a.get('prompt', ''))}",
    ),
    ToolSpec(
        name="apply_patch",
        description=(
            "用標準 unified diff 一次套用多個精準修改。會先驗證全部 hunk 與"
            "工作區路徑，預檢通過才原子套用；目前不允許刪檔或重新命名。"
            "patch 必須含 `--- a/路徑`、`+++ b/路徑` 與 `@@` hunk。"
            "小幅單點修改仍可用 edit_file。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "patch": {"type": "string",
                          "description": "完整 unified diff 文字"},
            },
            "required": ["patch"],
        },
        need=NEED_WRITE, handler=_do_apply_patch,
        summary=lambda a: f"apply_patch {_short(a.get('patch', '').splitlines()[0] if a.get('patch') else '')}",
    ),
    ToolSpec(
        name="git_status",
        description=(
            "以唯讀方式查看 Git 分支與工作樹狀態，不經 shell、不修改 index。"
            "可選填 path 只看專案內某個路徑。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string",
                         "description": "專案內路徑，選填；空白看整個 repo"},
            },
            "required": [],
        },
        need=NEED_READ, handler=_do_git_status,
        summary=lambda a: f"git_status {_short(a.get('path', '.') or '.')}",
    ),
    ToolSpec(
        name="git_diff",
        description=(
            "以唯讀方式查看 Git diff，不經 shell、不修改 index/worktree。"
            "可選 staged、path 與 context；輸出過長會明確截斷。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "專案內路徑，選填"},
                "staged": {"type": "boolean",
                           "description": "true 看已暫存差異，預設 false"},
                "context": {"type": "string",
                            "description": "每個 hunk 的上下文行數，預設 3"},
            },
            "required": [],
        },
        need=NEED_READ, handler=_do_git_diff,
        summary=lambda a: ("git_diff " + ("--staged " if a.get("staged") else "")
                           + _short(a.get("path", ".") or ".")),
    ),
    ToolSpec(
        name="run_tests",
        description=(
            "執行測試並回傳結構化 runner、退出碼、耗時與可辨識的通過/失敗數。"
            "command 留空會從專案檔案自動判斷 pytest/unittest/npm/cargo/go/swift/"
            "make；明確填入時只接受真正的測試指令。一般指令請用 run_bash。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "command": {"type": "string",
                            "description": "測試指令，選填；空白時自動判斷"},
                "timeout": {"type": "string",
                            "description": "逾時秒數，選填，預設 120，上限 600"},
            },
            "required": [],
        },
        need=NEED_EXEC, handler=_do_run_tests,
        summary=lambda a: f"run_tests {_full(a.get('command', '') or '（自動判斷）')}",
    ),
    ToolSpec(
        name="run_bash",
        description=(
            "在專案根目錄執行一行 bash 指令，回傳退出碼與 stdout/stderr。"
            "適合跑測試、看 git 狀態、執行腳本。"
            "破壞性指令（rm -rf、sudo、關機等）與網路指令（curl、git push 等）"
            "會被安全規則擋下；需要那些請直接告訴使用者自己執行。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "command": {"type": "string",
                            "description": "要執行的 bash 指令，例如 python3 tests/run_all.py"},
                "timeout": {"type": "string",
                            "description": "逾時秒數（整數字串），選填，預設 120，上限 600"},
            },
            "required": ["command"],
        },
        need=NEED_EXEC, handler=_do_run_bash,
        summary=lambda a: f"run_bash {_full(a.get('command', ''))}",
    ),
)

TOOLS: dict[str, ToolSpec] = {spec.name: spec for spec in TOOL_SPECS}


def available_tools(workspace: Workspace,
                    allowed: list[str] | None = None) -> list[ToolSpec]:
    """依權限等級與白名單過濾出這個工作區真正能用的工具。"""
    names = set(allowed) if allowed else None
    return [spec for spec in TOOL_SPECS
            if workspace.allows(spec.need) and (names is None or spec.name in names)]


_CORE_READ = {"read_file", "list_dir", "glob_files", "search_text",
              "explore", "ask_user", "todo"}
_GIT_READ = {"git_status", "git_diff"}
_CODING = {"write_file", "edit_file", "apply_patch", "run_tests", "run_bash"}
_IMAGE = {"generate_image", "ask_user", "todo"}

_IMAGE_WORDS = re.compile(
    r"(?:生圖|生成圖|畫(?:一|張|個)|改圖|修圖|編輯圖片|重繪|圖片|照片|海報|"
    r"插圖|logo|icon|poster|image|photo|picture)", re.IGNORECASE)
_IMAGE_ACTION = re.compile(
    r"(?:請|幫我|直接|把|將|想要|要).{0,30}(?:生|生成|畫|修改|編輯|改成|換成|"
    r"移除|加上)|(?:generate|draw|edit|retouch)\b", re.IGNORECASE)
_CODE_WORDS = re.compile(
    r"(?:程式|代碼|原始碼|code|bug|函式|類別|模組|repo|repository|專案|測試|"
    r"pytest|unittest|git\b|\.py\b|\.js\b|\.ts\b|\.go\b|\.rs\b|\.swift\b|"
    r"\.md\b|\.json\b|\.ya?ml\b|\.toml\b|\.sh\b|\.html?\b|\.css\b|"
    r"\.rb\b|\.php\b|\.java\b|\.kt\b|\.c(?:pp)?\b|\.h\b|\.cs\b|\.sql\b)",
    re.IGNORECASE)
_CODE_ACTION = re.compile(
    r"(?:修復|修正|修好|修改|更新|實作|實現|新增|建立|重構|套用|patch|"
    r"跑測試|執行測試|fix\b|modify\b|update\b|implement\b|refactor\b|test\b|"
    r"add\b|create\b|write\b|remove\b)",
    re.IGNORECASE)
_READ_ACTION = re.compile(
    r"(?:找|搜尋|列出|讀取|查看|檢查|分析|審查|review|search|find|list|read|"
    r"inspect|diff|status)", re.IGNORECASE)
_PROJECT_HINT = re.compile(
    r"(?:檔案|資料夾|目錄|設定|工作區|workspace|file|folder|directory|config|"
    r"terminal|終端|shell|指令)", re.IGNORECASE)


def select_tools_for_task(specs: list[ToolSpec], text: str, *,
                          has_images: bool = False) -> tuple[str, list[ToolSpec]]:
    """Return a conservative static pack; ambiguity deliberately keeps everything."""
    body = str(text or "").strip()
    names = {spec.name for spec in specs}

    image_intent = bool(_IMAGE_WORDS.search(body) and _IMAGE_ACTION.search(body))
    if has_images and re.search(r"(?:改成|換成|修改|編輯|重繪|移除|加上|保留)", body):
        image_intent = True
    code_intent = bool(_CODE_WORDS.search(body) and _CODE_ACTION.search(body))
    read_intent = bool((_CODE_WORDS.search(body) or _PROJECT_HINT.search(body))
                       and _READ_ACTION.search(body))

    # 同時像 code 與 image（例如「修正圖片處理程式」）時不能冒險砍工具。
    if image_intent and not code_intent:
        wanted = _IMAGE | ({"read_file"} if not has_images else set())
        return "image", [spec for spec in specs if spec.name in wanted]
    if code_intent and not image_intent:
        wanted = _CORE_READ | _GIT_READ | _CODING
        return "coding", [spec for spec in specs if spec.name in wanted]
    if read_intent and not image_intent:
        wanted = _CORE_READ | _GIT_READ
        return "read", [spec for spec in specs if spec.name in wanted]

    has_workspace_hint = bool(_CODE_WORDS.search(body) or _PROJECT_HINT.search(body)
                              or _IMAGE_WORDS.search(body))
    if body and not has_workspace_hint:
        return "chat", []
    # 空輸入或有專案線索但分類不夠確定：保留全部，不讓 heuristic 變成能力缺失。
    return "full", [spec for spec in specs if spec.name in names]


def openai_schema(specs: list[ToolSpec]) -> list[dict]:
    """轉成 OpenAI /v1/chat/completions 的 tools 欄位格式。"""
    return [{"type": "function",
             "function": {"name": spec.name,
                          "description": spec.description,
                          "parameters": spec.parameters}}
            for spec in specs]


def execute(ctx: ToolContext, name: str, args: dict) -> tuple[str, bool]:
    """執行一個工具。回傳 (給模型看的結果文字, 是否失敗)。

    **工具失敗不中斷會話**——錯誤訊息原樣回給模型，讓它自己修正後重試
    （教材 ch5 的故障恢復原則）。只有沙箱層的硬性拒絕才會一直失敗，
    那時迴圈的熔斷器會接手。
    """
    spec = TOOLS.get(name)
    if spec is None:
        ctx.record_event(name, False)
        usable = "、".join(sorted(TOOLS))
        return (f"錯誤：沒有名為 {name} 的工具。可用的工具是：{usable}。", True)
    if not ctx.workspace.allows(spec.need):
        ctx.record_event(name, False)
        return (f"錯誤：{name} 需要更高的權限，目前是 "
                f"{ctx.workspace.permission} 模式。", True)
    if not isinstance(args, dict):
        ctx.record_event(name, False)
        return (f"錯誤：{name} 的參數必須是物件，收到 {type(args).__name__}。", True)
    try:
        ctx.take_event_details()  # 清掉任何前一個 handler 沒消耗完的暫存資料
        output = limits.clip(spec.handler(ctx, args), ctx.result_max_chars)
        details = ctx.take_event_details()
        event_ok = not bool(details.get("timed_out"))
        if name in ("run_bash", "run_tests") \
                and details.get("returncode") not in (None, 0):
            event_ok = False
        ctx.record_event(name, event_ok, **details)
        # 非零退出碼本來就會完整回給模型，不把它提升成 ToolError；熔斷器仍只管
        # 工具本身壞掉。完成驗證器則會從結構化 returncode 判斷測試沒通過。
        return (output, False)
    except ToolError as exc:
        details = ctx.take_event_details()
        ctx.record_event(name, False, **details)
        return (f"錯誤：{exc}", True)
    except Exception as exc:                     # noqa: BLE001 —— 工具絕不能拖垮整個回合
        details = ctx.take_event_details()
        ctx.record_event(name, False, **details)
        return (f"錯誤：{name} 執行時發生非預期例外 "
                f"{type(exc).__name__}：{exc}", True)
