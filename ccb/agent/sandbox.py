"""工作區沙箱：路徑邊界、權限等級、危險指令攔截。

設計取捨（重要，接手的人請先讀這段）：

* **路徑邊界是硬邊界**。所有工具拿到的路徑一律經過 `Workspace.resolve()`，
  它會 `resolve()`（跟著解 symlink）後檢查結果是否仍在專案根目錄底下。
  參考實作（claw-code）在這裡只做 canonicalize、沒有比對根目錄，
  等於 `../../..` 就能跑出去——這個坑我們補起來。

* **指令攔截是軟邊界**。黑名單擋得住「模型手滑」，擋不住蓄意繞過
  （`e""cho`、base64、寫個腳本再執行…）。macOS 上要真沙箱得用
  `sandbox-exec`，但它已被 Apple 標為 deprecated 且規則檔難維護，
  所以這裡誠實地只做黑名單 + cwd 限制 + 逾時，並在文件裡講清楚：
  **`full-access` 等於把 shell 交給模型**，只在你信任的專案裡開。

* **預設離線**。README 承諾「Qwen 的對話不會離開這台 Mac」。若工具層放任
  模型 `curl` 出去，這個承諾就破了——所以網路指令預設一律擋，
  要開得自己在 config.json 打開 `qwen_allow_network`。
"""

from __future__ import annotations

import re
from pathlib import Path

# 權限等級（低 → 高）。工具在 tools.py 宣告自己需要哪一級。
PERMISSION_LEVELS = {
    "read-only": 0,        # 只能讀：read_file / list_dir / glob_files / search_text
    "workspace-write": 1,  # 可在專案內寫檔、可執行指令（預設）
    "full-access": 2,      # 解除路徑邊界，等同把整台機器交出去
}
DEFAULT_PERMISSION = "workspace-write"

# 工具宣告的需求等級
NEED_READ = 0
NEED_WRITE = 1
NEED_EXEC = 1


class ToolError(Exception):
    """工具的可預期失敗。訊息會原樣回給模型，讓它自己修正後重試。"""


# --------------------------------------------------------------- 指令黑名單

# (正規表示式, 說明)。比對前會先把指令壓成單行小寫。
_DANGEROUS = [
    (r"\brm\s+(-[a-z]*\s+)*-[a-z]*[rf][a-z]*\s+(/|~|\$home)(\s|$|/\*)",
     "刪除家目錄或根目錄"),
    (r"\brm\s+-[a-z]*r[a-z]*f|\brm\s+-[a-z]*f[a-z]*r", "遞迴強制刪除（rm -rf）"),
    (r"\bmkfs(\.|\s)", "格式化檔案系統"),
    (r"\bdd\b[^|;]*\bof=/dev/", "以 dd 寫入區塊裝置"),
    (r">\s*/dev/(disk|sd|nvme|rdisk)", "覆寫區塊裝置"),
    (r"\b(shutdown|reboot|halt|poweroff)\b", "關機或重開機"),
    (r"\bdiskutil\s+(erase|partition|reformat)", "磁碟抹除"),
    (r"\bkillall\b|\bpkill\s+-9\b", "大範圍砍行程"),
    (r":\(\)\s*\{.*\};\s*:", "fork bomb"),
    (r"\b(sudo|doas)\b", "提權執行"),
    (r"\bsu\s+-?\s*(root|$)", "切換為 root"),
    (r"\bchown\s+.*\s+/(\s|$)|\bchmod\s+-r\s+777\s+/(\s|$)", "改根目錄權限"),
    (r"\blaunchctl\s+(unload|bootout)", "卸載系統服務"),
    (r"\bcsrutil\b|\bspctl\s+--master-disable", "關閉系統保護"),
    (r"\bgit\s+(push|reset\s+--hard\s+origin|clean\s+-[a-z]*f[a-z]*d)",
     "會影響遠端或不可逆的 git 操作"),
    (r"\bhistory\s+-c|\brm\s+.*\.(zsh|bash)_history", "清除指令歷史"),
]

# 網路指令（qwen_allow_network=false 時擋掉，維持「對話不出這台機器」的承諾）
_NETWORK = [
    (r"\b(curl|wget|aria2c|httpie|http)\b", "HTTP 下載"),
    (r"\b(nc|ncat|netcat|telnet|ftp|socat)\b", "原始網路連線"),
    (r"\b(ssh|scp|sftp)\b", "遠端登入或傳檔"),
    (r"\brsync\b[^|;]*::|\brsync\b[^|;]*@", "遠端 rsync"),
    (r"\bgit\s+(clone|fetch|pull|push|remote\s+add|ls-remote)", "git 網路操作"),
    (r"\b(pip3?|uv|poetry)\s+install\b", "pip 安裝套件（會連網）"),
    (r"\b(npm|pnpm|yarn|bun)\s+(install|add|i)\b", "npm 安裝套件（會連網）"),
    (r"\bbrew\s+(install|upgrade|update|fetch)\b", "Homebrew 安裝（會連網）"),
    (r"\b(conda|mamba)\s+(install|create|update)\b", "conda 安裝（會連網）"),
]

