"""工具層：Qwen 能實際操作專案的 7 個工具。

為什麼是這 7 個、而且參數型別只有 string / boolean？

* **只給 7 個**：教材（AI-Agent 精讀課 ch4 實驗 4-5）實測，工具一多，
  小模型的選擇準確率會明顯掉下來；120 個工具全量注入對 Qwen3-4B 是災難。
  27B 好一些，但「讀/寫/改/列/找檔/找字/跑指令」已經覆蓋 90% 的實際需求，
  再多只是稀釋注意力。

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
import os
import re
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
                    "changed")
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
        if name == "run_bash" and details.get("returncode") not in (None, 0):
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
