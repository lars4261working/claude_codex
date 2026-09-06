"""Test command recognition, evidence parsing and worker isolation."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING
import json
import os
import re
import shlex
import sys
import tempfile
import time

from ..sandbox import NEED_EXEC, ToolError
from ...jobs.processes import ProcessRequest, run_process
from .. import limits
from ._shared import (
    _arg,
    _as_int,
    _read_text,
)

if TYPE_CHECKING:
    from ..tools import ToolContext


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


def _worker_python_argv(argv: list[str]) -> list[str]:
    """Reduce worker tests to an in-process Python runner.

    Generic recognized runners still execute arbitrary repository code.  The OS
    sandbox below contains that code, and limiting it to one Python process lets
    us deny fork/exec so a test cannot daemonize beyond `/stop`'s process group.
    Parent-side `run_tests` keeps supporting every existing framework.
    """
    head = Path(argv[0]).name.lower()
    python = str(Path(sys.executable).resolve())
    if re.fullmatch(r"python(?:\d+(?:\.\d+)?)?", head):
        return [python, *argv[1:]]
    if head in {"pytest", "py.test"}:
        return [python, "-m", "pytest", *argv[1:]]
    raise ToolError(
        "隔離 worker 的 advisory run_tests 目前只允許 Python unittest/pytest；"
        "其他 runner 必須等 parent 合併後執行。")


def _sandbox_literal(path: str | Path) -> str:
    return json.dumps(str(Path(path).expanduser().resolve()), ensure_ascii=False)


def _worker_test_profile(root: Path, scratch: Path) -> str:
    python = Path(sys.executable).resolve()
    executable_paths = {python}
    # Homebrew/framework Python's small launcher execs this real app binary.
    for parent in python.parents:
        if parent.name == "bin":
            candidate = parent.parent / "Resources/Python.app/Contents/MacOS/Python"
            if candidate.is_file():
                executable_paths.add(candidate.resolve())
            break
    executable_rules = " ".join(
        f"(literal {_sandbox_literal(path)})" for path in executable_paths)
    python_roots = {Path(sys.prefix).resolve(), Path(sys.base_prefix).resolve()}
    read_paths = (
        root, scratch, *sorted(python_roots, key=str),
        Path("/System"), Path("/usr/bin"), Path("/usr/lib"),
        Path("/usr/libexec"), Path("/usr/sbin"),
        Path("/usr/share/locale"), Path("/usr/share/zoneinfo"),
    )
    read_rules = " ".join(
        (f"(literal {_sandbox_literal(path)}) "
         f"(subpath {_sandbox_literal(path)})") for path in read_paths
        if path.exists())
    metadata_paths = {
        ancestor
        for path in read_paths if path.exists()
        for ancestor in (path, *path.parents)
    }
    metadata_rules = " ".join(
        f"(literal {_sandbox_literal(path)})"
        for path in sorted(metadata_paths, key=str))
    git_admin = root / ".git"
    git_admin_rule = (
        f"(deny file-read* (literal {_sandbox_literal(git_admin)}) "
        f"(subpath {_sandbox_literal(git_admin)}))\n")
    return (
        "(version 1)\n"
        "(deny default)\n"
        "(import \"system.sb\")\n"
        # system.sb grants several broad compatibility reads.  Reset file reads
        # and then add only the detached checkout, scratch, interpreter and
        # immutable OS runtime trees needed to start Python.
        "(deny file-read*)\n"
        "(allow process*)\n"
        "(deny process-fork)\n"
        "(deny process-exec)\n"
        f"(allow process-exec {executable_rules})\n"
        f"(allow file-read-metadata {metadata_rules})\n"
        f"(allow file-read* {read_rules})\n"
        f"{git_admin_rule}"
        f"(allow file-write* (literal \"/dev/null\") "
        f"(subpath {_sandbox_literal(scratch)}))\n"
        "(deny network*)\n"
    )


def _do_run_tests(ctx: ToolContext, args: dict) -> str:
    from ..process_sandbox import run_sandboxed, validate_arguments
    if not ctx.worker_mode:
        validate_arguments(ctx, args)
    ctx.workspace.require(NEED_EXEC, "執行測試")
    command = _arg(args, "command").strip()
    if command:
        from ..completion import is_test_command
        if not is_test_command(command):
            raise ToolError("run_tests 只接受可辨識的測試指令；一般指令請用 run_bash。")
        framework = _test_framework(command)
    else:
        framework, command = _detect_test_command(ctx.workspace.root)
    ctx.workspace.check_command(command)
    argv, env_updates = _test_argv(command)
    timeout = _as_int(args, "timeout", ctx.bash_timeout, 1, limits.BASH_MAX_TIMEOUT)
    sandbox_tmp: tempfile.TemporaryDirectory | None = None
    if ctx.worker_mode:
        if env_updates:
            raise ToolError("隔離 worker 的 run_tests 不接受自訂環境變數。")
        if sys.platform != "darwin" or not Path("/usr/bin/sandbox-exec").is_file():
            raise ToolError(
                "目前平台沒有可驗證的 worker process sandbox；advisory tests fail closed。")
        argv = _worker_python_argv(argv)
        sandbox_tmp = tempfile.TemporaryDirectory(prefix="ccb-worker-tests-")
        scratch = Path(sandbox_tmp.name).resolve()
        profile = _worker_test_profile(ctx.workspace.root, scratch)
        argv = ["/usr/bin/sandbox-exec", "-p", profile, *argv]
        env = {key: os.environ[key] for key in
               ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TZ")
               if key in os.environ}
        env.update({
            "HOME": str(scratch), "TMPDIR": str(scratch),
            "XDG_CACHE_HOME": str(scratch / "cache"),
            "PYTHONPYCACHEPREFIX": str(scratch / "pycache"),
            "PYTHONDONTWRITEBYTECODE": "1",
            "CCB_WORKER_SANDBOX": "1",
        })
    else:
        env = dict(os.environ)
        env.update(env_updates)
    env["CCB_AGENT"] = "1"
    env.pop("CLAUDECODE", None)
    started = time.time()
    proc = None
    try:
        request = ProcessRequest(
            tuple(argv), ctx.workspace.root, env=env,
            timeout=timeout, producer="tests", output_bytes=16 * 1024)
        if ctx.worker_mode:
            proc = run_process(request, should_stop=ctx.should_stop,
                               after_cleanup=sandbox_tmp.cleanup if sandbox_tmp is not None else None)
        else:
            proc = run_sandboxed(ctx, request, env_updates=env_updates)
    except OSError as exc:
        raise ToolError(f"無法執行測試：{exc}") from exc
    stdout, stderr = proc.stdout, proc.stderr
    stopped, timed_out = proc.stopped, proc.timed_out
    returncode = proc.returncode
    if not proc.cleanup.released:
        ctx.set_event_details(command=command, returncode=None, timed_out=True)
        raise ToolError("測試清理尚未確認；工作仍持有資源，不能宣告已停止。")
    combined = "\n".join(part for part in (stdout, stderr) if part)
    passed, failed, skipped = _parse_test_counts(combined)
    ctx.set_event_details(command=command, returncode=returncode,
                          timed_out=bool(timed_out or stopped),
                          test_framework=framework,
                          tests_passed=passed, tests_failed=failed,
                          tests_skipped=skipped)
    if stopped:
        return (f"測試已由使用者停止；runner={framework}\n"
                + limits.clip(combined, 4000))
    if timed_out:
        return (f"測試逾時（{timeout} 秒）已中止；runner={framework}\n"
                + limits.clip(combined, 4000))
    counts = []
    for label, value in (("passed", passed), ("failed", failed),
                         ("skipped", skipped)):
        if value is not None:
            counts.append(f"{label}={value}")
    header = (f"測試結果：runner={framework}；exit={returncode}；"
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
