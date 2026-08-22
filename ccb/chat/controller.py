"""TUI 的無介面核心（可獨立測試，不含任何 curses 程式碼）。

把「終端聊天」的狀態與行為集中在這裡：目前對話、模式（auto/claude/codex/qwen）、
模型、忙碌旗標、進行中回覆的串流緩衝、指令解析。curses 檢視層（tui.py）只負責
把 snapshot() 畫出來、把鍵盤輸入丟進 handle_input()。

與 ccb chat 共用 engine.run_turn，所以路由/交接/生圖行為完全一致。
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

from ..config import Project
from . import commands as commands_mod
from . import compact as compact_mod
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

# 循環順序刻意讓第一下往「更安全」走，不要一按就跳到 full-access
_QWEN_PERMISSIONS = ["workspace-write", "read-only", "full-access"]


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
        self.qwen_permission = cfg.get("qwen_permission", "workspace-write")
        # 滑鼠滾輪捕捉。預設關閉——開著的話終端機的左鍵被程式吃掉，
        # 使用者就無法框選複製，而「複製 AI 的回覆」是聊天工具的核心需求。
        self.mouse_enabled = bool(cfg.get("tui_mouse", False))
        self.view_requests: list[tuple[str, object]] = []
        self.busy = False
        self.busy_lock = threading.Lock()
        self.control = TurnControl()

        self.conv = self._load_latest_or_new()
        self.mode, self.model = self.conv.recall_ui(default_mode=self.mode)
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
        commands_mod.dispatch(self, line)
        self._touch()

    # ------------------------------------------------------ 給 commands.py 用

    def notify(self, text: str) -> None:
        self.notices.append(text)

    def notify_many(self, lines) -> None:
        self.notices.extend(lines)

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
        if mode == "auto" and not self._auto_can_reach_qwen():
            note += "（提醒：目前路由表不會選到 Qwen，用 /route 看）"
        self.notify(note)

    def set_model(self, model: str) -> None:
        self.model = model.strip()
        self._remember_ui()
        self.notify(f"模型設為「{self.model or '預設'}」"
                    + ("（auto 模式由路由決定，此設定僅在手動模式生效）"
                       if self.mode == "auto" else ""))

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

    def toggle_mouse(self) -> None:
        self.mouse_enabled = not self.mouse_enabled
        self.request_view("mouse", self.mouse_enabled)
        self.notify("滑鼠滾輪已開啟——此時無法用滑鼠框選，"
                    "要複製請用 /copy，或按住 Option/Fn/Shift 繞過"
                    if self.mouse_enabled else
                    "滑鼠滾輪已關閉——現在可以正常框選複製了（捲動用 PgUp/PgDn）")

    def tool_layer_lines(self) -> list[str]:
        from ..agent.sandbox import Workspace
        from ..agent.tools import TOOL_SPECS, available_tools
        cfg = self.project.config
        if not cfg.get("qwen_tools", True):
            return ["本機 Qwen 的工具層已關閉（config.json 的 qwen_tools=false）"]
        workspace = Workspace(self.project.root, permission=self.qwen_permission,
                              allow_network=bool(cfg.get("qwen_allow_network")))
        active = {spec.name for spec in available_tools(workspace)}
        lines = [
            f"Qwen 工具層：{self.qwen_permission}　"
            f"網路{'允許' if cfg.get('qwen_allow_network') else '禁止'}　"
            f"每回合最多 {cfg.get('qwen_max_iterations', 12)} 輪",
        ]
        for spec in TOOL_SPECS:
            mark = "✓" if spec.name in active else "✗"
            lines.append(f"  {mark} {spec.name:<12}"
                         f"{spec.description.split('。', 1)[0]}。")
        lines.append("用 /qperm 切換權限；細節見 ccb tools")
        return lines

    def status_lines(self) -> list[str]:
        from ..launcher import find_claude, find_codex
        cfg = self.project.config
        stats = compact_mod.context_stats(self.conv)
        return [
            f"專案：{self.project.root}",
            f"對話：{self.conv.title or '（新對話）'}"
            f"（{stats['messages']} 則、約 {stats['approx_tokens']:,} tokens）",
            f"目前後端：{self.mode_label()}"
            + (f" · {self.model}" if self.model else ""),
            f"claude 執行檔：{find_claude() or '（找不到）'}",
            f"codex 執行檔：{find_codex() or '（找不到）'}",
            f"Qwen 模型：{cfg.get('qwen_model_path')}",
            f"交接檔：{self.project.handoff_file}",
        ]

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

    def export_markdown(self, target: str = "") -> str | None:
        """把目前對話寫成 Markdown。回傳實際路徑。"""
        conv = self.conv
        lines = [f"# {conv.title or '（新對話）'}", "",
                 f"對話 id：`{conv.id}`　匯出於 "
                 f"{time.strftime('%Y-%m-%d %H:%M', time.localtime())}", ""]
        for msg in conv.messages:
            text = (msg.get("text") or "").rstrip()
            if msg["role"] == "user":
                lines += ["## 你", "", text, ""]
            elif msg["role"] == "summary":
                lines += [f"## ✻ 先前 {msg.get('covers', '?')} 則對話的摘要",
                          "", text, ""]
            else:
                who = self._backend_label(msg.get("backend", ""))
                model = f" · {msg['model']}" if msg.get("model") else ""
                lines += [f"## {who}{model}", ""]
                for act in (msg.get("activities") or []):
                    lines.append(f"> ⚙ {act}")
                if msg.get("activities"):
                    lines.append("")
                lines += [text, ""]
                for img in (msg.get("images") or []):
                    lines += [f"![{img}]({img})", ""]
        try:
            if target:
                path = Path(target).expanduser()
                if path.is_dir():
                    path = path / f"{conv.id}.md"
            else:
                directory = self.chat_dir / "export"
                directory.mkdir(parents=True, exist_ok=True)
                path = directory / f"{conv.id}.md"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("\n".join(lines), encoding="utf-8")
            return str(path)
        except OSError as exc:
            self.notify(f"匯出失敗：{exc}")
            return None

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
                instruction=instruction, stopped=lambda: self.control.stop_requested)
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
        with self.busy_lock:
            if self.busy:
                self.notify("上一件事還在處理中，請稍候或 /stop")
                return
            self.busy = True
            self.control = TurnControl()
        self.status = status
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
                              {"permission": self.permission,
                               "sandbox": self.sandbox,
                               "qwen_permission": self.qwen_permission},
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
            self._remember_ui()
            self.notices.append(f"已切換：{self._mode_label()}"
                                + (f" · {model}" if model else ""))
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
            "qwen_permission": self.qwen_permission,
            "mouse": self.mouse_enabled,
        }

    def take_notices(self) -> list[str]:
        """取出並清空一次性提示（檢視層顯示後呼叫）。"""
        out = list(self.notices)
        self.notices.clear()
        return out
