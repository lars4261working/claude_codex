"""Workspace file operations with existing path and read-version checks."""

from __future__ import annotations

from typing import TYPE_CHECKING
import fnmatch
import re
import stat

from ..sandbox import NEED_WRITE, ToolError
from .. import limits
from .. import provenance as provenance_mod
from .. import web as web_mod
from ._shared import (
    _arg,
    _require,
    _as_int,
    _as_bool,
    _is_probably_binary,
    _read_text,
    _walk,
    _provenance_store,
    _provenance_notice,
)

if TYPE_CHECKING:
    from ..tools import ToolContext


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

    store = _provenance_store(ctx)
    record = store.lookup(path)
    notice = _provenance_notice(ctx, store)
    body = "\n".join(rendered)
    if record is None:
        return header + "\n" + body + notice
    # 這個檔案是從網路進來的：內容進邊界，metadata 留在邊界外（照
    # read_webpage 的做法，邊界外只放核心自己驗證過的欄位）。
    #
    # 同時把來源記進事實紀錄，子代理的筆記才知道自己引用過外部資料。
    # 只設 url、不設 source_id：completion 判定「已讀來源」要兩個都有
    # （completion.py:384），所以 read_file 不會被誤算成讀過網頁。
    ctx.set_event_details(url=record.url)
    return (header + "\n" + provenance_mod.describe(record) + "\n\n"
            + web_mod.delimit_untrusted_content(body) + notice)


def _do_write_file(ctx: ToolContext, args: dict) -> str:
    ws = ctx.workspace
    ws.require(NEED_WRITE, "寫入檔案")
    path = ws.resolve(_require(args, "path"), for_write=True)
    content = _arg(args, "content")
    ctx.guard_mutation([path])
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
    # This is deliberately adjacent to the first filesystem mutation.  Earlier
    # reads may be arbitrarily old; mtime alone is not a sufficient stale-write
    # guard (and cannot represent an observed-absent target).
    ctx.guard_mutation([path])
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    except OSError as exc:
        raise ToolError(f"寫入失敗：{exc}") from exc
    ctx.read_files[str(path)] = path.stat().st_mtime
    ctx.refresh_mutation([path])
    ctx.set_event_details(path=str(path),
                          changed=not existed or original != content)
    line_count = content.count("\n") + (1 if content and not content.endswith("\n") else 0)
    return (f"已寫入 {ws.display(path)}（{line_count} 行，{len(content)} 字元）。")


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

    ctx.guard_mutation([path])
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
    ctx.guard_mutation([path])
    try:
        path.write_text(updated, encoding="utf-8")
    except OSError as exc:
        raise ToolError(f"寫入失敗：{exc}") from exc
    ctx.read_files[str(path)] = path.stat().st_mtime
    ctx.refresh_mutation([path])
    ctx.set_event_details(path=str(path), changed=True)
    where = f"{count} 處" if replace_all else "1 處"
    return f"已修改 {ws.display(path)}（取代 {where}）。"


def _do_list_dir(ctx: ToolContext, args: dict) -> str:
    ws = ctx.workspace
    path = ws.resolve(_arg(args, "path", ".") or ".", must_exist=True)
    if not path.is_dir():
        raise ToolError(f"{ws.display(path)} 不是目錄，請改用 read_file。")
    try:
        entries = [entry for entry in path.iterdir()
                   if not (ctx.worker_mode and entry.name.casefold() == ".git")]
        entries.sort(key=lambda p: p.name.lower())
    except OSError as exc:
        raise ToolError(f"無法列出目錄：{exc}") from exc

    shown, omitted = limits.clip_lines(entries, limits.LIST_MAX_ENTRIES)
    lines = []
    for entry in shown:
        try:
            info = entry.lstat()
            if stat.S_ISLNK(info.st_mode):
                lines.append(f"{entry.name}@\t(symlink，未跟隨)")
            elif stat.S_ISDIR(info.st_mode):
                lines.append(f"{entry.name}/")
            elif stat.S_ISREG(info.st_mode):
                lines.append(f"{entry.name}\t{limits.human_size(info.st_size)}")
            else:
                lines.append(f"{entry.name}\t(special file，未讀取)")
        except OSError:
            lines.append(f"{entry.name}\t(無法讀取)")
    header = f"{ws.display(path)}/ 共 {len(entries)} 項"
    if omitted:
        header += f"（只顯示前 {limits.LIST_MAX_ENTRIES} 項，省略 {omitted} 項）"
    return header + "\n" + "\n".join(lines) if lines else header + "\n（空目錄）"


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
        if ctx.should_stop is not None and ctx.should_stop():
            raise ToolError("glob_files 已由使用者停止。")
        rel = candidate.relative_to(base).as_posix()
        if fnmatch.fnmatch(rel, pattern) or fnmatch.fnmatch(candidate.name, pattern):
            try:
                matches.append((candidate.lstat().st_mtime, candidate))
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


def _do_search_text(ctx: ToolContext, args: dict) -> str:
    ws = ctx.workspace
    pattern = _require(args, "pattern")
    base = ws.resolve(_arg(args, "path", ".") or ".", must_exist=True)
    file_glob = _arg(args, "glob").strip()
    ignore_case = _as_bool(args, "ignore_case", False)
    max_results = _as_int(args, "max_results", limits.GREP_DEFAULT_RESULTS,
                          1, limits.GREP_MAX_RESULTS)
    try:
        # A model-controlled Python regex can hold the GIL indefinitely through
        # catastrophic backtracking, which makes worker wall-clock cancellation
        # ineffective.  Isolated workers therefore get deterministic literal
        # search; the parent retains the documented regex capability.
        compiled_pattern = re.escape(pattern) if ctx.worker_mode else pattern
        regex = re.compile(compiled_pattern, re.IGNORECASE if ignore_case else 0)
    except re.error as exc:
        raise ToolError(f"pattern 不是合法的正規表示式：{exc}") from exc

    candidates = [base] if base.is_file() else list(_walk(base))
    hits: list[str] = []
    scanned = 0
    truncated = False
    for candidate in candidates:
        if ctx.should_stop is not None and ctx.should_stop():
            raise ToolError("search_text 已由使用者停止。")
        try:
            candidate = ws.resolve(str(candidate), must_exist=True,
                                   must_be_file=True)
            info = candidate.lstat()
            if not stat.S_ISREG(info.st_mode) or candidate.is_symlink():
                continue
        except (OSError, ToolError):
            continue
        if file_glob and not (fnmatch.fnmatch(candidate.name, file_glob)
                              or fnmatch.fnmatch(
                                  candidate.relative_to(base).as_posix()
                                  if candidate != base else candidate.name,
                                  file_glob)):
            continue
        try:
            if info.st_size > limits.GREP_MAX_SCAN_BYTES:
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
