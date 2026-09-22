"""ccb chat 的本機伺服器：HTTP API + SSE 即時推送。

只綁 127.0.0.1（不對外），只用標準函式庫。

API：
    GET  /                靜態頁（static/index.html）
    GET  /api/state       對話清單 + 目前對話 + 忙碌狀態 + 預設模型
    GET  /api/events      SSE 事件流（delta / activity / assistant_done…）
    GET  /api/settings    設定面板需要的完整狀態
    GET  /api/image/jobs  這個行程的圖片工作快照
    GET  /api/image/jobs/<id>/preview?v=<revision> 目前逐步預覽
    POST /api/settings    套用設定變更（只接受白名單內的 key）
    POST /api/send        {text, backend, model, permission, sandbox}
    POST /api/image/jobs  {prompt} 排入圖片工作
    POST /api/image/jobs/<id>/cancel  取消指定圖片工作
    POST /api/stop        停止進行中的回覆
    POST /api/new         開新對話
    POST /api/select      {id} 切換對話
    POST /api/delete      {id} 刪除對話

一次只處理一則訊息（busy 旗標）；回覆在背景執行緒跑，
過程事件透過 SSE 廣播給所有分頁。
"""

from __future__ import annotations

from ..model_profiles import capability_catalog, project_config, mode_for
from .. import image_bounds
from ..config import EFFORT_SETTINGS

import json
import queue
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .. import imagegen, imagejobs
from ..config import (
    CLAUDE_EFFORTS,
    CODEX_EFFORTS,
    QWEN_EFFORTS,
    Project,
    effort_options,
    effort_value,
    variant_change_notes,
    variant_settings,
)
from ..util import info, ok
from . import backends
from .conversation import BACKENDS, Conversation
from .engine import TurnControl, resolve_image, run_turn, store_image
from ..jobs.runtime import runtime_for

_STATIC_DIR = Path(__file__).resolve().parent / "static"
_PREVIEW_MAX_BYTES = 32 * 1024 * 1024
_PNG_HEADER = b"\x89PNG\r\n\x1a\n"
_PNG_END = b"\x00\x00\x00\x00IEND\xaeB\x60\x82"


