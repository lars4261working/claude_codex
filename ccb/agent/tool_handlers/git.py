"""Fixed Git operations and validated patch application."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING
import shlex
import subprocess

from ..sandbox import NEED_WRITE, ToolError
from ..git_safety import SAFE_GIT_PREFIX, safe_git_env
from .. import limits
from ._shared import (
    _arg,
    _as_int,
    _as_bool,
)

if TYPE_CHECKING:
    from ..tools import ToolContext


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


def _safe_git_env() -> dict[str, str]:
    # Kept as a private compatibility wrapper for focused tests/importers.
    return safe_git_env()


def _git_apply(ctx: ToolContext, patch: str, *, check: bool) -> subprocess.CompletedProcess:
    cmd = [*SAFE_GIT_PREFIX, "apply"]
    if check:
        cmd.append("--check")
    cmd += ["--whitespace=nowarn", "-"]
    try:
        return subprocess.run(cmd, cwd=str(ctx.workspace.root),
                              env=_safe_git_env(), input=patch, text=True,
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
    ctx.guard_mutation(targets)
    before = {path: path.read_bytes() if path.is_file() else None for path in targets}
    checked = _git_apply(ctx, patch, check=True)
    if checked.returncode:
        detail = (checked.stderr or checked.stdout or "git apply --check 失敗").strip()
        raise ToolError("patch 預檢失敗，沒有修改任何檔案：\n" + limits.clip(detail, 4000))
    # git apply --check can take observable time.  Recompare immediately before
    # the single mutating apply, while the task ownership lease remains held.
    ctx.guard_mutation(targets)
    applied = _git_apply(ctx, patch, check=False)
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
    ctx.refresh_mutation(targets)
    ctx.set_event_details(path=str(changed[0]), changed=True)
    shown = "、".join(ctx.workspace.display(path) for path in changed)
    return f"已原子套用 patch，修改 {len(changed)} 個檔案：{shown}"


def _run_git(ctx: ToolContext, argv: list[str]) -> str:
    try:
        proc = subprocess.run([*SAFE_GIT_PREFIX, *argv],
                              cwd=str(ctx.workspace.root), env=_safe_git_env(),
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
    argv = ["status", "--short", "--branch", "--untracked-files=normal",
            "--ignore-submodules=all"]
    raw = _arg(args, "path").strip()
    if raw:
        argv += ["--", _relative_git_path(ctx, raw)]
    output = _run_git(ctx, argv)
    return output or "工作樹乾淨，沒有未提交變更。"


def _do_git_diff(ctx: ToolContext, args: dict) -> str:
    context = _as_int(args, "context", 3, 0, 20)
    argv = ["diff", "--no-ext-diff", "--no-textconv", "--no-renames",
            f"--unified={context}"]
    if _as_bool(args, "staged", False):
        argv.append("--cached")
    raw = _arg(args, "path").strip()
    if raw:
        argv += ["--", _relative_git_path(ctx, raw)]
    output = _run_git(ctx, argv)
    return limits.clip(output, limits.BASH_MAX_OUTPUT_CHARS) if output else "沒有差異。"
