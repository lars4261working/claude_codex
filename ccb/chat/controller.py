"""TUI 的無介面核心（可獨立測試，不含任何 curses 程式碼）。

把「終端聊天」的狀態與行為集中在這裡：目前對話、模式（auto/claude/codex/qwen）、
模型、忙碌旗標、進行中回覆的串流緩衝、指令解析。curses 檢視層（tui.py）只負責
把 snapshot() 畫出來、把鍵盤輸入丟進 handle_input()。

與 ccb chat 共用 engine.run_turn，所以路由/交接/生圖行為完全一致。
"""

from __future__ import annotations

import re
import threading
import time
import uuid
from pathlib import Path

from .. import imagegen, imagejobs
from ..config import (
    CLAUDE_EFFORTS,
    CODEX_EFFORTS,
    EFFORT_SETTINGS,
    NATIVE_MODEL_CHOICES,
    QWEN_EFFORTS,
    Project,
    effort_dispatch,
    effort_options,
    effort_value,
    variant_change_notes,
    variant_settings,
)
from . import backends
from . import commands as commands_mod
from . import compact as compact_mod
from . import skills as skills_mod
from .conversation import BACKENDS, Conversation
from .engine import TurnControl, run_turn, store_image, store_preview_image
from ..jobs.runtime import runtime_for
from ..model_profiles import capability_catalog, project_config

_MODES = ("auto", *BACKENDS)   # auto / claude / codex / qwen

# 各後端的常用模型（給彈出選單；也可在對話中用 /model 打任意名稱）
# 只有雲端後端在這裡列模型。Qwen 刻意不列：本機載入哪顆完全由
# qwen_model_variant 決定，寫死一個名字只會讓切了版本的人以為沒生效。
# 選單那一項改由 backends.variant_display() 動態產生，見 model_choices()。
_MODELS = NATIVE_MODEL_CHOICES

_PERMISSIONS = ["default", "acceptEdits", "bypassPermissions"]   # Claude
_SANDBOXES = ["read-only", "workspace-write", "danger-full-access"]  # Codex

# 循環順序刻意讓第一下往「更安全」走，不要一按就跳到 full-access
def _clip_w(text: str, columns: int) -> str:
    """依**顯示寬度**截字串（中日韓字元佔 2 欄）。

    用 len() 截會出事：30 個中文字是 60 欄，浮層只有 76 欄寬，
    後面的「（4 則 · 5 分鐘前）」就會被吃掉——而那正是最該看到的資訊。
    """
    from .tuiview import display_width
    if display_width(text) <= columns:
        return text
    out, width = "", 0
    for ch in text:
        cw = display_width(ch)
        if width + cw > columns - 1:
            break
        out += ch
        width += cw
    return out + "…"


def _shorten_path(path, limit: int = 58) -> str:
    """路徑太長時保留**尾端**。

    浮層寬度有限，直接截尾會把最重要的專案名切掉
    （`/private/var/folders/kg/rwln.../T/ccb-tui-` ← 看不出是哪個專案）。
    """
    text = str(path)
    if len(text) <= limit:
        return text
    parts = text.split("/")
    out = parts[-1]
    for part in reversed(parts[:-1]):
        candidate = f"{part}/{out}"
        if len(candidate) + 2 > limit:
            break
        out = candidate
    return "…/" + out


def _fmt_ago(ts: float) -> str:
    """把時間戳寫成「3 分鐘前」這種人話。啟動畫面要一眼看出多久沒碰了。"""
    if not ts:
        return "時間不明"
    delta = max(0, int(time.time() - ts))
    if delta < 60:
        return "剛剛"
    if delta < 3600:
        return f"{delta // 60} 分鐘前"
    if delta < 86400:
        return f"{delta // 3600} 小時前"
    if delta < 86400 * 30:
        return f"{delta // 86400} 天前"
    return time.strftime("%Y-%m-%d", time.localtime(ts))


_QWEN_PERMISSIONS = ["workspace-write", "read-only", "full-access"]


ARTIFACT_HOWTO = (
    "ccb 讀不到線上的 artifact：`claude -p` 裡沒有 Artifact 工具，Codex 與本機 Qwen "
    "也沒有 claude.ai 的帳號通道。請在互動式 Claude Code 裡把它讀過一次"
    "（完整 HTML 會落在本機），再回來執行同一個指令。")