class ChatServer:
    """狀態中樞：目前對話、忙碌旗標、SSE 訂閱者。"""

    def __init__(self, project: Project):
        self.project = project
        self.jobs = runtime_for(project)
        self.closing = False
        self.chat_dir = project.shared_dir / "chat"
        self.images_dir = self.chat_dir / "images"   # 對話內顯示的圖存這裡
        self.busy = False
        self.busy_lock = threading.Lock()
        self.control = TurnControl(self.jobs)  # 本回合的停止控制（供 /api/stop）
        self.subscribers: list[queue.Queue] = []
        self.sub_lock = threading.Lock()
        self.conv = self._load_latest_or_new()
        self._image_job_ids: set[str] = set()
        self._image_job_owned: list[str] = []
        # terminal callbacks may arrive from the worker and a queued-cancel
        # caller concurrently; serialize Conversation snapshot/save/rollback.
        self._image_finalize_lock = threading.Lock()

    # ------------------------------------------------------------ 對話管理

    def _load_latest_or_new(self) -> Conversation:
        items = Conversation.list_all(self.chat_dir)
        if items:
            conv = Conversation.load(self.chat_dir, items[0]["id"])
            if conv:
                return conv
        return Conversation.new(self.chat_dir)

    def state(self) -> dict:
        cfg = self.project.config
        return {
            "project": self.project.root.name,
            "conversations": Conversation.list_all(self.chat_dir),
            "current": self.conv.to_dict(),
            "busy": self.busy,
            "capabilities": self.capabilities(),
            "model_profile": (self.control.model_profile.reference()
                              if self.busy and self.control.model_profile is not None else None),
            "default_models": {
                "claude": cfg.get("claude_model") or "",
                "codex": cfg.get("codex_model") or "",
                "qwen": backends.variant_model_name(cfg),
            },
            "default_permission": cfg.get("claude_permission", "acceptEdits"),
            "default_sandbox": cfg.get("codex_sandbox", "workspace-write"),
            # 輸入列的 🧠 下拉要在開頁時就顯示目前值（強度沒有「單次覆寫」，
            # 改它等於改設定，所以這裡給的是目前設定而不是預設候選）
            "default_effort": {"claude": effort_value(cfg, "claude"),
                               "codex": effort_value(cfg, "codex"),
                               "qwen": effort_value(cfg, "qwen")},
            "qwen_thinking": bool(cfg.get("qwen_enable_thinking")),
            "routes": cfg.get("routes") or {},   # 給 UI 顯示「自動」模式的規則
            "image_jobs": self.image_jobs(),
            "jobs": self.job_snapshot(),
        }

    def job_snapshot(self, cursor=None) -> dict:
        if self.jobs is None:
            return {"schema_version": 1, "mode": "legacy", "snapshot": [],
                    "events": [], "cursor": None, "reset_required": False}
        owner = self.jobs.owner(self.conv.id)
        result = self.jobs.subscribe(owner, cursor)
        result["mode"] = self.jobs.mode
        result["historical"] = [row for row in self.jobs.history
                                if row.get("owner", {}).get("conversation") == self.conv.id]
        result["rejected_journals"] = self.jobs.rejected_journals
        return result

    def cancel_job(self, job_id: str) -> bool:
        return bool(self.jobs and self.jobs.cancel(self.jobs.owner(self.conv.id), job_id))

    # ------------------------------------------------------------ SSE

    # ------------------------------------------------------------ 設定

    # 網頁只允許改這些 key，而且每個都要通過驗證。
    # 不做成「把 body 直接寫進 config.json」是因為那等於讓瀏覽器任意改設定，
    # 包括 qwen_python 這種會被拿去執行的路徑。
    _ENUMS = {
        "route_bias": ("balanced", "local", "quality", "fast"),
        "router_backend": ("claude", "qwen", "keyword"),
        "qwen_model_variant": ("original", "mlx_8bit", "mlx_6bit", "flash_next",
                               "flash_next_reap"),
        "qwen_permission": ("read-only", "workspace-write", "full-access"),
        "claude_permission": ("default", "acceptEdits", "bypassPermissions"),
        "codex_sandbox": ("read-only", "workspace-write", "danger-full-access"),
        "qwen_reasoning_effort": QWEN_EFFORTS,
        "claude_effort": CLAUDE_EFFORTS,
        "codex_effort": CODEX_EFFORTS,
    }
    _BOOLS = ("qwen_tools", "qwen_writable_workers", "qwen_mcp_enabled",
              "qwen_allow_network", "qwen_web_access",
              "qwen_project_memory",
              "qwen_enable_thinking", "qwen_show_thinking", "auto_compact",
              "image_preview_enabled")

    def capabilities(self, selections=None) -> dict:
        if selections is None:
            ui = self.conv.ui or {}
            selections = ({ui["mode"]:ui.get("model") or None}
                          if ui.get("mode") in EFFORT_SETTINGS else {})
        return capability_catalog(project_config(self.project), selections)

    def settings(self, selections=None) -> dict:
        """給設定面板的完整狀態。"""
        from .. import prompts
        cfg = self.project.config
        profiles = [{"name": p["name"], "title": p["title"], "builtin": False}
                    for p in prompts.list_profiles(self.project)]
        known = {p["name"] for p in profiles}
        profiles += [{"name": b["name"], "title": b["title"], "builtin": True}
                     for b in prompts.list_builtins() if b["name"] not in known]
        routes = {}
        for name, route in (cfg.get("routes") or {}).items():
            if isinstance(route, dict):
                routes[name] = {"backend": route.get("backend", "claude"),
                                "model": route.get("model", ""),
                                "description": route.get("description", "")}
        data = {"prompt_profile": prompts.active_name(self.project),
                "profiles": profiles, "routes": routes,
                "router_model": cfg.get("router_model", "haiku"),
                "qwen_max_iterations": cfg.get("qwen_max_iterations", 12),
                "qwen_context_chars": cfg.get("qwen_context_chars", 80000),
                "qwen_history_tokens": cfg.get("qwen_history_tokens", 0),
                "qwen_image_max_edge": cfg.get("qwen_image_max_edge", 1536),
                "qwen_skills": cfg.get("qwen_skills", False),
                "qwen_context_tokens": cfg.get("qwen_context_tokens", 0),
                "auto_compact": cfg.get("auto_compact", True),
                "context_window_tokens": cfg.get("context_window_tokens", 120000)}
        for key in list(self._ENUMS) + list(self._BOOLS):
            data[key] = cfg.get(key)
        data["capabilities"] = self.capabilities(selections)
        data["qwen_model_variants"] = {}
        for variant, key in backends.MODEL_VARIANTS.items():
            path = Path(str(cfg.get(key) or "")).expanduser()
            data["qwen_model_variants"][variant] = {
                "available": path.is_dir(),
                "path": str(path),
            }
        return data

    def update_settings(self, patch: dict, selections=None) -> tuple[bool, str]:
        """套用設定變更。回傳 (成功, 訊息)。"""
        from .. import prompts
        from ..initproj import apply_prompt_profile

        clean: dict = {}
        for key, value in (patch or {}).items():
            if key in self._ENUMS:
                if value not in self._ENUMS[key]:
                    allowed = "、".join(x or "空字串（不指定）"
                                       for x in self._ENUMS[key])
                    return False, f"{key} 只能是：{allowed}"
                clean[key] = value
            elif key in self._BOOLS:
                if not isinstance(value, bool):
                    return False, f"{key} 必須是 JSON boolean（true 或 false）"
                clean[key] = value
            elif key == "qwen_max_iterations":
                try:
                    clean[key] = max(1, min(40, int(value)))
                except (TypeError, ValueError):
                    return False, "qwen_max_iterations 必須是整數"
            elif key == "context_window_tokens":
                try:
                    clean[key] = max(4_000, min(1_000_000, int(value)))
                except (TypeError, ValueError):
                    return False, "context_window_tokens 必須是整數"
            elif key == "qwen_context_chars":
                try:
                    clean[key] = max(8_000, min(400_000, int(value)))
                except (TypeError, ValueError):
                    return False, "qwen_context_chars 必須是整數"
            elif key == "qwen_skills":
                clean[key] = bool(value)
            elif key == "qwen_image_max_edge":
                try:
                    clean[key] = image_bounds.clamp_edge(int(value))
                except (TypeError, ValueError):
                    return False, "qwen_image_max_edge 必須是整數"
            elif key in ("qwen_history_tokens", "qwen_context_tokens"):
                # 0 是合法值，代表「這個上限沒開，沿用對應的字元上限」。
                try:
                    clean[key] = max(0, min(400_000, int(value)))
                except (TypeError, ValueError):
                    return False, f"{key} 必須是整數"
            elif key == "prompt_profile":
                name = str(value or "").strip()
                if name:
                    try:
                        prompts.read_profile(self.project, name)
                    except prompts.PromptError as exc:
                        return False, str(exc)
                clean[key] = name
            else:
                return False, f"不允許從網頁修改 {key}"
        if not clean:
            return False, "沒有可套用的設定"

        # 大到會 Metal OOM 的權重版本，切過去時一併套用它的上下文預算。這裡刻意
        # 覆蓋使用者同一次送來的 context_window_tokens——切到那顆模型而不收緊，
        # 結果是 server 直接掛掉，不是這一回合失敗而已。
        #
        # **只在這次請求真的換了版本時才動**：variant_settings() 回的是完整聯集，
        # 沒有這個判斷的話，任何一次「只改 prompt_profile」的請求都會順手把每一項
        # 預算重設成預設值。
        if "qwen_model_variant" in clean:
            clean.update(variant_settings(clean["qwen_model_variant"]))

        candidate = {**project_config(self.project), **clean}
        if mode_for(candidate) == "enforce":
            catalog = capability_catalog(candidate, selections)
            for backend, (key, _, _) in EFFORT_SETTINGS.items():
                if key in clean:
                    entry = catalog["backends"][backend]
                    allowed = [item["value"] for item in entry["effort"]["options"]]
                    if clean[key] not in allowed:
                        return False, f"{backend} 所選模型不支援此 effort；請從能力選單選擇"
        try:
            self.project.update_config(clean)
        except OSError as exc:
            return False, f"寫入設定失敗：{exc}"
        note = "已套用"
        if "prompt_profile" in clean:
            try:
                apply_prompt_profile(self.project, quiet=True)
            except OSError:
                pass
            note = ("已切換取向——Qwen 下一則就生效，"
                    "Claude／Codex 要等它們開新 session 才讀得到")
        elif "qwen_model_variant" in clean:
            note = "已切換 Qwen 權重；下次使用 Qwen 時會重啟本機模型服務"
            note += "。" + "。".join(
                variant_change_notes(clean["qwen_model_variant"]))
        return True, note

    def broadcast(self, event: dict) -> None:
        payload = json.dumps(event, ensure_ascii=False)
        with self.sub_lock:
            for q in list(self.subscribers):
                try:
                    q.put_nowait(payload)
                except queue.Full:          # 消費端卡死：踢掉，避免記憶體無限成長
                    self.subscribers.remove(q)

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=512)
        with self.sub_lock:
            self.subscribers.append(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self.sub_lock:
            if q in self.subscribers:
                self.subscribers.remove(q)

    # ------------------------------------------------------------ 送訊息

    def send(self, text: str, backend: str, model: str, options: dict) -> tuple[bool, str]:
        # 思考強度不從瀏覽器帶：設定面板已經寫進 config.json，在這裡補上伺服器
        # 端的值，多分頁才不會各自送出自己畫面上的舊選擇。
        if self.closing:
            return False, "程式正在清理，暫停接受新工作"
        options = {**(options or {}), **effort_options(self.project.config)}
        with self.busy_lock:
            if self.busy:
                return False, "上一則訊息還在處理中"
            self.busy = True
            self.control = TurnControl(self.jobs)  # 讓 stop 隨時可觸及本回合
        try:
            # 記住這個對話用的後端／模型：重開瀏覽器或切回這個對話時要恢復，
            # 否則會悄悄退回 auto，而預設路由表不會選到 Qwen。
            self.conv.remember_ui(backend, model)
            self.conv.save()
            threading.Thread(target=self._process, daemon=True,
                             args=(text, backend, model, options)).start()
        except Exception:
            self.busy = False   # 執行緒沒起來就得放掉 busy，否則永久卡死
            raise
        return True, ""

    # ------------------------------------------------------------ 圖片工作

    def image_jobs(self) -> list[dict]:
        manager = imagejobs.control_manager()
        rows = [manager.get(job_id) for job_id in reversed(self._image_job_owned)]
        return [row.as_dict() for row in rows if row is not None and
                (self.jobs is None or self.jobs.get(self.jobs.owner(self.conv.id), row.id))]

    def image_preview_path(self, job_id: str, revision: int) -> Path | None:
        """Resolve an owned current preview without accepting a filesystem path."""
        if job_id not in self._image_job_owned or revision < 1:
            return None
        if self.jobs is not None and self.jobs.get(self.jobs.owner(self.conv.id), job_id) is None:
            return None
        snapshot = imagejobs.control_manager().get(job_id)
        if (snapshot is None or snapshot.preview_seq != revision
                or not snapshot.preview_path):
            return None
        try:
            path = Path(snapshot.preview_path).expanduser().resolve()
            preview_root = (
                Path(str(self.project.config.get("image_root") or "")).expanduser()
                / "output" / ".ccb-previews"
            ).resolve()
            path.relative_to(preview_root)
            stat = path.stat()
        except (OSError, RuntimeError, TypeError, ValueError):
            return None
        if (not path.is_file() or path.suffix.lower() != ".png"
                or stat.st_size < 1 or stat.st_size > _PREVIEW_MAX_BYTES):
            return None
        return path

    def submit_image(self, prompt: str) -> tuple[dict | None, str]:
        if self.closing:
            return None, "程式正在清理，暫停接受新工作"
        prompt = str(prompt or "").strip()
        if not prompt:
            return None, "prompt 不可為空"
        with self.busy_lock:
            if self.busy and not self._image_job_ids:
                return None, "上一則訊息還在處理中"
            self.busy = True

        cfg = self.project.config
        conv = self.conv
        activities: list[str] = []
        finalized = threading.Event()

        def say(value: str) -> None:
            activities.append(str(value))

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
            if snapshot.state not in imagejobs.TERMINAL_STATES:
                self._image_job_ids.add(snapshot.id)
            self.broadcast({"type": "image_job", "job": snapshot.as_dict(),
                            "conv": conv.id})
            if snapshot.state in imagejobs.TERMINAL_STATES \
                    and not finalized.is_set():
                finalized.set()
                self._finalize_image_job(conv, prompt, activities, snapshot)

        try:
            snapshot = imagejobs.default_manager().submit(
                mode="generate", prompt=prompt, source_count=0,
                runner=runner, on_update=updated, job_manager=self.jobs,
                job_owner=(self.jobs.owner(conv.id, "turn-" + uuid.uuid4().hex[:16])
                           if self.jobs else None))
        except Exception as exc:  # noqa: BLE001 — scheduler boundary
            with self.busy_lock:
                self.busy = bool(self._image_job_ids)
            return None, f"建立圖片工作失敗：{exc}"
        return snapshot.as_dict(), ""

    def _finalize_image_job(self, conv: Conversation, prompt: str,
                            activities: list[str],
                            snapshot: imagejobs.ImageJobSnapshot) -> None:
        acts = list(activities)
        parts = [{"t": "act", "v": item} for item in acts]
        rel = None
        self._image_finalize_lock.acquire()
        original_count = len(conv.messages)
        original_title = conv.title
        original_updated = conv.updated
        persistence_error = ""
        try:
            conv.add_user(f"/image {prompt}")
            if snapshot.state == imagejobs.SUCCEEDED and snapshot.output \
                    and Path(snapshot.output).is_file():
                rel = store_image(self.images_dir, conv.id, snapshot.output)
                if rel:
                    parts.append({"t": "img", "v": rel})
                    conv.add_assistant(
                        "qwen", "Qwen-Image-2512", f"已生成：{prompt}", True,
                        activities=acts, images=[rel], parts=parts)
                else:
                    conv.add_assistant(
                        "qwen", "Qwen-Image-2512", "", False,
                        error=("圖片推論已完成，但無法複製到對話圖片目錄；"
                               f"原始輸出仍在 {snapshot.output}"),
                        activities=acts, parts=parts)
            else:
                conv.add_assistant(
                    "qwen", "Qwen-Image-2512", "", False,
                    error=snapshot.error or f"圖片工作 {snapshot.state}",
                    activities=acts, parts=parts)
            conv.save()
        except Exception as exc:  # noqa: BLE001 — terminal persistence boundary
            del conv.messages[original_count:]
            conv.title = original_title
            conv.updated = original_updated
            persistence_error = (f"圖片工作 {snapshot.id} 已結束，但終態無法保存：{exc}；"
                                 "忙碌狀態已解除")
        finally:
            self._image_finalize_lock.release()
            with self.busy_lock:
                self._image_job_ids.discard(snapshot.id)
                self.busy = bool(self._image_job_ids)

        if persistence_error:
            self.broadcast({"type": "image_job_error", "conv": conv.id,
                            "job": snapshot.as_dict(),
                            "error": persistence_error})
        else:
            self.broadcast({"type": "conv_changed", "conv": conv.id,
                            "image": rel, "job": snapshot.as_dict()})

    def cancel_image(self, job_id: str) -> tuple[bool, str]:
        job_id = str(job_id or "").strip()
        if not job_id or job_id not in self._image_job_owned:
            return False, "找不到圖片工作"
        if self.jobs is not None and self.jobs.get(self.jobs.owner(self.conv.id), job_id) is None:
            return False, "找不到圖片工作"
        if not imagejobs.control_manager().cancel(job_id):
            return False, "圖片工作已結束或正在取消"
        return True, ""

    def _process(self, text: str, backend_name: str, model: str, options: dict) -> None:
        conv = self.conv
        cid = conv.id

        def emit(ev: dict) -> None:
            # 收到 done 就先解鎖再廣播，讓前端收到時可立即再送（避免 409）
            if ev["type"] == "assistant_done":
                self.busy = False
            self.broadcast({**ev, "conv": cid})

        try:
            run_turn(self.project, conv, self.images_dir,
                     backend_name, model, text, options, emit, self.control)
        except Exception as exc:  # 任何意外都不能讓伺服器卡死在 busy
            self.busy = False
            err = f"內部錯誤：{exc}"
            # 把錯誤也寫進對話，避免只剩懸空的使用者訊息（重開後看得到）
            try:
                be = backend_name if backend_name in BACKENDS else "claude"
                conv.add_assistant(be, model or None, "", False, err)
                conv.save()
            except Exception:
                pass
            self.broadcast({"type": "assistant_done", "conv": cid,
                            "backend": backend_name, "model": model, "text": "",
                            "ok": False, "error": err,
                            "activities": [], "images": []})
        finally:
            self.busy = False

    def stop_current(self) -> None:
        manager = imagejobs.control_manager()
        running = next((job_id for job_id in reversed(self._image_job_owned)
                        if (manager.get(job_id) is not None and
                            manager.get(job_id).state in {
                                imagejobs.RUNNING, imagejobs.STOPPING,
                                imagejobs.CLEANUP_FAILED})), "")
        if running:
            manager.cancel(running)
            return
        self.control.stop()

    def image_path(self, rel: str) -> Path | None:
        """把 /api/image 的相對路徑解析成實際檔案；擋路徑穿越（委派 engine）。"""
        return resolve_image(self.images_dir, rel)


def serve(project: Project, port: int = 8765, open_browser: bool = True) -> None:
    """啟動伺服器（阻塞直到 Ctrl+C）。"""
    hub = ChatServer(project)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        # ---------- 工具 ----------
        def _is_bound_local_authority(self, value: str, *, origin: bool) -> bool:
            """只接受這個伺服器真正監聽埠的本機 authority。

            Host 沒有 scheme，Origin 則必須是純 HTTP origin；兩者都禁止
            userinfo、path/query/fragment 與伺裝成 localhost 的網域後綴。
            """
            if not value or value != value.strip():
                return False
            try:
                parsed = urlsplit(value if origin else f"//{value}")
                hostname = parsed.hostname
                port = parsed.port
                username = parsed.username
                password = parsed.password
            except (TypeError, ValueError):
                return False

            if username is not None or password is not None:
                return False
            if hostname not in ("127.0.0.1", "localhost", "::1"):
                return False
            if origin:
                if parsed.scheme.lower() != "http" or not parsed.netloc:
                    return False
            elif parsed.scheme or not parsed.netloc:
                return False
            if parsed.path or parsed.query or parsed.fragment:
                return False

            # HTTP authority 沒寫埠時只能代表預設 80；不可把
            # localhost:<其他埠> 視為這個 API 的合法來源。
            effective_port = 80 if port is None else port
            return effective_port == self.server.server_port

        def _origin_ok(self) -> bool:
            """擋 DNS rebinding / 惡意網頁跨站打本機 API。

            Host 必須是這個監聽埠的本機 authority；Origin 若存在
            也必須是同一監聽埠的本機 HTTP origin。
            """
            hosts = self.headers.get_all("Host") or []
            if len(hosts) != 1 or not self._is_bound_local_authority(
                    hosts[0], origin=False):
                return False
            origins = self.headers.get_all("Origin") or []
            if len(origins) > 1:
                return False
            if origins and not self._is_bound_local_authority(
                    origins[0], origin=True):
                return False
            return True

        def _json(self, data: dict, status: int = 200) -> None:
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_body(self) -> dict:
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:            # Content-Length 非整數
                return {}
            if length <= 0:
                return {}
            try:
                data = json.loads(self.rfile.read(length).decode("utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
                return {}
            return data if isinstance(data, dict) else {}   # 合法 JSON 但非物件 → 空

        def log_message(self, *args) -> None:  # 安靜；錯誤仍會丟例外
            pass

        # ---------- GET ----------
        def do_GET(self) -> None:
            if not self._origin_ok():
                return self._json({"error": "forbidden"}, 403)
            if self.path == "/" or self.path == "/index.html":
                body = (_STATIC_DIR / "index.html").read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/api/state":
                self._json(hub.state())
            elif urlsplit(self.path).path == "/api/settings":
                self._json(hub.settings(self._model_selection()))
            elif urlsplit(self.path).path == "/api/capabilities":
                self._json(hub.capabilities(self._model_selection()))
            elif urlsplit(self.path).path == "/api/jobs":
                raw = (parse_qs(urlsplit(self.path).query).get("cursor") or [""])[0]
                if len(raw) > 2048:
                    return self._json({"error": "invalid cursor"}, 400)
                try:
                    cursor = json.loads(raw) if raw and len(raw) <= 2048 else None
                except ValueError:
                    return self._json({"error": "invalid cursor"}, 400)
                self._json(hub.job_snapshot(cursor))
            elif self.path.startswith("/api/jobs/"):
                job_id = self.path[len("/api/jobs/"):]
                row = hub.jobs.get(hub.jobs.owner(hub.conv.id), job_id) if hub.jobs else None
                self._json({"schema_version": 1, "job": row.as_dict()} if row else
                           {"error": "not found"}, 200 if row else 404)
            elif self.path == "/api/image/jobs":
                self._json({"jobs": hub.image_jobs(), "busy": hub.busy})
            elif (urlsplit(self.path).path.startswith("/api/image/jobs/")
                  and urlsplit(self.path).path.endswith("/preview")):
                self._serve_image_preview()
            elif self.path == "/api/events":
                self._serve_sse()
            elif self.path.startswith("/api/image?"):
                self._serve_image()
            else:
                self._json({"error": "not found"}, 404)

        def _serve_image(self) -> None:
            from urllib.parse import parse_qs, urlparse
            rel = (parse_qs(urlparse(self.path).query).get("p") or [""])[0]
            path = hub.image_path(rel)
            if path is None:
                return self._json({"error": "not found"}, 404)
            ctype = {
                ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                ".webp": "image/webp", ".gif": "image/gif",
            }.get(path.suffix.lower(), "application/octet-stream")
            data = path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "max-age=86400")
            self.end_headers()
            self.wfile.write(data)

        def _serve_image_preview(self) -> None:
            parsed = urlsplit(self.path)
            prefix = "/api/image/jobs/"
            job_id = parsed.path[len(prefix):-len("/preview")].strip("/")
            query = parse_qs(parsed.query, keep_blank_values=True)
            if set(query) != {"v"}:
                return self._json({"error": "not found"}, 404)
            values = query.get("v") or []
            if len(values) != 1 or not values[0].isdigit():
                return self._json({"error": "not found"}, 404)
            path = hub.image_preview_path(job_id, int(values[0]))
            if path is None:
                return self._json({"error": "not found"}, 404)
            try:
                data = path.read_bytes()
            except OSError:
                return self._json({"error": "not found"}, 404)
            if (len(data) > _PREVIEW_MAX_BYTES
                    or not data.startswith(_PNG_HEADER)
                    or not data.endswith(_PNG_END)):
                return self._json({"error": "not found"}, 404)
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)

        def _serve_sse(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            q = hub.subscribe()
            raw_cursor = self.headers.get("Last-Event-ID", "")
            try:
                cursor = json.loads(raw_cursor) if raw_cursor and len(raw_cursor) <= 2048 else None
            except ValueError:
                cursor = {"invalid": True}
            last_heartbeat = time.monotonic()
            try:
                while True:
                    if hub.jobs is not None:
                        update = hub.job_snapshot(cursor)
                        if update["snapshot"] is not None:
                            events = [{"type": "job_snapshot", **update, "conv": hub.conv.id}]
                        else:
                            events = [{**event, "conv": hub.conv.id} for event in update["events"]]
                        cursor = update["cursor"]
                        for event in events:
                            event_cursor = ({**cursor, "sequence": event["sequence"]}
                                            if event["type"] == "job_event" else cursor)
                            identifier = json.dumps(event_cursor, separators=(",", ":"))
                            payload = json.dumps(event, ensure_ascii=False)
                            self.wfile.write(f"id: {identifier}\ndata: {payload}\n\n".encode())
                    try:
                        payload = q.get(timeout=.25 if hub.jobs else 15)
                        self.wfile.write(f"data: {payload}\n\n".encode("utf-8"))
                    except queue.Empty:
                        pass
                    if time.monotonic() - last_heartbeat >= 14:
                        self.wfile.write(b": ping\n\n")
                        if hub.jobs is not None:
                            beat = json.dumps({"type": "job_heartbeat", "schema_version": 1,
                                               "conv": hub.conv.id, "heartbeat_at": time.time()})
                            self.wfile.write(f"data: {beat}\n\n".encode())
                        last_heartbeat = time.monotonic()
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                hub.unsubscribe(q)

        # ---------- POST ----------
        def do_POST(self) -> None:
            if not self._origin_ok():
                return self._json({"error": "forbidden"}, 403)
            body = self._read_body()
            if self.path == "/api/send":
                self._handle_send(body)
            elif self.path.startswith("/api/jobs/") and self.path.endswith("/cancel"):
                job_id = self.path[len("/api/jobs/"):-len("/cancel")].strip("/")
                accepted = hub.cancel_job(job_id)
                self._json({"schema_version": 1, "accepted": accepted},
                           202 if accepted else 404)
            elif self.path.startswith("/api/jobs/") and self.path.endswith("/retry-cleanup"):
                job_id = self.path[len("/api/jobs/"):-len("/retry-cleanup")].strip("/")
                accepted = bool(hub.jobs and hub.jobs.retry_cleanup(hub.jobs.owner(hub.conv.id), job_id))
                self._json({"schema_version": 1, "accepted": accepted}, 202 if accepted else 404)
            elif self.path == "/api/image/jobs":
                snapshot, error = hub.submit_image(str(body.get("prompt", "")))
                if snapshot is None:
                    return self._json({"error": error}, 409 if hub.busy else 400)
                self._json({"ok": True, "job": snapshot}, 202)
            elif self.path.startswith("/api/image/jobs/") and self.path.endswith("/cancel"):
                job_id = self.path[len("/api/image/jobs/"):-len("/cancel")].strip("/")
                done, error = hub.cancel_image(job_id)
                self._json({"ok": done, **({"error": error} if error else {})},
                           202 if done else 404)
            elif urlsplit(self.path).path == "/api/settings":
                self._handle_settings(body)
            elif self.path == "/api/stop":
                hub.stop_current()
                self._json({"ok": True})
            elif self.path in ("/api/new", "/api/select", "/api/delete"):
                # 回覆進行中不可換/刪對話：worker 手上的 conv 物件會與
                # hub.conv 分裂，導致覆寫或已刪對話復活（審查發現 #4/#5）
                if hub.busy:
                    return self._json({"error": "回覆進行中，請先停止或等它完成"}, 409)
                self._handle_conv_ops(body)
            else:
                self._json({"error": "not found"}, 404)

        def _handle_conv_ops(self, body: dict) -> None:
            if self.path == "/api/new":
                hub.conv = Conversation.new(hub.chat_dir)
                hub.conv.save()
            elif self.path == "/api/select":
                cid = str(body.get("id", ""))
                if cid != hub.conv.id:      # 選到目前對話就不重載，避免物件分裂
                    conv = Conversation.load(hub.chat_dir, cid)
                    if conv is None:
                        return self._json({"error": "找不到對話"}, 404)
                    hub.conv = conv
            elif self.path == "/api/delete":
                conv = Conversation.load(hub.chat_dir, str(body.get("id", "")))
                if conv:
                    conv.delete()
                    if conv.id == hub.conv.id:
                        hub.conv = hub._load_latest_or_new()
            hub.broadcast({"type": "conv_changed"})   # 其他分頁重新同步
            self._json(hub.state())

        def _model_selection(self):
            query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
            backend = (query.get("backend") or [""])[0]
            model = (query.get("model") or [""])[0]
            return {backend:model or None} if backend in EFFORT_SETTINGS and len(model) <= 1024 else None

        def _handle_settings(self, body: dict) -> None:
            selections = self._model_selection()
            done, message = hub.update_settings(body, selections)
            if not done:
                return self._json({"error": message}, 400)
            hub.broadcast({"type": "settings_changed"})
            self._json({"ok": True, "message": message, "settings": hub.settings(selections)})

        def _handle_send(self, body: dict) -> None:
            text = str(body.get("text", "")).strip()
            backend = str(body.get("backend", ""))
            if not text:
                return self._json({"error": "訊息不可為空"}, 400)
            if backend != "auto" and backend not in BACKENDS:
                return self._json({"error": f"未知後端：{backend}"}, 400)
            conv_id = str(body.get("conv_id", ""))
            if conv_id and conv_id != hub.conv.id:
                # 多分頁：這個分頁顯示的對話已不是伺服器目前的對話
                return self._json({"error": "對話已在其他分頁切換，畫面已重新同步"}, 409)
            options = {
                "permission": str(body.get("permission", "default")),
                "sandbox": str(body.get("sandbox", "read-only")),
            }
            accepted, reason = hub.send(text, backend,
                                        str(body.get("model", "")).strip(), options)
            if accepted:
                self._json({"ok": True}, 202)
            else:
                self._json({"error": reason}, 409)

    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError as exc:
        from ..util import error
        error(f"無法在埠 {port} 啟動（{exc}）。"
              f"可能已有 ccb chat 在跑，或換個埠：ccb chat -p {port + 1}")
        return
    server.daemon_threads = True
    url = f"http://127.0.0.1:{port}"
    ok(f"ccb chat 已啟動：{url}（Ctrl+C 結束）")
    info("VSCode 使用者：Ctrl+Shift+P → 「Simple Browser: Show」貼上網址即可內嵌。")
    if open_browser:
        import webbrowser
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        info("已停止。")
    finally:
        hub.closing = True
        # Continue serving query/cancel/retry endpoints throughout cleanup.
        # No new turn/image admission is accepted after closing begins.
        control_thread = threading.Thread(target=server.serve_forever,
                                          name="ccb-shutdown-http", daemon=True)
        control_thread.start()
        hub.stop_current()      # 別留下孤兒 CLI 子行程
        # stop_current 只對「目前執行」有意義；manager shutdown
        # 還要取消排隊工作，並等執行中的 mflux 子行程清理。
        from ..jobs.shutdown import drain_shutdown
        try:
            drain_shutdown(hub.jobs, on_wait=lambda: hub.broadcast({
                "type": "job_status", "schema_version": 1,
                "conv": hub.conv.id, "payload": "結束中：等待資源清理；控制器存活"}))
        finally:
            server.shutdown()
            control_thread.join(timeout=2)
        server.server_close()