_DANGEROUS_RE = [(re.compile(p), why) for p, why in _DANGEROUS]
_NETWORK_RE = [(re.compile(p), why) for p, why in _NETWORK]


def _normalise(command: str) -> str:
    """壓成單行小寫，讓黑名單不必處理換行與縮排。"""
    return re.sub(r"\s+", " ", command.strip().lower())


class Workspace:
    """一個受限的工作目錄。所有檔案工具都必須透過它取得實際路徑。"""

    def __init__(self, root, permission: str = DEFAULT_PERMISSION,
                 allow_network: bool = False,
                 allow_web: bool = False,
                 extra_denylist: list[str] | None = None,
                 extra_roots: list | None = None,
                 write_scopes: list | tuple | None = None,
                 deny_git_admin: bool = False):
        self.root = Path(root).expanduser().resolve()
        # 額外的**唯讀**根目錄（/scope 加的）。刻意只放寬讀取：
        # 使用者想問「另一個資料夾裡那份文件在說什麼」是很常見的需求，
        # 但那不代表他要讓模型去改那邊的檔案。要寫入還是只能在專案內。
        self.extra_roots: list[Path] = []
        for item in (extra_roots or []):
            try:
                resolved = Path(str(item)).expanduser().resolve()
            except (OSError, RuntimeError, ValueError):
                continue
            if resolved.is_dir() and resolved not in self.extra_roots:
                self.extra_roots.append(resolved)
        self.permission = (permission if permission in PERMISSION_LEVELS
                           else DEFAULT_PERMISSION)
        self.level = PERMISSION_LEVELS[self.permission]
        self.deny_git_admin = bool(deny_git_admin)
        # Writable workers may inspect the detached repository, but their writes
        # must remain inside the assignment selected by the parent.  Keep this
        # check in Workspace.resolve(for_write=True), below every file-writing
        # handler, instead of relying on the advertised tool schema.
        #
        # Existing directories and values ending in "/" are directory prefixes;
        # every other value is an exact path.  This lets a parent distinguish a
        # new file ("pkg/new.py") from a new directory scope ("pkg/generated/").
        self.write_scopes: tuple[tuple[Path, bool], ...] | None = None
        if write_scopes is not None:
            parsed_scopes: list[tuple[Path, bool]] = []
            for item in write_scopes:
                raw = str(item or "").strip()
                if not raw or "\x00" in raw:
                    raise ValueError("worker write scope 不可為空或含有非法字元")
                candidate = Path(raw).expanduser()
                if not candidate.is_absolute():
                    candidate = self.root / candidate
                if self.deny_git_admin and self._is_git_control_path(candidate):
                    raise ValueError("worker write scope 不可指向 Git control paths")
                try:
                    resolved = candidate.resolve()
                except (OSError, RuntimeError) as exc:
                    raise ValueError(f"無法解析 worker write scope {raw}：{exc}") from exc
                if self.deny_git_admin:
                    try:
                        canonical = resolved.relative_to(self.root)
                    except ValueError:
                        canonical = resolved
                    if self._is_git_control_path(canonical):
                        raise ValueError(
                            "worker write scope 不可透過別名指向 Git control paths")
                if not self._within(resolved, self.root):
                    raise ValueError(f"worker write scope {raw} 不在工作區內")
                is_prefix = raw.endswith(("/", "\\")) or resolved.is_dir()
                entry = (resolved, is_prefix)
                if entry not in parsed_scopes:
                    parsed_scopes.append(entry)
            if not parsed_scopes:
                raise ValueError("worker write scopes 不可為空")
            self.write_scopes = tuple(parsed_scopes)
        self.allow_network = bool(allow_network)
        # 原生、受控 HTTPS GET 的獨立 capability。不能用 allow_network 代替：
        # 後者會同時放行 curl / remote Git / package install，權力大得多。
        self.allow_web = bool(allow_web)
        self.extra_denylist = []
        for pattern in (extra_denylist or []):
            try:
                self.extra_denylist.append(
                    (re.compile(pattern, re.IGNORECASE), "專案自訂黑名單"))
            except re.error:
                continue   # 設定檔寫壞不該讓整個工具層起不來

    # -------------------------------------------------------- 權限

    def allows(self, need: int) -> bool:
        return self.level >= need

    def require(self, need: int, what: str) -> None:
        if not self.allows(need):
            raise ToolError(
                f"權限不足：目前是 {self.permission} 模式，無法{what}。"
                f"要放寬請在 .ai-shared/config.json 把 qwen_permission 改成 "
                f"workspace-write（或 full-access）。")

    # -------------------------------------------------------- 路徑

    def _within(self, path: Path, base: Path) -> bool:
        return path == base or base in path.parents

    @staticmethod
    def _is_git_control_path(path: Path) -> bool:
        return any(part.casefold() in {".git", ".gitattributes", ".gitignore"}
                   for part in path.parts)

    def resolve(self, raw: str, *, must_exist: bool = False,
                must_be_file: bool = False, for_write: bool = False) -> Path:
        """把工具參數裡的路徑轉成安全的絕對路徑。

        相對路徑一律相對於專案根目錄（不是 process cwd——模型的心智模型是
        「這個專案」，process cwd 可能被別的程式改掉）。
        """
        text = (raw or "").strip()
        if not text:
            raise ToolError("路徑不可為空。")
        if "\x00" in text:
            raise ToolError("路徑含有非法字元。")

        candidate = Path(text).expanduser()
        if not candidate.is_absolute():
            candidate = self.root / candidate
        if self.deny_git_admin:
            try:
                lexical = candidate.relative_to(self.root)
            except ValueError:
                lexical = candidate
            if self._is_git_control_path(lexical):
                raise ToolError(
                    "隔離 worker 不可讀寫 Git control paths；"
                    "請使用 git_status / git_diff 的受控檢視。")
        try:
            resolved = candidate.resolve()
        except (OSError, RuntimeError) as exc:   # RuntimeError：symlink 迴圈
            raise ToolError(f"無法解析路徑 {text}：{exc}") from exc
        if self.deny_git_admin:
            try:
                canonical = resolved.relative_to(self.root)
            except ValueError:
                canonical = resolved
            if self._is_git_control_path(canonical):
                raise ToolError(
                    "隔離 worker 不可透過別名讀寫 Git control paths；"
                    "請使用 git_status / git_diff 的受控檢視。")

        if self.level < PERMISSION_LEVELS["full-access"]:
            allowed = self._within(resolved, self.root)
            if not allowed and not for_write:
                allowed = any(self._within(resolved, extra)
                              for extra in self.extra_roots)
            if not allowed:
                detail = (f"（專案根：{self.root}"
                          + (f"；額外唯讀範圍：{'、'.join(str(e) for e in self.extra_roots)}"
                             if self.extra_roots else "")
                          + "）")
                if for_write:
                    how = (
                        "workspace-write 只能寫入專案根目錄內；"
                        "`/scope` 永遠只增加唯讀範圍，不能讓這個路徑可寫。"
                        f"請改存到 {self.root} 內，或請使用者明確切換 "
                        "`/qperm full-access`（會解除專案路徑邊界）。")
                else:
                    how = (f"請告訴使用者可以用 `/scope {resolved.parent}` "
                           f"把它加進唯讀範圍，或用 `/qperm full-access` 解除限制。")
                raise ToolError(f"路徑 {text} 不在允許的範圍內{detail}。{how}")

        if for_write and self.write_scopes is not None:
            allowed = any(
                resolved == scope or (is_prefix and self._within(resolved, scope))
                for scope, is_prefix in self.write_scopes
            )
            if not allowed:
                shown = "、".join(
                    self.display(scope) + ("/" if is_prefix else "")
                    for scope, is_prefix in self.write_scopes
                )
                raise ToolError(
                    f"worker 寫入路徑 {self.display(resolved)} 超出指派範圍"
                    f"（允許：{shown}）。請由 parent 串行處理跨範圍變更。")

        if must_exist and not resolved.exists():
            raise ToolError(f"找不到 {self.display(resolved)}。")
        if must_be_file and resolved.exists() and not resolved.is_file():
            raise ToolError(f"{self.display(resolved)} 不是一般檔案。")
        return resolved

    def display(self, path: Path) -> str:
        """回給模型看的路徑：專案內走相對路徑，比較省 token 也比較好讀。"""
        try:
            return str(path.relative_to(self.root))
        except ValueError:
            return str(path)

    # -------------------------------------------------------- 指令

    def check_command(self, command: str) -> None:
        """危險/網路指令攔截。放行時什麼都不做，攔截時丟 ToolError。"""
        text = _normalise(command)
        if not text:
            raise ToolError("指令不可為空。")

        for pattern, why in self.extra_denylist:
            if pattern.search(text):
                raise ToolError(f"指令被專案黑名單擋下（{why}）：{command.strip()[:120]}")

        if self.level < PERMISSION_LEVELS["full-access"]:
            for pattern, why in _DANGEROUS_RE:
                if pattern.search(text):
                    raise ToolError(
                        f"這個指令被安全規則擋下（{why}）。如果真的需要，"
                        f"請告訴使用者自己在終端機執行，不要繞過。")

        if not self.allow_network:
            for pattern, why in _NETWORK_RE:
                if pattern.search(text):
                    raise ToolError(
                        f"本機 Qwen 模式預設離線，網路指令被擋下（{why}）。"
                        f"若確實需要連網，請使用者在 .ai-shared/config.json 開啟 "
                        f"qwen_allow_network。")
