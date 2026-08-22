"""產生假的 claude / codex CLI 執行檔（bash+python stub），供 backends 測試用。

每個 stub 會把收到的 argv 寫到 <stub>.argv，方便斷言指令組裝正確；
stdout 印出指定的 JSONL 行，可模擬各種串流情境——完全不呼叫真實模型。
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

_counter = [0]


def make_cli(tmp: Path, stdout_lines: list[str], exit_code: int = 0,
             stderr_bytes: int = 0, ignore_sigterm: bool = False,
             sleep_between: float = 0.0) -> Path:
    """建立一個 stub CLI，回傳其路徑。

    stdout_lines：逐行印到 stdout 的字串（呼叫端通常放 json.dumps 結果）。
    stderr_bytes：印到 stderr 的位元組數（測 stderr 大量輸出不死鎖）。
    ignore_sigterm：忽略 SIGTERM（測 stop() 的 SIGKILL 升級）。
    """
    _counter[0] += 1
    n = _counter[0]
    py = tmp / f"cli_{n}.py"
    argv_out = tmp / f"cli_{n}.argv"

    src = [
        "import sys, json, time, signal",
        f"open({str(argv_out)!r}, 'w').write(json.dumps(sys.argv[1:], ensure_ascii=False))",
    ]
    if ignore_sigterm:
        src.append("signal.signal(signal.SIGTERM, signal.SIG_IGN)")
    if stderr_bytes:
        src.append(f"sys.stderr.write('E' * {stderr_bytes}); sys.stderr.flush()")
    for line in stdout_lines:
        src.append(f"print({line!r}); sys.stdout.flush()")
        if sleep_between:
            src.append(f"time.sleep({sleep_between})")
    if ignore_sigterm:
        src.append("time.sleep(30)")   # 撐著，等 SIGKILL
    src.append(f"sys.exit({exit_code})")
    py.write_text("\n".join(src), encoding="utf-8")

    sh = tmp / f"cli_{n}.sh"
    sh.write_text(f"#!/bin/bash\nexec python3 {py} \"$@\"\n", encoding="utf-8")
    sh.chmod(sh.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    return sh


def read_argv(cli_path: Path) -> list[str]:
    argv_file = cli_path.parent / (cli_path.stem + ".argv")
    return json.loads(argv_file.read_text(encoding="utf-8"))