class TuiController:
    """終端聊天狀態機。所有變更後呼叫 self._touch() 通知檢視層重繪。"""

    def __init__(self, project: Project, on_update=None):
        self.project = project
        self.jobs = runtime_for(project)
        self.closing = False
        self.chat_dir = project.shared_dir / "chat"
        self.images_dir = self.chat_dir / "images"
        self.on_update = on_update or (lambda: None)

        cfg = project.config
        self.mode = "auto"          # auto / claude / codex / qwen
        self.model = ""             # 手動模型覆寫（auto 模式忽略）
        self.permission = cfg.get("claude_permission", "acceptEdits")  # Claude 權限
        self.sandbox = cfg.get("codex_sandbox", "workspace-write")     # Codex 沙箱
        self.qwen_permission = cfg.get("qwen_permission", "workspace-write")
        # 滑鼠滾輪捕捉。預設關閉——開著的話終端機的左鍵被程式吃掉，
        # 使用者就無法框選複製，而「複製 AI 的回覆」是聊天工具的核心需求。
        self.mouse_enabled = bool(cfg.get("tui_mouse", False))
        self.show_startup = bool(cfg.get("tui_startup", True))
        # /scope 加的臨時唯讀範圍（只影響本次工作階段，不寫回 config.json）
        self.extra_roots: list[str] = []
        self.view_requests: list[tuple[str, object]] = []
        # 思考預設收合：開了思考模式的話 Qwen 會吐幾十上百行，
        # 全部展開會把前面的對話整個推出畫面。
        self.expand_thinking = False
        # 被個別點開的思考區塊（鍵見 tuiview.thinking_key）。/think 是整場對話的
        # 總開關，這個是「只想看眼前這一段」用的。
        self.expanded_thinking: set[str] = set()
        self.activity_windows: dict[str, int] = {}
        self.live_agent_status: dict = {}
        self.busy = False
        self.busy_lock = threading.Lock()
        self.control = TurnControl(self.jobs)
        self.control.ask = self.ask_user
        # 進行中的提問（R-H25）：{question, options, event, answer}
        self._ask = None
        self._ask_lock = threading.Lock()
        # `/image` 不再佔住一條無名背景執行緒：工作交給 process-local FIFO，
        # 這兩份集合只記錄「這個 TUI 提交的」job，避免取消到 Web/Qwen 的工作。
        self._image_job_ids: set[str] = set()
        self._image_job_owned: list[str] = []
        self._image_previews: dict[str, dict] = {}
        # queued cancel callback 可在呼叫者執行緒觸發，同時 running job 也可能在
        # worker 結束；terminal pair 的 snapshot/add/save/rollback 必須序列化。
        self._image_finalize_lock = threading.Lock()

        self.conv = self._load_latest_or_new()
        self.mode, self.model = self.conv.recall_ui(default_mode=self.mode)
        self.pending = None         # 進行中回覆：{backend,model,text,activities,images,route}
        self.pending_user = None    # 送出後、conv 尚未寫入前的即時回聲
        self.status = ""            # 暫時狀態列（分類中/回覆中/錯誤）
        self.progress_updated_at = 0.0  # 最後一個真實後端／工具事件
        self.notices: list[str] = []  # 給使用者的一次性提示（/help 等）
        # 上一次 /artifact 列出的清單——序號要指向使用者剛看到的那張表
        self.last_artifacts: list = []
        self.should_quit = False
        # 本次工作階段統計（底部狀態列用）
        self.started_at = time.time()
        self.turn_started = 0.0
        self.session = {"turns": 0, "input": 0, "output": 0,
                        "cost": 0.0, "last_input": 0}
        self.rate_limit = {}        # claude 回報的 5h 窗（type/status/resetsAt）

    # ------------------------------------------------------------ 對話

    def _load_latest_or_new(self) -> Conversation:
        items = Conversation.list_all(self.chat_dir)
        if items:
            conv = Conversation.load(self.chat_dir, items[0]["id"])
            if conv:
                return conv
        return Conversation.new(self.chat_dir)

    def _touch(self) -> None:
        try:
            self.on_update()
        except Exception:
            pass

    def _set_live_status(self, text: str) -> None:
        """更新單行進度與 liveness 時間；呼叫者決定何時重繪。"""
        self.status = str(text or "")
        self.progress_updated_at = time.time()

    # ------------------------------------------------------------ 輸入處理

    # 指令名裡不會有第二個斜線，也不會有點；路徑兩者都有。
    _PATHISH = re.compile(r"[/.]")

    def handle_input(self, line: str) -> None:
        """一行輸入：斜線指令或送出訊息。"""
        line = line.strip()
        if not line:
            return
        # 模型正在等答案時，**你打的任何一行就是答案**（R-H25）。浮層只是選項的
        # 快捷方式；不想選就直接打字，不必先關掉它。
        if self.answer_question(line):
            return
        if self._looks_like_command(line):
            self._handle_command(line)
        else:
            self.submit(line)

    def _looks_like_command(self, line: str) -> bool:
        """開頭是 / 不代表是指令——macOS 的絕對路徑也是。

        把圖片拖進終端機貼進來的是 `/Users/lars/…/圖.png`，舊版直接當指令送去
        dispatch，回一句「未知指令」就沒了：訊息根本沒送到任何後端，三個 AI
        看起來都「不理人」（實際回報：「我不能丟圖片上去給他分析了」）。

        所以兩道關卡：名字不像指令就是訊息；像指令但不認得、而且那個路徑真的
        存在（例如根目錄下的 `/tmp`），也當訊息送出去。
        """
        if not line.startswith("/"):
            return False
        name = line.split(maxsplit=1)[0]
        if self._PATHISH.search(name[1:]):
            return False
        # 沒有斜線也沒有點、但真的是一個存在的路徑（例如 /tmp）：也當訊息。
        # 反過來，`/沒有這個指令` 兩關都不中，仍然走 dispatch 去給錯字建議——
        # 修正不可以把「打錯指令」一起吞掉，那會變成默默把指令送給 AI。
        if commands_mod.find(name) is None:
            try:
                if Path(line).expanduser().exists():
                    return False
            except (OSError, ValueError):
                pass
        return True

    def _handle_command(self, line: str) -> None:
        commands_mod.dispatch(self, line)
        self._touch()

    # ------------------------------------------------------ 給 commands.py 用

    def notify(self, text: str) -> None:
        self.notices.append(text)

    def notify_many(self, lines) -> None:
        self.notices.extend(lines)

    def show_info(self, lines) -> None:
        """把多行說明放進 info 浮層（任意鍵關閉）。

        提示列（notify）一次只看得到最後一行，十幾行的清單放在那裡等於沒寫。
        """
        self.request_view("info", list(lines))

    def request_view(self, kind: str, payload=None) -> None:
        """請檢視層做一件它才做得到的事（開浮層、填輸入框、切換滑鼠回報）。"""
        self.view_requests.append((kind, payload))

    def take_view_requests(self) -> list[tuple[str, object]]:
        out = list(self.view_requests)
        self.view_requests.clear()
        return out

    def set_mode(self, mode: str, quiet: bool = False) -> None:
        if mode not in _MODES:
            self.notify(f"未知後端：{mode}")
            return
        self.mode = mode
        self._remember_ui()
        if quiet:
            return
        note = f"已切換到「{self.mode_label()}」模式"
        if mode == "qwen":
            # 本機有四個權重版本，差到 52 GB vs 98 GB，不講是哪一個等於沒講
            name, size = backends.variant_display(self.project.config)
            note += f"：{name}（{size}）"
        if mode == "auto" and not self._auto_can_reach_qwen():
            note += "（提醒：目前路由表不會選到 Qwen，用 /route 看）"
        self.notify(note)

    def set_model(self, model: str) -> None:
        if self.mode == "qwen":
            # Qwen 載入哪顆由權重版本決定，隨便設一個模型名稱只會讓狀態列說謊
            name, _size = backends.variant_display(self.project.config)
            self.notify(f"Qwen 的模型由權重版本決定，目前是 {name}；"
                        "要換請用 Ctrl+P 或 /settings")
            return
        self.model = model.strip()
        self._remember_ui()
        self.notify(f"模型設為「{self.model or '預設'}」"
                    + ("（auto 模式由路由決定，此設定僅在手動模式生效）"
                       if self.mode == "auto" else ""))

    def continue_qwen_task(self) -> None:
        from ..agent.checkpoint import public_summary
        summary = public_summary(self.conv.qwen_checkpoint)
        if not summary:
            self.notify("目前沒有可續跑的未完成 Qwen 任務")
            return
        self.set_mode("qwen", quiet=True)
        self.notify(summary)
        self.submit("繼續上次未完成的任務")

    def mode_label(self) -> str:
        return self._mode_label()

    def backend_label(self, backend: str) -> str:
        return self._backend_label(backend)

    def message_text(self, index=None) -> str | None:
        """取某一則訊息的文字；index 為 None 時取最後一則 AI 回覆。"""
        messages = self.conv.messages
        if index is None:
            for msg in reversed(messages):
                if msg["role"] != "user" and (msg.get("text") or "").strip():
                    return msg["text"]
            return None
        if not -len(messages) <= index < len(messages):
            self.notify(f"沒有第 {index} 則訊息（共 {len(messages)} 則，從 0 起算）")
            return None
        return messages[index].get("text") or ""

    def pop_last_exchange(self) -> str | None:
        """撤掉最後一輪（AI 回覆 + 使用者提問），回傳那則提問的原文。"""
        if self.busy:
            self.notify("回覆進行中，請先 /stop")
            return None
        messages = self.conv.messages
        while messages and messages[-1]["role"] != "user":
            messages.pop()
        if not messages:
            self.notify("沒有可撤回的訊息")
            return None
        text = messages.pop().get("text") or ""
        # 水位線不能超過現有訊息數，否則下次交接會算出負的缺口
        for state in self.conv.backends.values():
            state["seen"] = min(state.get("seen", 0) or 0, len(messages))
        self.conv.save()
        self.pending = None
        return text

    # ------------------------------------------------------ 設定（可就地調整）

    # (設定 key, 顯示名稱, 可選值)。值為 None 代表動態產生（取向清單）。
    # 順序就是使用者最常調的順序。
    _SETTINGS = (
        ("prompt_profile", "AI 取向", None),
        ("route_bias", "自動路由取向", ("balanced", "local", "quality", "fast")),
        ("router_backend", "意圖分類器", ("claude", "qwen", "keyword")),
        ("qwen_model_variant", "Qwen 權重版本",
         ("original", "mlx_8bit", "mlx_6bit", "flash_next",
          "flash_next_reap")),
        ("qwen_tools", "Qwen 工具", (True, False)),
        ("qwen_dynamic_tools", "Qwen 動態工具包", (True, False)),
        ("qwen_mcp_enabled", "Qwen MCP connectors", (False, True)),
        ("qwen_writable_workers", "Qwen 可寫 worker", (True, False)),
        ("qwen_permission", "Qwen 權限",
         ("workspace-write", "read-only", "full-access")),
        ("qwen_web_access", "Qwen 受控網頁", (False, True)),
        ("qwen_allow_network", "Qwen shell 網路", (False, True)),
        ("qwen_project_memory", "Qwen 專案記憶", (True, False)),
        ("qwen_enable_thinking", "Qwen 思考模式", (False, True)),
        ("qwen_reasoning_effort", "Qwen 思考強度", QWEN_EFFORTS),
        ("qwen_show_thinking", "顯示思考過程", (True, False)),
        # 「它能做多久」是這三個一起決定的，所以擺在一起：任何一個先用完，
        # 回合就會被強制收尾。只調輪數不調另外兩個，多半是工具額度先見底。
        ("qwen_max_iterations", "Qwen 輪數上限", (20, 36, 0)),
        ("qwen_tool_budget_chars", "Qwen 工具額度", (120000, 240000, 400000)),
        ("qwen_turn_timeout", "Qwen 回合時限", (900, 1800, 3600)),
        ("claude_permission", "Claude 權限", tuple(_PERMISSIONS)),
        ("claude_effort", "Claude 思考強度", CLAUDE_EFFORTS),
        ("codex_sandbox", "Codex 沙箱", tuple(_SANDBOXES)),
        ("codex_effort", "Codex 思考強度", CODEX_EFFORTS),
        ("auto_compact", "自動壓縮對話", (True, False)),
        ("tui_mouse", "滑鼠", (False, True)),
    )

    _VALUE_LABEL = {
        ("qwen_model_variant", "original"): "原始 BF16（MLX-VLM）",
        ("qwen_model_variant", "mlx_8bit"): "MLX 8-bit",
        ("qwen_model_variant", "mlx_6bit"): "MLX 6-bit（建議）",
        ("qwen_model_variant", "flash_next"): "Flash-Next MoE 4-bit（96 GiB）",
        ("qwen_model_variant", "flash_next_reap"):
            "Flash-Next REAP-288（68 GiB）",
        ("qwen_tools", True): "啟用（可讀檔改檔跑指令）",
        ("qwen_tools", False): "關閉（純聊天）",
        ("qwen_allow_network", True): "允許（離線保證失效）",
        ("qwen_allow_network", False): "禁止（對話不出本機）",
        ("qwen_web_access", True): "允許（只限受控公開 HTTPS）",
        ("qwen_web_access", False): "禁止（預設）",
        ("qwen_dynamic_tools", True): "開（依任務只給必要工具）",
        ("qwen_dynamic_tools", False): "關（每回合給全部允許工具）",
        ("qwen_mcp_enabled", True): "開（執行設定檔中的本機 server）",
        ("qwen_mcp_enabled", False): "關（預設）",
        ("qwen_writable_workers", True): "開（乾淨 Git、最多 2 個）",
        ("qwen_writable_workers", False): "關（由 parent 串行）",
        ("qwen_max_iterations", 20): "20 輪（預設）",
        ("qwen_max_iterations", 36): "36 輪",
        ("qwen_max_iterations", 0): "不限（由回合時限與工具額度收尾）",
        ("qwen_tool_budget_chars", 120000): "120K 字元（預設）",
        ("qwen_tool_budget_chars", 240000): "240K 字元",
        ("qwen_tool_budget_chars", 400000): "400K 字元（讀很多檔時）",
        ("qwen_turn_timeout", 900): "15 分鐘（預設）",
        ("qwen_turn_timeout", 1800): "30 分鐘",
        ("qwen_turn_timeout", 3600): "60 分鐘",
        ("tui_mouse", True): "開：滾輪＋點開思考（無法框選）",
        ("tui_mouse", False): "關（可框選複製）",
        ("route_bias", "balanced"): "balanced（照路由表）",
        ("route_bias", "local"): "local（盡量用本機 Qwen）",
        ("route_bias", "quality"): "quality（用最強模型）",
        ("route_bias", "fast"): "fast（用最省模型）",
        ("router_backend", "claude"): "claude（準，每則打雲端）",
        ("router_backend", "qwen"): "qwen（離線）",
        ("router_backend", "keyword"): "keyword（不呼叫模型）",
        ("qwen_permission", "full-access"): "full-access（⚠ 解除所有邊界）",
        ("qwen_project_memory", True): "載入（讀 CLAUDE.md / AGENTS.md）",
        ("qwen_project_memory", False): "不載入",
        ("qwen_enable_thinking", True): "開（看得到推導，但本機 27B 會慢很多）",
        ("qwen_enable_thinking", False): "關（快，但看不到推導）",
        ("qwen_show_thinking", True): "顯示（💭 出現在活動列）",
        ("qwen_show_thinking", False): "不顯示",
        ("auto_compact", True): "開（達門檻自動摘要舊訊息）",
        ("auto_compact", False): "關（要自己 /compact）",
        ("qwen_reasoning_effort", "low"):
            "low → reasoning_effort=low（簡短，本機建議）",
        ("qwen_reasoning_effort", "medium"):
            "medium → reasoning_effort=medium",
        ("qwen_reasoning_effort", "xhigh"):
            "xhigh → reasoning_effort=xhigh（很慢，本機不建議）",
        ("claude_effort", ""): "預設 → 不帶 --effort（用 claude 自己的）",
        ("claude_effort", "low"): "low → --effort low（最快、最省額度）",
        ("claude_effort", "medium"): "medium → --effort medium",
        ("claude_effort", "high"): "high → --effort high（難題建議）",
        ("claude_effort", "xhigh"): "xhigh → --effort xhigh",
        ("claude_effort", "max"): "max → --effort max（最慢、最耗額度）",
        ("codex_effort", ""): "預設 → 不帶 -c（用 ~/.codex/config.toml）",
        ("codex_effort", "minimal"):
            "minimal → -c model_reasoning_effort=minimal",
        ("codex_effort", "low"): "low → -c model_reasoning_effort=low",
        ("codex_effort", "medium"): "medium → -c model_reasoning_effort=medium",
        ("codex_effort", "high"):
            "high → -c model_reasoning_effort=high（難題建議）",
        ("codex_effort", "xhigh"):
            "xhigh → -c model_reasoning_effort=xhigh（不支援會 400）",
    }

    def _profile_choices(self) -> list[str]:
        from .. import prompts
        names = [""] + [p["name"] for p in prompts.list_profiles(self.project)]
        for builtin in prompts.list_builtins():
            if builtin["name"] not in names:
                names.append(builtin["name"])
        return names

    def _setting_value(self, key: str):
        """目前值。介面狀態（權限/沙箱/滑鼠）以 controller 為準，其餘讀設定。"""
        if key == "claude_permission":
            return self.permission
        if key == "codex_sandbox":
            return self.sandbox
        if key == "qwen_permission":
            return self.qwen_permission
        if key == "tui_mouse":
            return self.mouse_enabled
        if key == "prompt_profile":
            from .. import prompts
            return prompts.active_name(self.project)
        return self.project.config.get(key)

    def capabilities(self) -> dict:
        cfg = project_config(self.project)
        selections = {self.mode:self.model or None} if self.mode in EFFORT_SETTINGS else {}
        key = (repr(cfg), repr(selections))
        cached = getattr(self, "_capabilities_cached", None)
        now = time.monotonic()
        if cached is None or cached[0] != key or now - cached[1] > 1:
            cached = (key, now, capability_catalog(cfg, selections))
            self._capabilities_cached = cached
        return cached[2]

    def _effort_entry(self, backend):
        return self.capabilities()["backends"][backend]

    def _setting_options(self, key, values):
        backend = next((b for b, spec in EFFORT_SETTINGS.items() if spec[0] == key), None)
        if backend:
            return [item["value"] for item in self._effort_entry(backend)["effort"]["options"]]
        return list(values) if values else self._profile_choices()

    def settings_items(self) -> list[dict]:
        """設定浮層的每一列：名稱、目前值、以及可切換的值。"""
        items = []
        for key, label, values in self._SETTINGS:
            options = self._setting_options(key, values)
            current = self._setting_value(key)
            shown = self._VALUE_LABEL.get((key, current))
            if shown is None:
                shown = "（無）" if current in ("", None) else str(current)
            effort_backend = next((name for name,spec in EFFORT_SETTINGS.items() if spec[0] == key), None)
            if effort_backend and self.capabilities()["mode"] == "enforce":
                entry = self._effort_entry(effort_backend)
                selected = entry["effort"]["selected"]
                if selected != current:
                    shown += f" → 實際 {selected or '不指定'}（已存偏好不相容）"
                elif entry["effort"].get("status") == "unverified-passthrough":
                    shown += "（此模型支援未驗證）"
            if key == "qwen_model_variant" and current != "original":
                path_key = backends.MODEL_VARIANTS.get(str(current), "")
                path = Path(str(self.project.config.get(path_key) or "")).expanduser()
                if not path.is_dir():
                    shown += "（尚未找到模型目錄）"
            items.append({"key": key, "label": label, "value": current,
                          "options": options, "shown": shown})
        return items

    def cycle_setting(self, key: str) -> None:
        """把某個設定切到下一個值並立刻套用。"""
        spec = next((s for s in self._SETTINGS if s[0] == key), None)
        if spec is None:
            return
        options = self._setting_options(key, spec[2])
        if not options:
            return
        current = self._setting_value(key)
        try:
            nxt = options[(options.index(current) + 1) % len(options)]
        except ValueError:
            nxt = options[0]

        if key == "prompt_profile":
            self.set_prompt_profile(nxt or "off")
            return
        if key == "claude_permission":
            self.permission = nxt
        elif key == "codex_sandbox":
            self.sandbox = nxt
        elif key == "qwen_permission":
            self.qwen_permission = nxt
        elif key == "tui_mouse":
            self.mouse_enabled = nxt
            self.request_view("mouse", nxt)
        self._write_setting(key, nxt)

    def _write_setting(self, key: str, value) -> bool:
        """寫入一個設定並通知使用者。設定浮層與 Ctrl+P 選單共用這條路。

        切換權重版本時一併寫入**整組**受版本管轄的預算，不是只寫新版本宣告的
        那幾個（理由見 config.variant_settings）。措辭也由那邊產生，這裡不再
        自己組字串——同一段話以前在 TUI 與網頁各寫死一份，而且寫的是完整版
        Flash-Next 的數字。
        """
        is_variant = key == "qwen_model_variant"
        budgets = variant_settings(value) if is_variant else {}
        try:
            self.project.update_config({key: value, **budgets})
        except OSError as exc:
            self.notify(f"寫入設定失敗：{exc}")
            return False
        label = self._VALUE_LABEL.get((key, value), str(value))
        name = next((s[1] for s in self._SETTINGS if s[0] == key), key)
        self.notify(f"{name}：{label}")
        if is_variant:
            for note in variant_change_notes(value):
                self.notify(note)
        return True

    def prompt_lines(self) -> list[str]:
        """/prompt 不帶參數時的清單。"""
        from .. import prompts
        active = prompts.active_name(self.project)
        lines = [f"目前取向：{active or '（無，使用各後端預設）'}",
                 f"存放位置：{prompts.prompts_dir(self.project)}"]
        mine = prompts.list_profiles(self.project)
        if mine:
            lines.append("專案內：")
            lines += [f"  {'●' if m['name'] == active else ' '} {m['name']}"
                      f"（{m['chars']} 字元）{m['title']}" for m in mine]
        builtins = prompts.list_builtins()
        if builtins:
            lines.append("內建範例（終端機執行 ccb prompt import --builtin 名稱）：")
            lines += [f"    {b['name']}　{b['title']}" for b in builtins]
        lines.append("用 /prompt <名稱> 切換、/prompt off 停用")
        return lines

    def set_prompt_profile(self, name: str) -> None:
        """切換取向。Qwen 立刻生效；Claude/Codex 要等它們下一個新 session。"""
        from .. import prompts
        from ..initproj import apply_prompt_profile
        wanted = "" if name.strip().lower() in ("off", "none", "無", "停用") else name.strip()
        try:
            applied = prompts.set_active(self.project, wanted or None)
        except prompts.PromptError as exc:
            self.notify(str(exc))
            return
        try:
            apply_prompt_profile(self.project, quiet=True)
        except OSError as exc:
            self.notify(f"記憶檔更新失敗：{exc}")
        if applied:
            self.notify(f"取向已切到「{applied}」——Qwen 下一則就生效；"
                        f"Claude／Codex 要等它們開新 session 才讀得到")
        else:
            self.notify("已停用取向設定，回到各後端的預設行為")

    def set_route_bias(self, value: str) -> None:
        from ..cli import _BIAS_HELP
        value = value.strip().lower()
        if value not in _BIAS_HELP:
            self.notify(f"取向只能是：{'、'.join(_BIAS_HELP)}")
            return
        try:
            self.project.update_config({"route_bias": value})
        except OSError as exc:
            self.notify(f"寫入設定失敗：{exc}")
            return
        self.notify(f"自動路由取向：{value}（{_BIAS_HELP[value]}）"
                    + ("" if self.mode == "auto" else "；目前不是自動模式，先 /auto 才會用到"))

    def scope_list(self) -> list[str]:
        """目前生效的額外唯讀範圍（config 設定的 ＋ /scope 臨時加的）。"""
        configured = [str(x) for x in (self.project.config.get("qwen_extra_roots") or [])
                      if isinstance(x, str)]
        return configured + [r for r in self.extra_roots if r not in configured]

    def add_scope(self, raw: str) -> None:
        """把一個目錄加進 Qwen 的唯讀範圍。檔案路徑會自動取它的所在目錄。"""
        try:
            path = Path(raw).expanduser().resolve()
        except (OSError, RuntimeError, ValueError) as exc:
            self.notify(f"路徑無法解析：{exc}")
            return
        if path.is_file():
            path = path.parent
        if not path.is_dir():
            self.notify(f"找不到目錄：{path}")
            return
        target = str(path)
        if target in self.scope_list():
            self.notify(f"已經在唯讀範圍內：{target}")
            return
        self.extra_roots.append(target)
        note = f"已加入唯讀範圍：{target}（本次工作階段有效，可讀不可寫）"
        # 範圍開太大等於整台機器都可讀。寫入仍然受限，但還是該講一聲——
        # 使用者多半只是想讓它看某一份文件，不是想開放整個家目錄。
        if path == Path("/") or path == Path.home():
            note += "\n⚠ 這個範圍非常大（整台機器／整個家目錄都可讀）。" \
                    "建議改成指定更小的目錄，用 /scope clear 可以清掉。"
        self.notify(note)

    def clear_scope(self) -> None:
        if not self.extra_roots:
            self.notify("沒有臨時加入的唯讀範圍可清除")
            return
        count = len(self.extra_roots)
        self.extra_roots.clear()
        self.notify(f"已清除 {count} 個臨時唯讀範圍")

    def set_qwen_permission(self, value: str) -> None:
        value = value.strip().lower()
        if value not in _QWEN_PERMISSIONS:
            self.notify(f"權限只能是：{'、'.join(_QWEN_PERMISSIONS)}")
            return
        self.qwen_permission = value
        note = f"Qwen 工具權限：{value}"
        if value == "full-access":
            note += "（⚠ 路徑邊界與危險指令攔截全部解除）"
        self.notify(note)

    def cycle_qwen_permission(self) -> None:
        try:
            i = (_QWEN_PERMISSIONS.index(self.qwen_permission) + 1) % len(_QWEN_PERMISSIONS)
        except ValueError:
            i = 0
        self.qwen_permission = _QWEN_PERMISSIONS[i]
        note = f"Qwen 工具權限：{self.qwen_permission}"
        if self.qwen_permission == "full-access":
            note += "（⚠ 路徑邊界與危險指令攔截全部解除）"
        self.notify(note)

    # ------------------------------------------------------------ 思考強度

    def status_effort(self) -> str:
        """狀態列要顯示的強度。永遠寫得出來——「現在是多少」跟「有沒有設」
        一樣重要，空著會讓人以為這個旋鈕不存在。

        沒設定就寫「預設」（代表不帶參數）；Qwen 沒開思考模式時標「未開思考」，
        因為那個值根本不會送出去，只寫 low 會讓人以為調了有生效。
        auto 模式還不知道會走哪個後端，三個一起寫。
        """
        cfg = self.project.config
        if self.mode == "auto":
            return "／".join(f"{name} {effort_value(cfg, name) or '預設'}"
                             for name in EFFORT_SETTINGS)
        if self.mode not in EFFORT_SETTINGS:
            return ""
        active = getattr(self.control, "model_profile", None) if self.busy else None
        entry = self._effort_entry(self.mode)["effort"]
        value = (active.effective_effort if active is not None else entry["selected"]) or "預設"
        thinking = active.thinking if active is not None else cfg.get("qwen_enable_thinking")
        if self.mode == "qwen" and not thinking:
            return f"{value}·未開思考"
        return value

    def effort_label(self, backend: str) -> str:
        """啟動畫面用：值 ＋ 它實際會變成什麼參數。"""
        entry = self._effort_entry(backend)["effort"]
        return f"{entry['selected'] or '預設'}（{entry.get('dispatch', '能力設定無效')}）"

    def effort_lines(self) -> list[str]:
        """`/effort` 的完整說明（走 info 浮層，不是單行提示）。

        每個後端寫三件事：**現在是多少**、**實際會送出什麼**、**可以填什麼**。
        只寫「high」的話，使用者無從判斷它到底有沒有真的送出去。
        """
        cfg = self.project.config
        thinking = bool(cfg.get("qwen_enable_thinking"))
        lines = ["思考強度＝模型想多深；越高越慢、也越耗額度。",
                 "●＝目前這個後端（狀態列的 🧠 顯示的就是它）", ""]
        for backend, (_, allowed, _) in EFFORT_SETTINGS.items():
            mark = "●" if backend == self.mode else " "
            entry = self._effort_entry(backend)
            effort = entry["effort"]
            allowed = [item["value"] for item in effort["options"]]
            current = effort["selected"] or "預設（不指定）"
            note = ("　⚠ 思考模式關閉，這一檔不會送出"
                    if backend == "qwen" and not thinking else "")
            lines.append(f"{mark} {backend:<7}目前：{current}{note}")
            lines.append(f"  {'':<7}送出：{effort.get('dispatch', '能力設定無效')}")
            lines.append(f"  {'':<7}可填：" + " / ".join(x or "default"
                                                        for x in allowed))
            if effort.get("status") == "unverified-passthrough":
                lines.append("         此模型的 effort 支援未驗證；CLI 拒絕時直接回報錯誤")
            lines.extend("         " + reason for reason in entry["reasons"])
            lines.append("")
        lines += ["改法：/effort <強度>　　　　改目前這個後端",
                  "　　　/effort <後端> <強度>　指定後端（claude／codex／qwen）",
                  "　　　/effort default　　　　回到不指定（Qwen 沒有這一檔）",
                  "也可以在 /settings 設定浮層裡調同一組值。"]
        return lines

    def set_effort(self, arg: str) -> None:
        """`/effort [後端] <強度>`。後端省略時改目前這個模式的。"""
        parts = (arg or "").split()
        backend = self.mode
        if parts and parts[0].lower() in EFFORT_SETTINGS:
            backend = parts.pop(0).lower()
        if not parts:
            self.show_info(self.effort_lines())
            return
        if backend not in EFFORT_SETTINGS:
            # auto 模式沒有「目前這個後端」可以改，猜錯的代價是改到別人的設定
            self.notify("自動模式要指定後端：/effort claude|codex|qwen <強度>")
            return
        key, _, _ = EFFORT_SETTINGS[backend]
        allowed = [item["value"] for item in self._effort_entry(backend)["effort"]["options"]]
        value = parts[0].strip().lower()
        if value in ("default", "off", "預設", "不指定", "-"):
            value = ""
        if value not in allowed:
            options = "、".join(x or "不指定（default）" for x in allowed)
            self.notify(f"{backend} 的強度只能是：{options}")
            return
        self._write_setting(key, value)

    # ------------------------------------------------------------ 本機生圖

    def _publish_image_preview(self, conv: Conversation,
                               snapshot: imagejobs.ImageJobSnapshot) -> None:
        if (not snapshot.preview_path or snapshot.preview_seq < 1
                or self._image_previews.get(snapshot.id, {}).get("seq", 0)
                >= snapshot.preview_seq):
            return
        preview = store_preview_image(self.images_dir, conv.id, {
            "path": snapshot.preview_path,
            "job_id": snapshot.id,
            "seq": snapshot.preview_seq,
            "step": snapshot.preview_step,
            "total": snapshot.preview_total,
        })
        if preview:
            self._image_previews[snapshot.id] = preview

    def generate_image(self, prompt: str) -> None:
        """`/image`：提交一個可查詢／可取消的 serial FIFO 圖片工作。"""
        if self.closing:
            self.notify("程式正在清理，暫停接受新工作")
            return
        prompt = (prompt or "").strip()
        if not prompt:
            self.notify("用法：/image 一隻貓坐在窗台上，逆光，淺景深")
            return
        with self.busy_lock:
            if self.busy and not self._image_job_ids:
                self.notify("上一件事還在處理中，請稍候或 /stop")
                return
            self.busy = True

        cfg = self.project.config
        self.turn_started = time.time()
        self._set_live_status("準備本機圖片工作…")
        conv = self.conv
        activities: list[str] = []
        finalized = threading.Event()

        def say(text: str) -> None:
            value = str(text)
            # imagegen 每 15 秒的心跳只更新單行進度，不落進永久對話。
            if not value.startswith(("生圖中…", "改圖中…", "遮罩改圖中…")):
                activities.append(value)
            self._set_live_status(value)
            self._touch()

        def runner(cancel_event, progress):
            if cfg.get("image_unload_qwen", True):
                from .backends import qwen_status, unload_qwen
                if qwen_status()["running"]:
                    unloaded = unload_qwen()
                    if unloaded.get("unload_blocked"):
                        raise RuntimeError("模型仍有執行中的請求，請在請求結束後生圖")
                    freed = unloaded["rss"] / 1024 ** 3
                    say(f"已卸載本機 LLM，釋放約 {freed:.1f} GB")
            return imagegen.generate(
                cfg, prompt, on_activity=say, on_progress=progress,
                on_preview=getattr(progress, "preview", None),
                should_stop=cancel_event.is_set)

        def updated(snapshot: imagejobs.ImageJobSnapshot) -> None:
            if snapshot.id not in self._image_job_owned:
                self._image_job_owned.append(snapshot.id)
            self._publish_image_preview(conv, snapshot)
            if snapshot.state not in imagejobs.TERMINAL_STATES:
                self._image_job_ids.add(snapshot.id)
            if snapshot.state == imagejobs.QUEUED:
                self._set_live_status(f"圖片 {snapshot.id} 排隊中（第 "
                                      f"{snapshot.queue_position or 1} 位）")
            elif snapshot.state == imagejobs.RUNNING:
                if snapshot.cancel_requested:
                    self._set_live_status(f"圖片 {snapshot.id} 停止並清理中…")
                elif snapshot.step is not None and snapshot.total:
                    self._set_live_status(f"圖片 {snapshot.id}：{snapshot.step}/"
                                          f"{snapshot.total} 步")
                elif snapshot.preview_step is not None:
                    self._set_live_status(f"圖片 {snapshot.id}：預覽 "
                                          f"{snapshot.preview_step}/"
                                          f"{snapshot.preview_total or '?'}")
                else:
                    self._set_live_status(f"圖片 {snapshot.id} 生成中…")
            elif snapshot.state in {imagejobs.STOPPING, imagejobs.CLEANUP_FAILED}:
                self._set_live_status(f"圖片 {snapshot.id}：停止並清理中" if
                                      snapshot.state == imagejobs.STOPPING else
                                      f"圖片 {snapshot.id}：清理未確認，仍保留容量")
            elif snapshot.state in imagejobs.TERMINAL_STATES and not finalized.is_set():
                finalized.set()
                self._finalize_image_job(conv, prompt, activities, snapshot)
            self._touch()

        try:
            submitted = imagejobs.default_manager().submit(
                mode="generate", prompt=prompt, source_count=0,
                runner=runner, on_update=updated, job_manager=self.jobs,
                job_owner=(self.jobs.owner(conv.id, "turn-" + uuid.uuid4().hex[:16])
                           if self.jobs else None))
        except Exception as exc:  # noqa: BLE001 — scheduler boundary
            with self.busy_lock:
                self.busy = bool(self._image_job_ids)
            self.status = ""
            self.notify(f"建立圖片工作失敗：{exc}")
            self._touch()
            return
        self.notify(f"已提交圖片工作 {submitted.id}；用 /jobs 查看，/cancel {submitted.id} 取消")
        self._touch()

    def inpaint_image(self, source_raw: str, mask_raw: str, prompt: str) -> None:
        """Submit a Qwen per-step latent-mask edit from source, mask and prompt."""
        if self.closing:
            self.notify("程式正在清理，暫停接受新工作")
            return
        prompt = (prompt or "").strip()
        try:
            source = Path(source_raw).expanduser().resolve()
            mask = Path(mask_raw).expanduser().resolve()
        except (OSError, RuntimeError, ValueError) as exc:
            self.notify(f"遮罩重繪路徑無法解析：{exc}")
            return
        if not source.is_file():
            self.notify(f"找不到原圖：{source}")
            return
        if not mask.is_file():
            self.notify(f"找不到遮罩：{mask}")
            return
        if not prompt:
            self.notify("用法：/inpaint <原圖路徑> <遮罩路徑> -- <要重繪的內容>")
            return
        with self.busy_lock:
            if self.busy and not self._image_job_ids:
                self.notify("上一件事還在處理中，請稍候或 /stop")
                return
            self.busy = True

        cfg = self.project.config
        self.turn_started = time.time()
        self._set_live_status("準備本機遮罩重繪…")
        conv = self.conv
        activities: list[str] = []
        finalized = threading.Event()

        def say(text: str) -> None:
            value = str(text)
            if not value.startswith(("生圖中…", "改圖中…", "遮罩改圖中…")):
                activities.append(value)
            self._set_live_status(value)
            self._touch()

        def runner(cancel_event, progress):
            if cfg.get("image_unload_qwen", True):
                from .backends import qwen_status, unload_qwen
                if qwen_status()["running"]:
                    unloaded = unload_qwen()
                    if unloaded.get("unload_blocked"):
                        raise RuntimeError("模型仍有執行中的請求，請在請求結束後生圖")
                    freed = unloaded["rss"] / 1024 ** 3
                    say(f"已卸載本機 LLM，釋放約 {freed:.1f} GB")
            return imagegen.fill(
                cfg, prompt, source, mask, on_activity=say,
                on_progress=progress,
                on_preview=getattr(progress, "preview", None),
                should_stop=cancel_event.is_set)

        command = f"/inpaint {source} {mask} -- {prompt}"

        def updated(snapshot: imagejobs.ImageJobSnapshot) -> None:
            if snapshot.id not in self._image_job_owned:
                self._image_job_owned.append(snapshot.id)
            self._publish_image_preview(conv, snapshot)
            if snapshot.state not in imagejobs.TERMINAL_STATES:
                self._image_job_ids.add(snapshot.id)
            if snapshot.state == imagejobs.QUEUED:
                self._set_live_status(f"遮罩重繪 {snapshot.id} 排隊中（第 "
                                      f"{snapshot.queue_position or 1} 位）")
            elif snapshot.state == imagejobs.RUNNING:
                if snapshot.cancel_requested:
                    self._set_live_status(f"遮罩重繪 {snapshot.id} 停止並清理中…")
                elif snapshot.preview_step is not None:
                    self._set_live_status(f"遮罩重繪 {snapshot.id}：預覽 "
                                          f"{snapshot.preview_step}/"
                                          f"{snapshot.preview_total or '?'}")
                elif snapshot.step is not None and snapshot.total:
                    self._set_live_status(f"遮罩重繪 {snapshot.id}：{snapshot.step}/"
                                          f"{snapshot.total} 步")
                else:
                    self._set_live_status(f"遮罩重繪 {snapshot.id} 執行中…")
            elif snapshot.state in {imagejobs.STOPPING, imagejobs.CLEANUP_FAILED}:
                self._set_live_status(f"圖片 {snapshot.id}：停止並清理中" if
                                      snapshot.state == imagejobs.STOPPING else
                                      f"圖片 {snapshot.id}：清理未確認，仍保留容量")
            elif snapshot.state in imagejobs.TERMINAL_STATES and not finalized.is_set():
                finalized.set()
                self._finalize_image_job(
                    conv, prompt, activities, snapshot,
                    user_text=command,
                    success_text=f"遮罩重繪完成：{prompt}",
                    model="Qwen-Image-Edit-2511 (latent mask)")
            self._touch()

        try:
            submitted = imagejobs.default_manager().submit(
                mode="fill", prompt=prompt, source_count=1,
                runner=runner, on_update=updated, job_manager=self.jobs,
                job_owner=(self.jobs.owner(conv.id, "turn-" + uuid.uuid4().hex[:16])
                           if self.jobs else None))
        except Exception as exc:  # noqa: BLE001 — scheduler boundary
            with self.busy_lock:
                self.busy = bool(self._image_job_ids)
            self.status = ""
            self.notify(f"建立遮罩重繪工作失敗：{exc}")
            self._touch()
            return
        self.notify(f"已提交遮罩重繪工作 {submitted.id}；"
                    f"用 /jobs 查看，/cancel {submitted.id} 取消")
        self._touch()

    def _finalize_image_job(self, conv: Conversation, prompt: str,
                            activities: list[str],
                            snapshot: imagejobs.ImageJobSnapshot, *,
                            user_text: str | None = None,
                            success_text: str | None = None,
                            model: str = "Qwen-Image-2512") -> None:
        """只在 manager 宣告 terminal 後，把一組完整 user/assistant pair 落盤。"""
        acts = list(activities)
        parts = [{"t": "act", "v": item} for item in acts]
        self._image_finalize_lock.acquire()
        original_count = len(conv.messages)
        original_title = conv.title
        original_updated = conv.updated
        terminal_note = ""
        try:
            conv.add_user(user_text or f"/image {prompt}")
            if snapshot.state == imagejobs.SUCCEEDED and snapshot.output \
                    and Path(snapshot.output).is_file():
                rel = store_image(self.images_dir, conv.id, snapshot.output)
                if rel:
                    parts.append({"t": "img", "v": rel})
                    conv.add_assistant(
                        "qwen", model, success_text or f"已生成：{prompt}", True,
                        activities=acts, images=[rel], parts=parts)
                    terminal_note = f"圖片工作 {snapshot.id} 完成"
                else:
                    error = ("圖片推論已完成，但無法複製到對話圖片目錄；"
                             f"原始輸出仍在 {snapshot.output}")
                    conv.add_assistant(
                        "qwen", model, "", False,
                        error=error, activities=acts, parts=parts)
                    terminal_note = f"圖片工作 {snapshot.id}：{error}"
            else:
                error = snapshot.error or f"圖片工作 {snapshot.state}"
                conv.add_assistant("qwen", model, "", False,
                                   error=error, activities=acts, parts=parts)
                terminal_note = f"圖片工作 {snapshot.id}：{error}"
            conv.save()
        except Exception as exc:  # noqa: BLE001 — terminal persistence boundary
            # save() 失敗時不可讓只存在記憶體的訊息看起來已落盤。
            del conv.messages[original_count:]
            conv.title = original_title
            conv.updated = original_updated
            terminal_note = (f"圖片工作 {snapshot.id} 已結束，但終態無法保存：{exc}；"
                             "忙碌狀態已解除")
        finally:
            self._image_finalize_lock.release()
            # Persistence failure must never strand the owner in busy forever.
            with self.busy_lock:
                self._image_job_ids.discard(snapshot.id)
                self.busy = bool(self._image_job_ids)
            if self._image_job_ids:
                self.status = f"還有 {len(self._image_job_ids)} 個圖片工作"
            else:
                self.status = ""
            self.notify(terminal_note)
            self._touch()

    def image_job_lines(self) -> list[str]:
        manager = imagejobs.control_manager()
        rows = [manager.get(job_id) for job_id in reversed(self._image_job_owned)]
        rows = [row for row in rows if row is not None]
        if not rows:
            return ["這個 TUI 尚未提交圖片工作"]
        labels = {imagejobs.QUEUED: "排隊", imagejobs.RUNNING: "執行中",
                  imagejobs.SUCCEEDED: "完成", imagejobs.FAILED: "失敗",
                  imagejobs.CANCELLED: "已取消"}
        lines = []
        for row in rows[:20]:
            progress = (f" {row.step}/{row.total} 步" if row.step is not None
                        and row.total else "")
            preview = (f"　預覽 {row.preview_step}/"
                       f"{row.preview_total or '?'} {row.preview_path}"
                       if row.preview_path and row.preview_step is not None else "")
            queue = (f" 第 {row.queue_position} 位" if row.state == imagejobs.QUEUED
                     and row.queue_position else "")
            lines.append(f"{row.id}　{row.mode}　{labels.get(row.state, row.state)}"
                         f"{queue}{progress}　{row.elapsed:.0f}s　"
                         f"{row.prompt_summary}{preview}")
        return lines

    def job_lines(self, job_id: str = "") -> list[str]:
        if self.jobs is None:
            return self.image_job_lines()
        owner = self.jobs.owner(self.conv.id)
        rows = ([self.jobs.get(owner, job_id)] if job_id else self.jobs.list(owner))
        rows = [row.as_dict() for row in rows if row is not None]
        rows.extend(row for row in self.jobs.history if
                    row.get("owner", {}).get("conversation") == self.conv.id and
                    (not job_id or row["id"] == job_id))
        labels = {"queued": "排隊", "running": "執行中", "stopping": "停止並清理中",
                  "cleanup_failed": "清理未確認，仍保留容量", "succeeded": "完成",
                  "failed": "失敗", "cancelled": "已取消且資源已釋放",
                  "interrupted": "上次執行中斷，資源狀態未知"}
        return [f"{row['id']}　{row['kind']}　{labels.get(row['state'], row['state'])}"
                + ("　上次執行的診斷" if row.get("historical") else "")
                + (f"　{row['progress'][0]}/{row['progress'][1] or '?'}"
                   if row.get("progress", [None])[0] is not None else "")
                + ("　診斷寫入失敗" if row.get("diagnostics_error") else "")
                for row in rows[:20]] or ["目前對話沒有符合的工作"]

    def cancel_job(self, job_id: str = "latest") -> None:
        if self.jobs is None:
            self.cancel_image_job(job_id)
            return
        owner = self.jobs.owner(self.conv.id)
        target = (job_id or "latest").strip()
        if target == "latest":
            rows = self.jobs.list(owner, active_only=True)
            target = next((row.id for row in rows if row.cancel_requested_at is None), "")
        if target and self.jobs.cancel(owner, target):
            self.notify(f"已收到取消要求：{target}；等待資源清理")
        elif target and self.jobs.retry_cleanup(owner, target):
            self.notify(f"已重新要求釋放資源：{target}")
        else:
            self.notify("找不到目前對話的可取消工作，或已在取消中")

    def cancel_image_job(self, job_id: str = "latest") -> None:
        manager = imagejobs.control_manager()
        target = (job_id or "latest").strip()
        if target == "latest":
            target = next((value for value in reversed(self._image_job_owned)
                           if (manager.get(value) is not None and
                               manager.get(value).state not in imagejobs.TERMINAL_STATES)), "")
        if not target or target not in self._image_job_owned:
            self.notify("找不到這個 TUI 的可取消圖片工作")
        elif manager.cancel(target):
            self.notify(f"已要求取消圖片工作 {target}")
        else:
            self.notify(f"圖片工作 {target} 已結束或正在取消")

    # ------------------------------------------------------------ 問使用者

    def ask_user(self, question: str, options, timeout: float) -> str:
        """工具層要問使用者：擺出浮層並**擋住**，直到有答案、停止或逾時。

        逾時一定要能自己走下去——把回合永遠掛在那裡比猜錯還糟。
        """
        event = threading.Event()
        with self._ask_lock:
            self._ask = {"question": question, "options": list(options or []),
                         "event": event, "answer": None}
        self.request_view("ask", {"question": question,
                                  "options": list(options or [])})
        self._touch()
        answered = event.wait(max(1.0, float(timeout)))
        with self._ask_lock:
            answer = (self._ask or {}).get("answer")
            self._ask = None
        self.request_view("ask_done", None)
        self._touch()
        if self.control.stop_requested:
            return "（使用者停止了這個回合）"
        if not answered or not answer:
            return ("（使用者沒有回答，逾時了）請用你現有的資訊繼續，"
                    "並在最後說明你做了什麼假設。")
        return str(answer)

    def answer_question(self, text: str) -> bool:
        """把一行輸入當成提問的答案。有在等答案才回 True。"""
        with self._ask_lock:
            pending = self._ask
            if not pending or pending.get("answer") is not None:
                return False
            pending["answer"] = text
            # ask_user 正在這個 event 上等待，所以此時 engine 不會同時寫 conv。
            # 把答案當真正 user message 落盤，畫面重繪或重開後都不會消失。
            original_count = len(self.conv.messages)
            original_title = self.conv.title
            original_updated = self.conv.updated
            try:
                self.conv.add_user(text)
                self.conv.save()
            except OSError as exc:
                del self.conv.messages[original_count:]
                self.conv.title = original_title
                self.conv.updated = original_updated
                self.pending_user = text  # 至少在這回合結束前仍看得到
                self.notify(f"回答已送出，但無法保存到對話紀錄：{exc}")
            pending["event"].set()
        self._set_live_status("已收到你的回答，Qwen 繼續執行…")
        self._touch()
        return True

    @property
    def pending_question(self):
        with self._ask_lock:
            return dict(self._ask) if self._ask else None

    def unload_qwen(self) -> None:
        """卸載本機模型，把記憶體還給別的 MLX 工作（例如生圖）。"""
        from .backends import unload_qwen
        before = unload_qwen()
        if before.get("unload_blocked"):
            self.notify("模型仍有執行中的請求，請在請求結束後卸載")
            return
        if not before["running"]:
            self.notify("本機模型目前沒有載入（下次用 Qwen 時才會啟動）")
            return
        freed = before["rss"] / 1024 ** 3
        self.notify(f"已卸載本機模型，釋放約 {freed:.1f} GB"
                    f"——下次用 Qwen 會自動重新載入（要再等一次載入時間）")

    def qwen_memory_line(self) -> str:
        from .backends import qwen_status
        state = qwen_status()
        if not state["running"]:
            return "本機模型：未載入"
        return (f"本機模型：載入中，約 {state['rss'] / 1024 ** 3:.1f} GB"
                f"（PID {state['pid']}）——要騰出記憶體可用 /unload")

    def toggle_thinking(self) -> None:
        self.expand_thinking = not self.expand_thinking
        self.notify("思考內容已展開（再按一次收合）" if self.expand_thinking
                    else "思考內容已收合成一行")

    def toggle_thinking_block(self, key: str) -> None:
        """只展開／收合被點到的那一段思考。

        鍵用訊息的 ts 組成（見 `tuiview.thinking_key`），所以 /compact、/rewind、
        切換對話讓訊息位移之後也不會對到別段；對不上的舊鍵留著也無害。
        """
        if key.startswith("window:"):
            try:
                raw_offset, target = key[len("window:"):].split(":", 1)
                offset = max(0, int(raw_offset))
            except (TypeError, ValueError):
                return
            self.activity_windows[target] = offset
            self.expanded_thinking.add(target)
        elif key in self.expanded_thinking:
            self.expanded_thinking.discard(key)
            self.activity_windows.pop(key, None)
        else:
            self.expanded_thinking.add(key)
            self.activity_windows[key] = 0
        self._touch()

    def toggle_mouse(self) -> None:
        self.mouse_enabled = not self.mouse_enabled
        self.request_view("mouse", self.mouse_enabled)
        self.notify("滑鼠已開啟——滾輪可捲動、思考摘要點一下就展開；"
                    "此時無法框選，要複製請用 /copy，或按住 Option/Fn/Shift 繞過"
                    if self.mouse_enabled else
                    "滑鼠已關閉——現在可以正常框選複製了"
                    "（捲動用 PgUp/PgDn，思考用 /think 展開）")

    def tool_layer_lines(self) -> list[str]:
        from ..agent.sandbox import Workspace
        from ..agent.tools import TOOL_SPECS, available_tools
        cfg = self.project.config
        if not cfg.get("qwen_tools", True):
            return ["本機 Qwen 的工具層已關閉（config.json 的 qwen_tools=false）"]
        workspace = Workspace(self.project.root, permission=self.qwen_permission,
                              allow_network=bool(cfg.get("qwen_allow_network")),
                              allow_web=bool(cfg.get("qwen_web_access")))
        workers_on = bool(cfg.get("qwen_writable_workers", True))
        active = {spec.name for spec in available_tools(
            workspace, include_writable_workers=workers_on)}
        lines = [
            f"Qwen 工具層：{self.qwen_permission}　"
            f"Web{'允許' if cfg.get('qwen_web_access') else '禁止'}　"
            f"shell 網路{'允許' if cfg.get('qwen_allow_network') else '禁止'}　"
            f"worker{'開' if workers_on else '關'}　"
            f"MCP{'開' if cfg.get('qwen_mcp_enabled') else '關'}　"
            f"每回合最多 {cfg.get('qwen_max_iterations', 12)} 輪",
        ]
        for spec in TOOL_SPECS:
            mark = "✓" if spec.name in active else "✗"
            lines.append(f"  {mark} {spec.name:<12}"
                         f"{spec.description.split('。', 1)[0]}。")
        if cfg.get("qwen_mcp_enabled"):
            servers = cfg.get("qwen_mcp_servers") or {}
            count = len(servers) if isinstance(servers, dict) else 0
            lines.append(f"  MCP：設定 {count} 個 server；工具於每回合受限探索後動態加入")
        lines.append("用 /qperm 切換權限；細節見 ccb tools")
        return lines

    def status_lines(self) -> list[str]:
        from .. import prompts
        from ..launcher import find_claude, find_codex
        cfg = self.project.config
        stats = compact_mod.context_stats(self.conv, config=cfg)
        lines = [
            f"專案：{self.project.root}",
            f"對話：{self.conv.title or '（新對話）'}"
            f"（{stats['messages']} 則、"
            f"{'精確' if stats['token_exact'] else '估算'} "
            f"{stats['tokens']:,} tokens）",
            f"目前後端：{self.mode_label()}"
            + (f" · {self.model}" if self.model else ""),
            f"取向：{prompts.active_name(self.project) or '（無）'}"
            f"　路由偏好：{cfg.get('route_bias', 'balanced')}"
            f"　分類器：{cfg.get('router_backend', 'claude')}",
            "思考強度："
            + "　".join(f"{name} {effort_value(cfg, name) or '預設'}"
                        for name in EFFORT_SETTINGS)
            + "（詳細與改法用 /effort）"
            + ("" if cfg.get("qwen_enable_thinking")
               else "　⚠ qwen 未開思考模式，它那一檔不會送出"),
            f"claude 執行檔：{find_claude() or '（找不到）'}",
            f"codex 執行檔：{find_codex() or '（找不到）'}",
            f"Qwen 模型：{backends.variant_model_name(cfg)}"
            f"（{backends._qwen_model_path(cfg)}）",
            self.qwen_memory_line(),
            f"交接檔：{self.project.handoff_file}",
        ]
        catalog = self.capabilities()
        lines.append(f"模型能力模式：{catalog['mode']}（revision {catalog['revision'][:12]}）")
        active = self.control.model_profile if self.busy else None
        if active is not None:
            lines.append(f"本回合模型：{active.model.backend} · {active.model.identity or 'CLI 預設'} · {active.revision[:12]}")
        for entry in catalog["backends"].values():
            lines.extend("能力：" + reason for reason in entry["reasons"])
        local_profile = catalog["backends"]["qwen"].get("profile")
        if local_profile:
            theoretical = local_profile["model"]["context"]["value"]
            memory = local_profile["resources"]["resident"]["value"]
            lines.append(f"Qwen 模型宣告上限：{theoretical if theoretical is not None else '未知'} tokens；"
                         f"有效輸入預算 {local_profile['context_tokens']} tokens，字元限制另計")
            lines.append(f"既有本機常駐記憶體紀錄：{memory if memory is not None else '未知'} GiB（非本次量測）")
        from ..agent.checkpoint import public_summary
        pending = public_summary(self.conv.qwen_checkpoint)
        if pending:
            lines.append(pending + "（用 /continue 續跑）")
        latest = next((message for message in reversed(self.conv.messages)
                       if message.get("role") == "assistant"), None)
        if latest is not None:
            semantic = latest.get("outcome")
            labels = {
                "complete": "完成", "partial": "部分完成",
                "stopped": "已停止", "blocked": "受阻",
                "failed": "失敗", "running": "執行中",
            }
            if semantic in labels:
                evidence = latest.get("evidence") or []
                verified = sum(1 for item in evidence
                               if isinstance(item, dict) and item.get("verified"))
                lines.append(
                    f"上一回合語意狀態：{labels[semantic]}"
                    f"（驗證證據 {verified}/{len(evidence)}；"
                    f"待處理 {len(latest.get('pending_work') or [])}）")
                if latest.get("trace_id") or latest.get("turn_id"):
                    lines.append(
                        "  trace=" + str(latest.get("trace_id") or "-")
                        + " turn=" + str(latest.get("turn_id") or "-"))
                if latest.get("durable_progress"):
                    lines.append("  已落盤進度：")
                    lines.extend(
                        "    " + row for row in
                        str(latest["durable_progress"]).splitlines()[:10])
                for item in (latest.get("pending_work") or [])[:10]:
                    lines.append(f"  待處理：{item}")
            elif latest.get("backend") == "qwen":
                lines.append("上一則 Qwen 記錄為舊格式：沒有語意 outcome/trace，"
                             "不能當作已驗證完成。")
        if self.busy and self.live_agent_status:
            active = self.live_agent_status
            counters = active.get("counters") \
                if isinstance(active.get("counters"), dict) else {}
            evidence = active.get("evidence") \
                if isinstance(active.get("evidence"), dict) else {}
            pending_state = active.get("pending") \
                if isinstance(active.get("pending"), dict) else {}
            lines += [
                "目前 Qwen journal 投影："
                f"phase={active.get('phase', '?')} "
                f"outcome={active.get('outcome', 'running')}",
                f"  rounds={counters.get('model_rounds', 0)} "
                f"tools={counters.get('tool_calls', 0)} "
                f"verified={evidence.get('verified', 0)} "
                f"pending_calls={len(pending_state.get('calls') or [])} "
                f"pending_workers={len(pending_state.get('workers') or [])}",
                f"  subgoal={active.get('current_subgoal') or '（尚未產生）'}",
            ]
            for item in (active.get("queued_followups") or [])[:10]:
                lines.append(f"  排隊追問：{item}")
        return lines

    def run_sync(self) -> None:
        def work():
            from ..sync import run_sync as do_sync
            counts = do_sync(self.project, quiet=True)
            total = sum(counts.values())
            self.notify(f"同步完成：新增 {total} 則到交接檔"
                        if total else "同步完成：沒有新訊息")
        self._run_background("同步中…", work)

    def write_note(self, text: str) -> None:
        try:
            from ..context import Handoff
            Handoff(self.project).append_note(text)
            self.notify("已寫入交接筆記")
        except OSError as exc:
            self.notify(f"寫入失敗：{exc}")

    def import_artifact(self, arg: str) -> None:
        """把一份已落在本機的 artifact 匯入這個對話。

        ccb 讀不到線上的 artifact（`claude -p` 沒有 Artifact 工具，Codex 與 Qwen
        連帳號通道都沒有），所以這裡只讀本機檔案：不連網路、不碰任何憑證。
        找不到時要講出唯一能修好它的動作，而不是回一句查無資料（R-U11 的精神）。
        """
        def work():
            from . import artifacts as art
            cfg = self.project.config
            landed, skipped = art.discover(cfg.get("artifact_roots") or None)
            self.last_artifacts = landed
            want = (arg or "").strip()
            if not want:
                self.show_info(self._artifact_list_lines(landed, skipped))
                return
            item, why = art.resolve(want, landed)
            if item is None:
                self.notify_many([f"匯入失敗：{why}", ARTIFACT_HOWTO])
                return
            try:
                html = item.path.read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                self.notify(f"讀不到 {item.path}：{exc.strerror or exc}")
                return
            body = art.reduce_html(html)
            if not body.strip():
                self.notify(f"{item.path.name} 抽不出任何文字（可能不是 artifact HTML）")
                return
            cap = max(1000, int(cfg.get("artifact_import_chars") or 40000))
            omitted = max(0, len(body) - cap)
            if omitted:
                body = body[:cap]
            if self.control is not None and self.control.stop_requested:
                # 中斷不能留半則訊息：加進對話是最後一步，這裡回頭還來得及
                self.notify("已取消，沒有匯入任何內容")
                return
            self.conv.add_artifact(
                body, title=item.title,
                source=item.url or str(item.path),
                provenance={"artifact_id": item.artifact_id,
                            "path": str(item.path),
                            "title": item.title,
                            **({"url": item.url} if item.url else {})},
                truncated=omitted)
            self.conv.save()
            budget = max(1, int(cfg.get("qwen_history_chars") or 240000))
            lines = [f"已匯入「{item.title}」：{len(body):,} 字元"
                     f"（約佔 Qwen 每回合重帶預算的 {len(body) * 100 // budget}%）"]
            if omitted:
                lines.append(f"  超過匯入上限，省略約 {omitted:,} 字元"
                             f"（上限設定：artifact_import_chars）")
            if skipped:
                lines.append(f"  掃描時略過 {len(skipped)} 個檔案")
            self.notify_many(lines)
            self._touch()

        self._run_background("匯入 artifact…", work)

    def _artifact_list_lines(self, landed, skipped) -> list[str]:
        if not landed:
            return ["本機沒有找到任何已落地的 artifact。", "", ARTIFACT_HOWTO,
                    "也可以直接給路徑：/artifact ~/某處/artifact-xxxx.html"] + (
                        [f"（掃描時略過：{why}）" for why in skipped[:5]] if skipped else [])
        lines = [f"本機已落地的 artifact（{len(landed)} 筆，新的在前）：", ""]
        for i, item in enumerate(landed, 1):
            lines.append(f"{i:>2}. {item.title}")
            lines.append(f"    {item.artifact_id} · {item.age_text()}")
        lines += ["", "用 /artifact <序號|id|url|路徑> 匯入其中一份。"]
        if skipped:
            lines.append(f"（掃描時略過 {len(skipped)} 個檔案）")
        return lines

    def export_markdown(self, target: str = "") -> str | None:
        """依明確隱私模式原子匯出；舊的 `/export [path]` 仍可用。"""
        from .export import export_conversation, parse_request
        try:
            request = parse_request(
                target,
                default_mode=str(self.project.config.get(
                    "qwen_export_default_mode") or "concise"))
            exported = export_conversation(
                self.conv,
                trace_root=self.project.shared_dir / "chat" / "traces",
                default_dir=self.chat_dir / "export",
                request=request)
            if exported.mode == "full-local":
                self.notify("⚠ full-local 匯出可能含私人路徑、prompt、"
                            "工具輸出與本機 raw blobs；請勿上傳或分享。")
            for warning in exported.warnings:
                self.notify("⚠ " + warning)
            return str(exported.path)
        except (OSError, ValueError) as exc:
            self.notify(f"匯出失敗：{exc}")
            return None

    # ------------------------------------------------------ 啟動畫面

    def startup_info(self) -> list[str]:
        """啟動畫面上方的環境摘要：在哪個資料夾、用哪個 AI、有哪些對話。

        會顯示的東西刻意跟「當下的模式」連動——用 Claude 時看權限、用 Codex 時
        看沙箱、用 Qwen 時看工具層、auto 時看路由表。全部都列反而會讓人漏看重點。
        """
        cfg = self.project.config
        lines = [f"📁 專案    {_shorten_path(self.project.root)}"]

        if self.mode == "auto":
            routes = cfg.get("routes") or {}
            pairs = []
            for category, route in routes.items():
                if isinstance(route, dict):
                    model = route.get("model") or ""
                    pairs.append(f"{category}→{self._backend_label(route.get('backend', ''))}"
                                 + (f"·{model}" if model else ""))
            lines.append(_clip_w("🤖 AI      自動路由（" + "、".join(pairs) + "）", 74))
            if not self._auto_can_reach_qwen():
                lines.append("           ⚠ 路由表裡沒有 Qwen——自動模式不會用到本機模型")
        else:
            label = self._mode_label()
            model = self.model or (cfg.get(f"{self.mode}_model") or "")
            if self.mode == "qwen":
                # 實際載入哪顆由權重版本決定，不是 qwen_model 那個顯示字串。
                model = backends.variant_model_name(cfg)
            detail = ""
            if self.mode == "claude":
                detail = f"（權限 {self.permission}、強度 {self.effort_label('claude')}）"
            elif self.mode == "codex":
                detail = f"（沙箱 {self.sandbox}、強度 {self.effort_label('codex')}）"
            elif self.mode == "qwen":
                tools_on = cfg.get("qwen_tools", True)
                tools_label = ("動態工具包" if cfg.get("qwen_dynamic_tools", True)
                               else "完整工具集")
                thinking = cfg.get("qwen_enable_thinking")
                effort = (f"強度 {effort_value(cfg, 'qwen')}" if thinking
                          else "未開思考（強度不會送出）")
                detail = (f"（{self.qwen_permission}、"
                          f"{'離線' if not cfg.get('qwen_allow_network') else '可連網'}、"
                          f"{tools_label if tools_on else '無工具'}、{effort}）")
            lines.append(f"🤖 AI      {label}"
                         + (f" · {model}" if model else " · 預設")
                         + (f"　{detail}" if detail else ""))

        items = self.list_conversations()
        with_messages = [c for c in items if c.get("count")]
        if with_messages:
            latest = with_messages[0]
            title = _clip_w(latest["title"], 24)
            lines.append(f"💬 對話    {len(items)} 個，最近：「{title}」"
                         f"（{latest['count']} 則 · {_fmt_ago(latest['updated'])}）")
        else:
            lines.append("💬 對話    （還沒有任何對話）")

        from .. import prompts
        profile = prompts.active_name(self.project)
        bias = cfg.get("route_bias", "balanced")
        taste = f"🎚 取向    {profile or '（無自訂提示詞）'}"
        if self.mode == "auto" and bias not in ("", "balanced"):
            taste += f"　路由偏好 {bias}"
        lines.append(_clip_w(taste, 74))

        scopes = self.scope_list()
        if scopes:
            lines.append(_clip_w("👁 唯讀範圍  " + "、".join(
                _shorten_path(x, 40) for x in scopes), 74))

        # 跑到一半原始碼被更新（例如剛 git pull 或正在開發）——Python 不會重載，
        # 使用者會以為「修好的東西沒生效」。直接講出來。
        from ..util import source_changed_since_start
        changed = source_changed_since_start()
        if changed:
            lines.append(f"⚠ 程式碼在本次啟動後又更新了"
                         f"（{time.strftime('%H:%M', time.localtime(changed))}）"
                         f"——離開再重開 ccb 才會生效")

        handoff = self.project.handoff_file
        if handoff.is_file():
            stat = handoff.stat()
            lines.append(f"💾 交接檔  {stat.st_size / 1024:.1f} KB · "
                         f"{_fmt_ago(stat.st_mtime)}")
        return lines

    def startup_choices(self) -> list[dict]:
        """啟動畫面的選項。第一個永遠是「最省事的那個」，Enter 直接走。"""
        items = self.list_conversations()
        current = next((c for c in items if c["id"] == self.conv.id), None)
        choices: list[dict] = []

        def resume_entry(entry: dict, verb: str) -> dict:
            title = _clip_w(entry["title"], 34)
            return {"action": "resume", "id": entry["id"],
                    "label": f"{verb}：「{title}」"
                             f"（{entry['count']} 則 · {_fmt_ago(entry['updated'])}）"}

        if current and current.get("count"):
            choices.append(resume_entry(current, "繼續上次對話"))
        else:
            # 目前這個是空白對話（例如上次選了「開新對話」就關掉了）。
            # 這時「繼續」該指向最近一個真的有內容的對話，否則等於沒得選。
            recent = next((c for c in items
                           if c.get("count") and c["id"] != self.conv.id), None)
            if recent:
                choices.append(resume_entry(recent, "繼續最近的對話"))

        choices.append({"action": "new",
                        "label": ("使用目前的空白對話"
                                  if current and not current.get("count")
                                  else "開一個新對話")})
        picked = {c.get("id") for c in choices if c.get("id")} | {self.conv.id}
        others = [c for c in items if c["id"] not in picked and c.get("count")]
        if others:
            choices.append({"action": "pick",
                            "label": f"選擇其他對話…（還有 {len(others)} 個）"})
        choices.append({"action": "model",
                        "label": f"切換 AI…（目前：{self._mode_label()}）"})
        choices.append({"action": "settings", "label": "⚙ 調整設定…"})
        return choices

    # ------------------------------------------------------ 壓縮 / 摘要

    def start_compact(self, instruction: str, *, replace: bool) -> None:
        """/compact（replace=True）與 /recap（replace=False）共用。"""
        if not self.conv.messages:
            self.notify("這個對話還沒有內容")
            return
        cfg = self.project.config
        backend, why = compact_mod.resolve_backend(
            self.project, str(cfg.get("compact_backend") or "auto"))
        model = str(cfg.get("compact_model") or "")
        if backend == "qwen":
            model = ""          # Qwen 的模型由 qwen_model_path 唯一決定
        if why:
            self.notify(why)
        keep = int(cfg.get("compact_keep_recent", compact_mod.KEEP_RECENT_DEFAULT))
        if replace and len(self.conv.messages) <= keep:
            self.notify(f"目前只有 {len(self.conv.messages)} 則訊息，"
                        f"不到壓縮門檻（保留最近 {keep} 則），不用壓縮")
            return
        verb = "壓縮" if replace else "摘要"

        def work():
            summary, error = compact_mod.summarize(
                self.project, self.conv.messages, backend=backend, model=model,
                instruction=instruction, stopped=lambda: self.control.stop_requested,
                checkpoint=self.conv.qwen_checkpoint)
            if error:
                self.notify(f"{verb}失敗：{error}")
                return
            if not replace:
                self.notify_many([f"── 對話摘要（由 {self._backend_label(backend)} 產生）──",
                                  *summary.splitlines(),
                                  "──（這只是顯示，對話沒有被修改；要真的壓縮用 /compact）──"])
                return
            try:
                covered, backup = compact_mod.compact(self.conv, summary, keep)
            except compact_mod.BackupFailed as exc:
                self.notify(f"壓縮已中止：{exc}")
                return
            if covered == 0:
                self.notify("沒有可壓縮的訊息")
                return
            note = f"已壓縮 {covered} 則訊息成摘要，保留最近 {keep} 則"
            if backup:
                note += f"（原對話已備份到 {backup.name}）"
            self.notify(note)

        self._run_background(f"{verb}中（{self._backend_label(backend)}）…", work)

    def _run_background(self, status: str, work) -> None:
        """跑一件會花時間的事，期間鎖住 busy（跟送訊息共用同一把鎖）。"""
        if self.closing:
            self.notify("程式正在清理，暫停接受新工作")
            return
        with self.busy_lock:
            if self.busy:
                self.notify("上一件事還在處理中，請稍候或 /stop")
                return
            self.busy = True
            self.control = TurnControl(self.jobs)
        self.control.ask = self.ask_user
        self.turn_started = time.time()
        self._set_live_status(status)
        self._touch()

        def runner():
            try:
                work()
            except Exception as exc:              # noqa: BLE001
                self.notify(f"失敗：{type(exc).__name__}：{exc}")
            finally:
                self.busy = False
                self.status = ""
                self._touch()

        threading.Thread(target=runner, daemon=True).start()

    def _mode_label(self) -> str:
        return {"auto": "自動", "claude": "Claude", "codex": "Codex",
                "qwen": "Qwen（本機）"}[self.mode]

    def help_lines(self) -> list[str]:
        return commands_mod.help_lines()

    def command_suggestions(self, prefix: str):
        """輸入 / 開頭時的補全候選（給檢視層畫提示列）。"""
        return commands_mod.suggest(prefix)

    # ------------------------------------------------------------ 送訊息

    def submit(self, text: str) -> bool:
        if self.closing:
            self.notify("程式正在清理，暫停接受新工作")
            return False
        with self.busy_lock:
            if self.busy:
                self.notices.append("上一則還在處理中，請稍候或 /stop")
                self._touch()
                return False
            self.busy = True
            self.control = TurnControl(self.jobs)
        self.control.ask = self.ask_user
        self.pending_user = text
        # 本回合開始的時刻。本機模型一輪可能要好幾分鐘，畫面上不顯示已經跑多久，
        # 使用者無從判斷是還在跑還是卡死了（實際問過「這是還有在跑嗎」）。
        self.turn_started = time.time()
        self._set_live_status("送出中…")
        self._touch()
        threading.Thread(target=self._process, args=(text,), daemon=True).start()
        return True

    def _process(self, text: str) -> None:
        conv = self.conv
        try:
            result = run_turn(self.project, conv, self.images_dir,
                              self.mode, self.model, text,
                              {"permission": self.permission,
                               "sandbox": self.sandbox,
                               "qwen_permission": self.qwen_permission,
                               "qwen_extra_roots": list(self.extra_roots),
                               **effort_options(self.project.config)},
                              self._emit, self.control)
            self._accumulate_usage(result)
        except Exception as exc:
            # busy 會在 finally 解除；只寫 status 的話下一次重繪就看不到錯誤。
            # 透過 notice 留在輸入框上方，避免「突然不動、也不知道發生什麼」。
            self.status = ""
            self.notify(f"回合失敗：{type(exc).__name__}：{exc}")
            self.pending = None
        finally:
            self.pending_user = None
            self.busy = False
            # assistant_done normally clears this projection.  An exception can
            # bypass that event, so never let a previous turn masquerade as live.
            self.live_agent_status = {}
            self._touch()

    def _accumulate_usage(self, result) -> None:
        u = (result or {}).get("usage") or {}
        self.session["turns"] += 1
        self.session["input"] += u.get("input", 0)
        self.session["output"] += u.get("output", 0)
        self.session["cost"] += u.get("cost", 0.0)
        if u.get("last_input") or u.get("input"):
            # Qwen agent turns can make many model requests. The aggregate is
            # useful for cost, while the final request is the meaningful context.
            self.session["last_input"] = u.get("last_input") or u["input"]
        rl = (result or {}).get("rate_limit")
        if rl:
            self.rate_limit = rl

    def _emit(self, ev: dict) -> None:
        """engine 過程事件 → 更新串流緩衝與狀態列。"""
        etype = ev["type"]
        if etype == "user_message":
            pass  # conv.add_user 稍後會寫入；pending_user 已即時回聲
        elif etype == "routing":
            self._set_live_status("判斷該用哪個 AI…")
        elif etype == "route":
            self.status = ""
            note = (f"自動路由 → {self._backend_label(ev['backend'])}"
                    + (f"·{ev['model']}" if ev.get("model") else "")
                    + f"（{ev.get('reason', '')}）")
            self.pending = {"backend": ev["backend"], "model": ev.get("model", ""),
                            "text": "", "activities": [], "images": [],
                            "parts": [], "route": note}
        elif etype == "assistant_start":
            self.pending_user = None
            self.live_agent_status = {}
            self._set_live_status(f"{self._backend_label(ev['backend'])} 回覆中…")
            if self.pending is None:
                self.pending = {"backend": ev["backend"], "model": ev.get("model", ""),
                                "text": "", "activities": [], "images": [],
                                "parts": [], "route": None}
            else:
                self.pending["backend"] = ev["backend"]
                self.pending["model"] = ev.get("model", "")
        elif etype == "delta":
            if self.pending:
                self.pending["text"] += ev["payload"]
                self._add_part("text", ev["payload"])
            self._set_live_status("正在輸出回覆…")
        elif etype == "activity":
            if self.pending:
                self.pending["activities"].append(ev["payload"])
                self._add_part("act", ev["payload"])
            self._set_live_status(str(ev["payload"]))
        elif etype == "status":
            self._set_live_status(str(ev.get("payload") or "處理中…"))
        elif etype == "job_status":
            self.status = str(ev.get("payload") or "清理中…")
        elif etype == "agent_status":
            payload = ev.get("payload")
            if isinstance(payload, dict):
                self.live_agent_status = dict(payload)
                phase = str(payload.get("phase") or "running")
                counters = payload.get("counters") \
                    if isinstance(payload.get("counters"), dict) else {}
                pending = payload.get("pending") \
                    if isinstance(payload.get("pending"), dict) else {}
                self._set_live_status(
                    f"{phase}：模型 {counters.get('model_rounds', 0)} 輪、"
                    f"工具 {counters.get('tool_calls', 0)} 次、"
                    f"待結算 {len(pending.get('calls') or [])} 項")
        elif etype == "image":
            if self.pending:
                self.pending["images"].append(ev["payload"])
                self._add_part("img", ev["payload"])
        elif etype == "image_preview":
            payload = ev.get("payload")
            if self.pending and isinstance(payload, dict) and payload.get("image"):
                # 暫態預覽只更新同一格；不加入 parts/images，避免 assistant_done
                # 時被誤存成最終附件。
                self.pending["preview"] = dict(payload)
        elif etype == "assistant_done":
            # conv 內已有這則 assistant 訊息（engine 於 done 前寫入），清掉串流緩衝
            self._promote_thinking_keys()
            self.pending = None
            self.live_agent_status = {}
            self.status = "" if ev.get("ok") else f"⚠ {ev.get('error') or '失敗'}"
        self._touch()

    def _add_part(self, kind: str, value: str) -> None:
        """把事件按發生順序記進 pending，渲染層才畫得出交錯的時間軸。"""
        parts = self.pending.setdefault("parts", [])
        if kind == "text" and parts and parts[-1]["t"] == "text":
            parts[-1]["v"] += value
            return
        parts.append({"t": kind, "v": value})

    @staticmethod
    def _backend_label(b: str) -> str:
        return {"claude": "Claude", "codex": "Codex",
                "qwen": "Qwen"}.get(b, b)

    def stop(self) -> None:
        if self.busy:
            if self._image_job_ids:
                manager = imagejobs.control_manager()
                running = next((job_id for job_id in reversed(self._image_job_owned)
                                if (manager.get(job_id) is not None and
                                    manager.get(job_id).state in {
                                        imagejobs.RUNNING, imagejobs.STOPPING,
                                        imagejobs.CLEANUP_FAILED})), "")
                if running:
                    manager.cancel(running)
                    self.status = f"圖片 {running} 停止並清理中…"
                    self.notices.append(f"已要求停止圖片工作 {running}")
                else:
                    self.notices.append("圖片工作仍在排隊；請用 /cancel <job-id> 取消指定工作")
                self._touch()
                return
            self.control.stop()
            # 正在等使用者回答時也要醒過來，不然要一直卡到逾時才停得掉
            with self._ask_lock:
                if self._ask:
                    self._ask["event"].set()
            self.status = "停止中…"
            self.notices.append("已要求停止")
            self._touch()

    def request_quit(self) -> None:
        if self.closing:
            return
        self.closing = True
        if not self.busy and (self.jobs is None or not self.jobs.list(
                self.jobs.owner(self.conv.id), active_only=True)):
            self.should_quit = True
            self._touch()
            return
        self.stop()
        from ..jobs.shutdown import drain_shutdown
        def waiting():
            self.status = "結束中：等待資源清理；仍可用 /jobs、/cancel 查詢與操作"
            self._touch()
        def finish():
            drain_shutdown(self.jobs, on_wait=waiting)
            self.should_quit = True
            self._touch()
        threading.Thread(target=finish, name="ccb-tui-shutdown", daemon=True).start()

    # ------------------------------------------------------------ 模型 / 權限選單

    def model_choices(self) -> list[dict]:
        """彈出選單用：auto ＋ 各後端各模型的可選清單。"""
        out = [{"mode": "auto", "model": "", "label": "自動路由"}]
        for backend in BACKENDS:
            label_b = self._backend_label(backend)
            if backend == "qwen":
                # Qwen 的「模型」就是權重版本——在這裡選就等於切版本，不必再
                # 跑一趟設定浮層。目前選用的標 ●，還沒下載的標出來免得選了才
                # 發現起不來。
                cfg = self.project.config
                current = backends._model_variant(cfg)
                for variant, path_key in backends.MODEL_VARIANTS.items():
                    name, size = backends.VARIANT_DISPLAY[variant]
                    path = Path(str(cfg.get(path_key) or "")).expanduser()
                    mark = "● " if variant == current else "  "
                    missing = "" if path.is_dir() else "，尚未下載"
                    out.append({"mode": backend, "model": variant,
                                "label": f"{mark}{label_b} · {name}"
                                         f"（{size}{missing}）"})
                continue
            out.append({"mode": backend, "model": "",
                        "label": f"{label_b} · 預設"})
            for m in self.capabilities()["models"].get(backend, []):
                out.append({"mode": backend, "model": m,
                            "label": f"{label_b} · {m}"})
        return out

    def apply_choice(self, mode: str, model: str) -> None:
        if mode not in _MODES:
            return
        # Qwen 那幾項的 model 欄位是權重版本，不是模型名稱：選了就直接寫設定
        # （連帶套用該版本的上下文上限），而不是把版本名塞進 self.model。
        if mode == "qwen" and model in backends.MODEL_VARIANTS:
            if not self._write_setting("qwen_model_variant", model):
                return
            self.notices.append("下次跟 Qwen 說話時會用新的權重重啟本機模型服務")
            model = ""
        self.mode = mode
        self.model = model
        self._remember_ui()
        # Qwen 的 self.model 是空的（版本寫在設定裡），但切換訊息還是要講出
        # 實際會載入哪一顆——四個版本從 21 GB 到 98 GB，差別很大。
        shown = (backends.variant_model_name(self.project.config)
                 if mode == "qwen" else model)
        self.notices.append(f"已切換：{self._mode_label()}"
                            + (f" · {shown}" if shown else ""))
        self._touch()

    def _remember_ui(self) -> None:
        """把目前的後端／模型寫進對話檔，重開 ccb 才不會悄悄退回 auto。"""
        self.conv.remember_ui(self.mode, self.model)
        try:
            self.conv.save()
        except OSError:
            pass

    def _auto_can_reach_qwen(self) -> bool:
        routes = self.project.config.get("routes") or {}
        return any(isinstance(r, dict) and r.get("backend") == "qwen"
                   for r in routes.values())

    def cycle_permission(self) -> None:
        i = (_PERMISSIONS.index(self.permission) + 1) % len(_PERMISSIONS)
        self.permission = _PERMISSIONS[i]
        self.notices.append(f"Claude 權限：{self.permission}")
        self._touch()

    def cycle_sandbox(self) -> None:
        i = (_SANDBOXES.index(self.sandbox) + 1) % len(_SANDBOXES)
        self.sandbox = _SANDBOXES[i]
        self.notices.append(f"Codex 沙箱：{self.sandbox}")
        self._touch()

    # ------------------------------------------------------------ Skill

    def skill_choices(self) -> list[dict]:
        """目前模式（後端）可用的內建 skill；auto 模式回空清單。"""
        if self.mode not in BACKENDS:
            return []
        return skills_mod.list_skills(self.mode, self.project.root)

    def skill_prefix(self, name: str) -> str:
        return skills_mod.skill_prefix(name)

    # ------------------------------------------------------------ 對話清單

    def new_conversation(self) -> bool:
        if self.busy:
            self.notices.append("回覆進行中，請先 /stop 或等它完成")
            self._touch()
            return False
        self.conv = Conversation.new(self.chat_dir)
        self.pending = None
        self._remember_ui()          # 新對話沿用目前的後端，不要退回 auto
        self.notices.append(f"已開新對話（{self._mode_label()}）")
        self._touch()
        return True

    def list_conversations(self) -> list[dict]:
        return Conversation.list_all(self.chat_dir)

    def select_conversation(self, cid: str) -> bool:
        if self.busy:
            self.notices.append("回覆進行中，請先 /stop 或等它完成")
            self._touch()
            return False
        if cid == self.conv.id:
            return True
        conv = Conversation.load(self.chat_dir, cid)
        if conv is None:
            self.notices.append("找不到該對話")
            self._touch()
            return False
        self.conv = conv
        self.pending = None
        self.mode, self.model = conv.recall_ui(default_mode=self.mode)
        self._touch()
        return True

    def delete_conversation(self, cid: str) -> None:
        if self.busy:
            self.notices.append("回覆進行中，無法刪除")
            self._touch()
            return
        conv = Conversation.load(self.chat_dir, cid)
        if conv:
            conv.delete()
            if conv.id == self.conv.id:
                self.conv = self._load_latest_or_new()
                self.mode, self.model = self.conv.recall_ui(default_mode=self.mode)
                self.pending = None
        self._touch()

    # ------------------------------------------------------------ 給檢視層

    def image_abspath(self, rel: str):
        """把訊息裡的相對圖路徑轉成絕對路徑（檢視層要開圖時用）。"""
        return self.images_dir / rel

    def snapshot(self) -> dict:
        pending = self.pending          # 一次讀取：避免與串流執行緒的 pending=None 競態
        """檢視層渲染所需的完整狀態（唯讀複本語意）。"""
        image_preview = next(
            (dict(self._image_previews[job_id])
             for job_id in reversed(self._image_job_owned)
             if job_id in self._image_job_ids and job_id in self._image_previews),
            None)
        jobs = (self.jobs.list(self.jobs.owner(self.conv.id), active_only=True)
                if self.jobs else [])
        cleanup_pending = next((row for row in jobs if row.state == "cleanup_failed"), None)
        return {
            "mode": self.mode,
            "model": self.model,
            "permission": self.permission,
            "sandbox": self.sandbox,
            "effort": self.status_effort(),
            "model_profile": (self.control.model_profile.reference()
                              if self.busy and self.control.model_profile is not None else None),
            "capabilities_revision": self.capabilities()["revision"],
            "busy": self.busy,
            "status": (f"{cleanup_pending.kind} 清理未確認，仍保留容量"
                       if cleanup_pending else self.status),
            "jobs": [row.as_dict() for row in jobs],
            "title": self.conv.title or "（新對話）",
            # 使用者會在不同專案間切換（claude_codex、mlx-lm…），
            # 標題列只顯示對話標題的話，看不出自己現在在哪個資料夾動手。
            "project": self.project.root.name,
            "project_path": str(self.project.root),
            "conv_id": self.conv.id,
            "messages": list(self.conv.messages),
            "pending": dict(pending) if pending else None,
            "pending_user": self.pending_user,
            "image_preview": image_preview,
            "notices": list(self.notices),
            "session": dict(self.session),
            "elapsed": int(time.time() - self.started_at),
            "turn_elapsed": (int(time.time() - self.turn_started)
                             if (self.busy and self.turn_started) else 0),
            "progress_age": (int(time.time() - self.progress_updated_at)
                             if (self.busy and self.progress_updated_at) else 0),
            "rate_limit": dict(self.rate_limit),
            "qwen_permission": self.qwen_permission,
            "expand_thinking": self.expand_thinking,
            "expanded_thinking": set(self.expanded_thinking),
            "activity_windows": dict(self.activity_windows),
            "live_agent_status": dict(self.live_agent_status),
            "asking": self.pending_question is not None,
            # Repaint/typing must never wait for a first tokenizer load.  The
            # background warm-up replaces the labelled estimate on a later frame.
            "context": compact_mod.auto_compact_state(
                self.project, self.conv, blocking=False),
            "mouse": self.mouse_enabled,
        }

    def _promote_thinking_keys(self) -> None:
        """回覆結束時，把「進行中」那則點開的思考接到它在對話裡的新身分。

        進行中的區塊還沒有 ts，鍵是 `p#N`；寫進 conv 之後才有 ts。不接過去的話，
        使用者點開讀到一半的思考會在回覆完成的那一瞬間自己收起來。
        """
        moved = {k for k in self.expanded_thinking if k.startswith("p#")}
        if not moved or not self.conv.messages:
            self.expanded_thinking -= moved
            for key in moved:
                self.activity_windows.pop(key, None)
            return
        ts = self.conv.messages[-1].get("ts")
        self.expanded_thinking -= moved
        if isinstance(ts, (int, float)):
            promoted = {k: f"{ts:.6f}#{k[2:]}" for k in moved}
            self.expanded_thinking |= set(promoted.values())
            for old, new in promoted.items():
                if old in self.activity_windows:
                    self.activity_windows[new] = self.activity_windows.pop(old)

    def take_notices(self) -> list[str]:
        """取出並清空一次性提示（檢視層顯示後呼叫）。"""
        out = list(self.notices)
        self.notices.clear()
        return out
