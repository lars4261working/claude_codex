"""TUI 的無介面核心（可獨立測試，不含任何 curses 程式碼）。

把「終端聊天」的狀態與行為集中在這裡：目前對話、模式（auto/claude/codex/qwen）、
模型、忙碌旗標、進行中回覆的串流緩衝、指令解析。curses 檢視層（tui.py）只負責
把 snapshot() 畫出來、把鍵盤輸入丟進 handle_input()。

與 ccb chat 共用 engine.run_turn，所以路由/交接/生圖行為完全一致。
"""

from __future__ import annotations

import threading
import time

from ..config import Project
from . import skills as skills_mod
from .conversation import BACKENDS, Conversation
from .engine import TurnControl, run_turn

_MODES = ("auto", *BACKENDS)   # auto / claude / codex / qwen

# 各後端的常用模型（給彈出選單；也可在對話中用 /model 打任意名稱）
_MODELS = {
    "claude": ["opus", "sonnet", "haiku"],
    "codex": ["gpt-5.6-sol", "gpt-5.6-luna", "gpt-5.6-codex", "gpt-5", "gpt-5-codex"],
    "qwen": ["Qwen3.8-27B"],
}
_PERMISSIONS = ["default", "acceptEdits", "bypassPermissions"]   # Claude
_SANDBOXES = ["read-only", "workspace-write", "danger-full-access"]  # Codex

_HELP = [
    "快捷鍵：Ctrl+P 模型選單 · Ctrl+K skill 選單 · Ctrl+L 對話清單",
    "        Shift+Enter 換行 · Ctrl+O 開最新圖 · Ctrl+C 停止/離開",
    "指令：",
    "  /auto /claude /codex /qwen  切換後端（qwen=本機 MLX）",
    "  /model <名稱>          設定模型（空白=預設）；/model 清除",
    "  /perm  /sandbox        切換 Claude 權限 / Codex 沙箱",
    "  /new /stop /help /quit 開新對話 / 停止 / 說明 / 離開",
]


class TuiController:
    """終端聊天狀態機。所有變更後呼叫 self._touch() 通知檢視層重繪。"""

    def __init__(self, project: Project, on_update=None):
        self.project = project
        self.chat_dir = project.shared_dir / "chat"
        self.images_dir = self.chat_dir / "images"
        self.on_update = on_update or (lambda: None)

        cfg = project.config
        self.mode = "auto"          # auto / claude / codex / qwen
        self.model = ""             # 手動模型覆寫（auto 模式忽略）
        self.permission = cfg.get("claude_permission", "acceptEdits")  # Claude 權限
        self.sandbox = cfg.get("codex_sandbox", "workspace-write")     # Codex 沙箱
        self.busy = False
        self.busy_lock = threading.Lock()
        self.control = TurnControl()

        self.conv = self._load_latest_or_new()
        self.pending = None         # 進行中回覆：{backend,model,text,activities,images,route}
        self.pending_user = None    # 送出後、conv 尚未寫入前的即時回聲
        self.status = ""            # 暫時狀態列（分類中/回覆中/錯誤）
        self.notices: list[str] = []  # 給使用者的一次性提示（/help 等）
        self.should_quit = False
        # 本次工作階段統計（底部狀態列用）
        self.started_at = time.time()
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

    # ------------------------------------------------------------ 輸入處理

    def handle_input(self, line: str) -> None:
        """一行輸入：斜線指令或送出訊息。"""
        line = line.strip()
        if not line:
            return
        if line.startswith("/"):
            self._handle_command(line)
        else:
            self.submit(line)

    def _handle_command(self, line: str) -> None:
        parts = line.split(maxsplit=1)
        cmd = parts[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""

        if cmd in ("/auto", "/claude", "/codex", "/qwen"):
            self.mode = cmd[1:]
            self.notices.append(f"已切換到「{self._mode_label()}」模式")
        elif cmd == "/model":
            self.model = arg
            self.notices.append(f"模型設為「{arg or '預設'}」"
                                + ("（auto 模式由路由決定，此設定僅在手動模式生效）"
                                   if self.mode == "auto" else ""))
        elif cmd == "/new":
            self.new_conversation()
            return
        elif cmd == "/perm":
            self.cycle_permission()
            return
        elif cmd == "/sandbox":
            self.cycle_sandbox()
            return
        elif cmd == "/stop":
            self.stop()
        elif cmd == "/help":
            self.notices.extend(_HELP)
        elif cmd in ("/quit", "/exit", "/q"):
            self.should_quit = True
        else:
            self.notices.append(f"未知指令：{cmd}（/help 看說明）")
        self._touch()

    def _mode_label(self) -> str:
        return {"auto": "自動", "claude": "Claude", "codex": "Codex",
                "qwen": "Qwen（本機）"}[self.mode]

    def help_lines(self) -> list[str]:
        return list(_HELP)

    # ------------------------------------------------------------ 送訊息

    def submit(self, text: str) -> bool:
        with self.busy_lock:
            if self.busy:
                self.notices.append("上一則還在處理中，請稍候或 /stop")
                self._touch()
                return False
            self.busy = True
            self.control = TurnControl()
        self.pending_user = text
        self.status = "送出中…"
        self._touch()
        threading.Thread(target=self._process, args=(text,), daemon=True).start()
        return True

    def _process(self, text: str) -> None:
        conv = self.conv
        try:
            result = run_turn(self.project, conv, self.images_dir,
                              self.mode, self.model, text,
                              {"permission": self.permission, "sandbox": self.sandbox},
                              self._emit, self.control)
            self._accumulate_usage(result)
        except Exception as exc:
            self.status = f"錯誤：{exc}"
            self.pending = None
        finally:
            self.pending_user = None
            self.busy = False
            self._touch()

    def _accumulate_usage(self, result) -> None:
        u = (result or {}).get("usage") or {}
        self.session["turns"] += 1
        self.session["input"] += u.get("input", 0)
        self.session["output"] += u.get("output", 0)
        self.session["cost"] += u.get("cost", 0.0)
        if u.get("input"):
            self.session["last_input"] = u["input"]   # 約略等於目前 context 大小
        rl = (result or {}).get("rate_limit")
        if rl:
            self.rate_limit = rl

    def _emit(self, ev: dict) -> None:
        """engine 過程事件 → 更新串流緩衝與狀態列。"""
        etype = ev["type"]
        if etype == "user_message":
            pass  # conv.add_user 稍後會寫入；pending_user 已即時回聲
        elif etype == "routing":
            self.status = "判斷該用哪個 AI…"
        elif etype == "route":
            self.status = ""
            note = (f"自動路由 → {self._backend_label(ev['backend'])}"
                    + (f"·{ev['model']}" if ev.get("model") else "")
                    + f"（{ev.get('reason', '')}）")
            self.pending = {"backend": ev["backend"], "model": ev.get("model", ""),
                            "text": "", "activities": [], "images": [], "route": note}
        elif etype == "assistant_start":
            self.pending_user = None
            self.status = f"{self._backend_label(ev['backend'])} 回覆中…"
            if self.pending is None:
                self.pending = {"backend": ev["backend"], "model": ev.get("model", ""),
                                "text": "", "activities": [], "images": [], "route": None}
            else:
                self.pending["backend"] = ev["backend"]
                self.pending["model"] = ev.get("model", "")
        elif etype == "delta":
            if self.pending:
                self.pending["text"] += ev["payload"]
        elif etype == "activity":
            if self.pending:
                self.pending["activities"].append(ev["payload"])
        elif etype == "image":
            if self.pending:
                self.pending["images"].append(ev["payload"])
        elif etype == "assistant_done":
            # conv 內已有這則 assistant 訊息（engine 於 done 前寫入），清掉串流緩衝
            self.pending = None
            self.status = "" if ev.get("ok") else f"⚠ {ev.get('error') or '失敗'}"
        self._touch()

    @staticmethod
    def _backend_label(b: str) -> str:
        return {"claude": "Claude", "codex": "Codex",
                "qwen": "Qwen"}.get(b, b)

    def stop(self) -> None:
        if self.busy:
            self.control.stop()
            self.status = "停止中…"
            self.notices.append("已要求停止")
            self._touch()

    # ------------------------------------------------------------ 模型 / 權限選單

    def model_choices(self) -> list[dict]:
        """彈出選單用：auto ＋ 各後端各模型的可選清單。"""
        out = [{"mode": "auto", "model": "", "label": "自動路由"}]
        for backend in BACKENDS:
            label_b = self._backend_label(backend)
            out.append({"mode": backend, "model": "",
                        "label": f"{label_b} · 預設"})
            for m in _MODELS.get(backend, []):
                out.append({"mode": backend, "model": m,
                            "label": f"{label_b} · {m}"})
        return out

    def apply_choice(self, mode: str, model: str) -> None:
        if mode in _MODES:
            self.mode = mode
            self.model = model
            self.notices.append(f"已切換：{self._mode_label()}"
                                + (f" · {model}" if model else ""))
            self._touch()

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
        self.notices.append("已開新對話")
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
                self.pending = None
        self._touch()

    # ------------------------------------------------------------ 給檢視層

    def image_abspath(self, rel: str):
        """把訊息裡的相對圖路徑轉成絕對路徑（檢視層要開圖時用）。"""
        return self.images_dir / rel

    def snapshot(self) -> dict:
        pending = self.pending          # 一次讀取：避免與串流執行緒的 pending=None 競態
        """檢視層渲染所需的完整狀態（唯讀複本語意）。"""
        return {
            "mode": self.mode,
            "model": self.model,
            "permission": self.permission,
            "sandbox": self.sandbox,
            "busy": self.busy,
            "status": self.status,
            "title": self.conv.title or "（新對話）",
            "conv_id": self.conv.id,
            "messages": list(self.conv.messages),
            "pending": dict(pending) if pending else None,
            "pending_user": self.pending_user,
            "notices": list(self.notices),
            "session": dict(self.session),
            "elapsed": int(time.time() - self.started_at),
            "rate_limit": dict(self.rate_limit),
        }

    def take_notices(self) -> list[str]:
        """取出並清空一次性提示（檢視層顯示後呼叫）。"""
        out = list(self.notices)
        self.notices.clear()
        return out
