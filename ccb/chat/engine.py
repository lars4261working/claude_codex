"""對話回合引擎：`ccb chat`（網頁）與 `ccb tui`（終端）共用的核心。

把「跑一則訊息」的完整流程集中在這裡，兩個前端只負責 UI，行為永遠一致：
    自動路由 → 組交接前言 → 呼叫後端 → 串流 → 處理 resume 失效 → 推進水位線
    → 儲存生成圖 → 收尾。

前端透過 emit(event) 收到過程事件（dict，型別見下），透過 TurnControl 停止。
事件型別：
    user_message{text} / routing{} / route{backend,model,reason}
    assistant_start{backend,model} / delta{payload} / activity{payload}
    image{payload=相對路徑}
    image_preview{payload={image,job_id,seq,step,total}}
    assistant_done{backend,model,text,ok,error,activities,images}
"""

from __future__ import annotations

import difflib
import re
import threading
import time
import uuid
from pathlib import Path

from ..agent import checkpoint as checkpoint_mod
from ..agent.trajectory import SafePointQueue
from ..config import Project
from .backends import BACKEND_CLASSES, MODEL_VARIANTS, variant_model_name
from .conversation import Conversation
from .router import classify
from ..model_profiles import bind_dispatch, project_config, ProjectSnapshot


_PREVIEW_MAX_BYTES = 32 * 1024 * 1024
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_PNG_END = b"IEND\xaeB`\x82"
_IMAGE_JOB_ID = re.compile(r"img-[0-9a-f]{12}\Z")


class TurnControl:
    """讓前端能停止進行中的回合（停止可能早於後端建立）。"""

    def __init__(self, jobs=None):
        self.stop_requested = False
        self.active_backend = None
        self.events = SafePointQueue()
        # 前端提供的「問使用者」入口（R-H25）；None = 這個回合問不了
        self.ask = None
        self.jobs = jobs
        self.job = None
        self.backend_finished = True
        self.model_profile = None

    def bind_job(self, handle) -> None:
        from ..jobs.manager import ResourceLease
        self.job = handle
        handle.attach(ResourceLease("backend", self.cleanup_report, self._stop_backend))
        if self.stop_requested:
            handle.manager.cancel(handle.owner, handle.id)

    def cleanup_report(self):
        from ..jobs.records import CleanupReport
        backend = self.active_backend
        report = getattr(backend, "cleanup_report", None)
        if callable(report):
            return report()
        return CleanupReport("backend", handles_released=self.backend_finished,
                             acquired=backend is not None)

    def _stop_backend(self):
        backend = self.active_backend
        if backend:
            backend.stop()

    def stop(self) -> None:
        self.stop_requested = True
        self.events.request_stop("user")
        if self.job is not None:
            self.job.manager.cancel(self.job.owner, self.job.id)
        else:
            self._stop_backend()



def _positive_int(value) -> int:
    """設定值轉正整數；不合法或未設定一律回 0（= 這個上限沒開）。"""
    try:
        number = int(value)
    except (TypeError, ValueError):
        return 0
    return number if number > 0 else 0


def store_image(images_dir: Path, cid: str, src_path: str) -> str | None:
    """把後端生成的圖複製進 images_dir/<cid>/，回傳可服務的相對路徑。

    codex 的圖檔名（exec-<uuid>.png）本身唯一，直接沿用不會撞名。
    """
    try:
        src = Path(src_path)
        if not src.is_file():
            return None
        dest_dir = images_dir / cid
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / src.name
        if not dest.exists():
            dest.write_bytes(src.read_bytes())
        return f"{cid}/{src.name}"
    except OSError:
        return None


def store_preview_image(images_dir: Path, cid: str, payload) -> dict | None:
    """原子複製一張中間預覽，回傳不含本機路徑的前端 payload。

    預覽是暫時 UI 狀態，不會進 Conversation。來源只能是 agent 內部產生的 opaque
    job id 與完整 PNG；每個 job 只覆寫一個檔案，並限制近期檔案數，避免 stepwise
    output 把聊天圖庫無限撐大。
    """
    if not isinstance(payload, dict):
        return None
    job_id = str(payload.get("job_id") or "")
    if _IMAGE_JOB_ID.fullmatch(job_id) is None:
        return None
    try:
        seq = int(payload.get("seq"))
    except (TypeError, ValueError):
        return None
    if seq < 1:
        return None
    try:
        src = Path(str(payload.get("path") or ""))
        if src.suffix.lower() != ".png" or not src.is_file():
            return None
        data = src.read_bytes()
        if (not data.startswith(_PNG_SIGNATURE) or not data.endswith(_PNG_END)
                or len(data) > _PREVIEW_MAX_BYTES):
            return None
        dest_dir = images_dir / cid / ".previews"
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / f"{job_id}.png"
        temp = dest.with_name(
            f".{dest.name}.{threading.get_ident()}.{seq}.tmp")
        try:
            temp.write_bytes(data)
            temp.replace(dest)
        finally:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass

        # 當前檔一定保留，再保留最近七個其他 job；預覽不是對話附件。
        others = []
        for candidate in dest_dir.glob("img-*.png"):
            if candidate == dest or not candidate.is_file():
                continue
            try:
                others.append((candidate.stat().st_mtime, candidate))
            except OSError:
                continue
        for _mtime, old in sorted(others, reverse=True)[7:]:
            try:
                old.unlink()
            except OSError:
                pass

        def positive_int(value):
            try:
                parsed = int(value)
            except (TypeError, ValueError):
                return None
            return parsed if parsed > 0 else None

        return {
            "image": f"{cid}/.previews/{job_id}.png",
            "job_id": job_id,
            "seq": seq,
            "step": positive_int(payload.get("step")),
            "total": positive_int(payload.get("total")),
        }
    except (OSError, ValueError):
        return None


def _reconcile_text_parts(parts: list[dict], final_text: str) -> None:
    """Apply backend final-text corrections without discarding activity order.

    Qwen can sanitize citations or append a verified source footer after the last
    streamed delta. Persisting the original text parts would make the UI render
    stale, unverified links even though ``message.text`` is correct.
    """
    entries: list[tuple[int, int, int]] = []
    old_chunks: list[str] = []
    offset = 0
    for index, part in enumerate(parts):
        if part.get("t") != "text":
            continue
        value = str(part.get("v") or "")
        entries.append((index, offset, offset + len(value)))
        old_chunks.append(value)
        offset += len(value)
    old_text = "".join(old_chunks)
    final_text = str(final_text or "")
    if old_text == final_text:
        return
    if not entries:
        if final_text:
            parts.append({"t": "text", "v": final_text})
        return
    if final_text.startswith(old_text):
        suffix = final_text[len(old_text):]
        if suffix:
            if parts and parts[-1].get("t") == "text":
                parts[-1]["v"] = str(parts[-1].get("v") or "") + suffix
            else:
                parts.append({"t": "text", "v": suffix})
        return

    buckets: dict[int, list[str]] = {index: [] for index, _, _ in entries}
    tail_additions: list[str] = []

    def owner(position: int) -> int:
        if position >= len(old_text):
            return entries[-1][0]
        for index, start, end in entries:
            if start <= position < end:
                return index
        previous = entries[0][0]
        for index, start, _end in entries:
            if start > position:
                break
            previous = index
        return previous

    matcher = difflib.SequenceMatcher(a=old_text, b=final_text)
    for tag, old_start, old_end, new_start, new_end in matcher.get_opcodes():
        if tag == "equal":
            for index, start, end in entries:
                left = max(start, old_start)
                right = min(end, old_end)
                if left < right:
                    relative = new_start + (left - old_start)
                    buckets[index].append(
                        final_text[relative:relative + (right - left)])
        elif tag in {"replace", "insert"} and new_start < new_end:
            if tag == "insert" and old_start >= len(old_text):
                tail_additions.append(final_text[new_start:new_end])
            else:
                buckets[owner(old_start)].append(final_text[new_start:new_end])

    reconciled: list[dict] = []
    for index, part in enumerate(parts):
        if part.get("t") != "text":
            reconciled.append(part)
            continue
        value = "".join(buckets.get(index, []))
        if value:
            reconciled.append({**part, "v": value})
    if tail_additions:
        suffix = "".join(tail_additions)
        if reconciled and reconciled[-1].get("t") == "text":
            reconciled[-1]["v"] = str(reconciled[-1].get("v") or "") + suffix
        else:
            reconciled.append({"t": "text", "v": suffix})
    parts[:] = reconciled


def resolve_image(images_dir: Path, rel: str) -> Path | None:
    """把相對路徑解析成實際檔案；擋路徑穿越。"""
    base = images_dir.resolve()
    try:
        target = (images_dir / rel).resolve()
    except (OSError, ValueError):   # ValueError：路徑含 null byte
        return None
    if base not in target.parents or not target.is_file():
        return None
    return target


def run_turn(project: Project, conv: Conversation, images_dir: Path,
             backend_name: str, model: str, text: str, options: dict,
             emit, control: TurnControl) -> dict:
    from ..jobs.records import TERMINAL
    from ..jobs.runtime import runtime_for
    manager = control.jobs or runtime_for(project)
    if manager is None:
        return _run_turn(project, conv, images_dir, backend_name, model, text,
                         options, emit, control)
    owner = manager.owner(conv.id, "turn-" + uuid.uuid4().hex[:16])
    handle = manager.begin(owner, "turn")
    control.bind_job(handle)
    completed = []

    def forward(event):
        if event.get("type") == "assistant_done":
            completed.append(event)
        else:
            emit(event)

    def drain(result=None):
        started = time.monotonic()
        beat = started
        while not handle.resources_ready():
            now = time.monotonic()
            if now - started >= 2:
                handle.cleanup_pending()
            if now - beat >= 1:
                beat = now
                try:
                    emit({"type": "job_status", "schema_version": 1,
                          "payload": "工作仍在清理資源；控制器存活"})
                except Exception:
                    pass
            time.sleep(.05)
        if result is not None:
            if handle.cancelled:
                result.update(ok=False, error=result.get("error") or "已由使用者停止",
                              outcome="stopped")
                result["completion"] = {**(result.get("completion") or {}),
                                        "task_completed": False, "outcome": "stopped"}
            snapshot = manager.get(owner, handle.id)
            if snapshot and snapshot.diagnostics_error:
                result.update(ok=False, error="工作資源已釋放，但診斷寫入失敗")
        return result

    result, error = None, None
    with handle.activate():
        try:
            result = _run_turn(project, conv, images_dir, backend_name, model, text,
                               options, forward, control, before_finalize=drain)
        except BaseException as exc:
            error = exc
        finally:
            drain()
            handle.finish(result, error=(error or (RuntimeError("backend_failed")
                          if result is not None and result.get("ok") is False else None)))
    while True:
        snapshot = handle.wait(.1)
        if snapshot is not None and snapshot.state in TERMINAL:
            break
    if error is not None:
        raise error
    if snapshot.diagnostics_error and result is not None:
        result.update(ok=False, error="工作資源已釋放，但診斷寫入失敗")
        if conv.messages and conv.messages[-1].get("role") == "assistant":
            conv.messages[-1].update(ok=False, error=result["error"])
            conv.save()
        for event in completed:
            event.update(ok=False, error=result["error"])
    for event in completed:
        emit(event)
    return result


def _run_turn(project: Project, conv: Conversation, images_dir: Path,
              backend_name: str, model: str, text: str, options: dict,
              emit, control: TurnControl, *, before_finalize=None) -> dict:
    """處理一則使用者訊息。回傳後端結果 dict。過程事件透過 emit 送出。

    呼叫端負責 busy 旗標與例外包裝；本函式只做「一回合」的事。
    """
    emit({"type": "user_message", "text": text})

    # 「自動」模式：先用便宜模型分類意圖，決定實際後端與模型
    if backend_name == "auto":
        emit({"type": "routing"})
        route = classify(project, text)
        backend_name = route["backend"]
        model = route["model"]
        if backend_name not in BACKEND_CLASSES:
            backend_name = "claude"
        emit({"type": "route", "backend": backend_name, "model": model,
              "reason": route["reason"]})

    cfg = project_config(project)
    if backend_name != "qwen":
        for key in ("claude_effort", "codex_effort"):
            if key in options:
                cfg[key] = options[key]
    cfg, profile = bind_dispatch(cfg, backend_name, model or None)
    control.model_profile = profile
    profile_diagnostics = []
    # 組 prompt 之前先看要不要壓縮——壓完才有意義，不然這回合照樣送整份。
    from .compact import maybe_auto_compact
    maybe_auto_compact(ProjectSnapshot(project, cfg) if profile is not None else project, conv,
                       lambda text: emit({"type": "activity", "payload": text}))
    # Qwen 走本機 stateless HTTP API，沒有 Claude/Codex 那種原生 session；
    # 因此每回合重帶近期完整對話。其他後端仍只補 seen 水位線之後的缺口。
    qwen_history: list[dict] = []
    qwen_mixed = False
    if backend_name == "qwen":
        # 真正載入的模型由權重版本唯一決定；不接受前端任意模型名稱，
        # 而且名稱本身也要跟著版本走，否則切了版本畫面還是顯示 27B。
        model = variant_model_name(cfg)
        # 歷史走 build_messages 而非 build_prompt：本機後端有工具迴圈，
        # 需要真正的 role 結構（工具結果一定要是 role="tool"），
        # 把整段對話壓成一個 user 字串會破壞 Qwen3 的多步推理。
        # 歷史預算走共用入口：qwen_history_tokens 有設就以 token 計價，
        # 沒設就完全維持既有的字元行為（不需要設定遷移）。
        from .tokens import message_counter
        history_tokens = _positive_int(cfg.get("qwen_history_tokens"))
        qwen_history = conv.build_messages(
            backend_name, cfg.get("qwen_history_chars", 240000),
            token_limit=history_tokens,
            counter=message_counter(cfg) if history_tokens else None)
        qwen_mixed = conv.has_other_backends(backend_name)
        prompt = text
    else:
        # 交接前言要在 add_user 之前組（gap 不含這則新訊息）
        prompt = conv.build_prompt(backend_name, text)
    resume_requested = bool(
        backend_name == "qwen"
        and (options.get("resume_task") or checkpoint_mod.is_resume_request(text)))
    resume_checkpoint = conv.qwen_checkpoint if resume_requested else None
    conv.add_user(text)
    conv.save()
    emit({"type": "assistant_start", "backend": backend_name, "model": model})

    cid = conv.id
    stored_images: list[str] = []
    image_store_failures: list[str] = []
    preview_store_warned = False
    # 按發生順序記錄，渲染層才有辦法把「思考 → 工具 → 說明」交錯畫出來
    parts: list[dict] = []

    def _append_part(kind: str, value: str) -> None:
        if kind == "text" and parts and parts[-1]["t"] == "text":
            parts[-1]["v"] += value        # 連續的文字片段併成一段
            return
        parts.append({"t": kind, "v": value})

    def on_ev(kind, payload):
        nonlocal preview_store_warned
        if kind == "profile_observation" and isinstance(payload, dict):
            if len(profile_diagnostics) < 32:
                profile_diagnostics.append(dict(payload))
        if kind in {"image", "image_preview"} and (control.stop_requested or
                (control.job is not None and control.job.cancelled)):
            return
        if kind == "agent_status":
            emit({"type": "agent_status",
                  "payload": dict(payload) if isinstance(payload, dict) else {}})
            return
        if kind == "status":
            # 暫態進度只覆寫前端的單行狀態，不加入 parts，也不落盤。
            # 否則 15 秒圖片心跳會變成永久對話、重開後又洗一次畫面。
            emit({"type": "status", "payload": str(payload)})
            return
        if kind == "image":
            rel = store_image(images_dir, cid, payload)
            if rel:
                stored_images.append(rel)
                _append_part("img", rel)
                emit({"type": "image", "payload": rel})
            else:
                raw_path = str(payload or "(unknown)")
                image_store_failures.append(raw_path)
                note = f"⚠ 圖片無法複製到對話圖庫：{raw_path}"
                _append_part("act", note)
                emit({"type": "activity", "payload": note})
            return
        if kind == "image_preview":
            preview = store_preview_image(images_dir, cid, payload)
            if preview:
                emit({"type": "image_preview", "payload": preview})
            elif not preview_store_warned:
                preview_store_warned = True
                note = "⚠ 逐步預覽暫時無法顯示；最終圖片工作仍會繼續"
                _append_part("act", note)
                emit({"type": "activity", "payload": note})
            return
        if kind == "delta":
            _append_part("text", payload)
        elif kind == "activity":
            _append_part("act", payload)
        emit({"type": kind, "payload": payload})

    backend = BACKEND_CLASSES[backend_name]()
    control.active_backend = backend
    if control.stop_requested:      # 停止指令比後端建立更早到
        backend.stop()
    backend_options = dict(options)
    if profile is not None:
        backend_options["_model_profile"] = profile
        backend_options["model_capabilities_mode"] = profile.mode
        if backend_name != "qwen":
            backend_options[backend_name + "_effort"] = cfg.get(backend_name + "_effort")
    if backend_name == "qwen":
        backend_options["qwen"] = {
            key: cfg.get(key) for key in (
                # 權重版本與它的路徑一定要一起帶：這是一份白名單，漏掉
                # qwen_model_variant 的話後端只會看到 original，於是不管在
                # UI 上選了什麼，載入的永遠是原檔。
                "qwen_model_variant", *MODEL_VARIANTS.values(),
                "model_capabilities_mode", "model_capability_metadata", "_model_profile",
                "context_window_tokens", "qwen_exact_tokens", "qwen_tokenizer_timeout",
                "qwen_python", "qwen_base_url",
                "qwen_server", "qwen_vlm_python",
                "qwen_auto_start", "qwen_start_timeout",
                "qwen_enable_thinking", "qwen_max_tokens",
                "qwen_final_max_tokens",
                "qwen_temperature", "qwen_top_p", "qwen_top_k",
                "qwen_system_prompt",
                # 工具層 / harness（ccb/agent/）
                "qwen_tools", "qwen_permission", "qwen_allow_network",
                "qwen_web_access",
                "qwen_tool_names", "qwen_dynamic_tools", "qwen_bash_denylist",
                "qwen_tool_registry_mode",
                "qwen_process_sandbox",
                "qwen_sandbox_provider", "qwen_sandbox_image", "qwen_sandbox_connection",
                "qwen_extra_roots",
                "qwen_project_memory", "qwen_max_iterations",
                "qwen_turn_timeout", "qwen_tool_output_chars",
                "qwen_tool_budget_chars", "qwen_bash_timeout",
                "qwen_context_chars", "qwen_compact_notes",
                "qwen_explore", "qwen_explore_iterations", "qwen_ask_timeout",
                "qwen_writable_workers", "qwen_worker_max_workers",
                "qwen_worker_patch_chars", "qwen_worker_result_chars",
                "qwen_worker_timeout", "qwen_worker_request_concurrency",
                "qwen_worker_stop_join_timeout",
                "qwen_mcp_enabled", "qwen_mcp_discovery_timeout",
                "qwen_mcp_servers",
                "qwen_enable_thinking",
                "qwen_reasoning_effort", "qwen_show_thinking",
                # Durable control-plane rollout flags are copied independently;
                # malformed project values are validated again by the backend.
                "qwen_trajectory_journal", "qwen_trajectory_enforce",
                "qwen_trajectory_canary_percent", "qwen_control_plane_rollback",
                "qwen_status_v2", "qwen_capability_escalation",
                "qwen_conflict_protection", "qwen_quality_reviewer",
                "qwen_trace_capture_raw", "qwen_trace_retention_days",
                "qwen_trace_max_mb", "qwen_trace_inline_chars",
                "qwen_export_default_mode", "qwen_stream_idle_timeout",
            )
        }
        # 生圖的設定放在專案設定的頂層（不是 qwen_* 底下）——`/image` 指令與
        registry_override = getattr(project, "_tool_registry_override", None)
        if registry_override is not None:
            backend_options["qwen"]["qwen_tool_registry_mode"] = registry_override
        sandbox_override = getattr(project, "_process_sandbox_override", None)
        if sandbox_override is not None:
            backend_options["qwen"]["qwen_process_sandbox"] = sandbox_override
        for key in ("provider", "image", "connection"):
            value = getattr(project, "_sandbox_" + key + "_override", None)
            if value is not None:
                backend_options["qwen"]["qwen_sandbox_" + key] = value
        # Qwen 的 generate_image 工具是同一套設定，不該只屬於其中一邊。
        backend_options["image"] = {
            key: cfg.get(key) for key in (
                "image_root", "image_model", "image_lora", "image_steps",
                "image_text_steps", "image_width", "image_height",
                "image_timeout", "image_edit_model", "image_edit_lora",
                "image_edit_lora_scale", "image_edit_steps",
                "image_edit_guidance", "image_edit_timeout",
                "image_preview_enabled",
            )
        }
        # 前端（/qperm）可以就這一回合覆寫權限，不必去改 config.json
        override = options.get("qwen_permission")
        if override:
            backend_options["qwen"]["qwen_permission"] = override
        extra = options.get("qwen_extra_roots")
        if extra:      # /scope 加的臨時唯讀範圍，疊在 config 的設定之上
            backend_options["qwen"]["qwen_extra_roots"] = (
                list(backend_options["qwen"].get("qwen_extra_roots") or []) + list(extra))
        # 提示詞設定檔（.ai-shared/prompts/）併進系統提示詞的自訂區。
        # Qwen 每回合重組系統提示詞，所以 /prompt 切換是立刻生效的。
        from ..prompts import active_text
        prompt_profile = active_text(project)
        if prompt_profile:
            inline = str(backend_options["qwen"].get("qwen_system_prompt") or "").strip()
            backend_options["qwen"]["qwen_system_prompt"] = (
                prompt_profile + ("\n\n" + inline if inline else ""))
        # 讓 `<對話 id>/<檔名>.png`（ccb 自己印給使用者的那種路徑）解得回實體檔案
        backend_options["qwen"]["images_dir"] = str(images_dir)
        backend_options["qwen"]["ask"] = control.ask
        backend_options["qwen"]["history"] = qwen_history
        backend_options["qwen"]["history_has_other_ai"] = qwen_mixed
        backend_options["qwen"]["resume_requested"] = resume_requested
        backend_options["qwen"]["resume_checkpoint"] = resume_checkpoint
        backend_options["qwen"]["conversation_id"] = cid
        backend_options["qwen"]["trace_root"] = str(
            project.shared_dir / "chat" / "traces")
        backend_options["qwen"]["control_events"] = control.events
        # 之前看過的圖記過的描述；追問沒帶新圖時可以代替重附原圖。
        backend_options["qwen"]["vision_digests"] = dict(
            conv.ui.get("vision_digests") or {})

        def persist_checkpoint(value) -> None:
            conv.set_qwen_checkpoint(value if isinstance(value, dict) else None)
            conv.save()

        backend_options["qwen"]["checkpoint"] = persist_checkpoint
    control.backend_finished = False
    try:
        result = backend.run(
            prompt, model or None, conv.session_id(backend_name),
            project.root, backend_options, on_ev,
        )
    finally:
        control.backend_finished = True
    if profile is not None:
        result["model_profile"] = profile.reference()
        result["profile_diagnostics"] = list(profile_diagnostics)
    if before_finalize is not None:
        result = before_finalize(result)
    if image_store_failures:
        # 後端只產生了一個本機檔案；要成功複製到對話圖庫，圖片才算
        # 真正交付給使用者。不能讓後端的「生成成功」掩蓋交付失敗。
        result = dict(result)
        raw_paths = "、".join(image_store_failures)
        delivery_error = (
            "圖片已生成，但無法複製到對話圖庫；"
            f"原始檔仍在：{raw_paths}"
        )
        result["ok"] = False
        result["error"] = delivery_error
        result["text"] = "圖片未能加入對話，請檢查圖庫路徑與寫入權限。"
        activities = list(result.get("activities") or [])
        activities.append(delivery_error)
        result["activities"] = activities
        completion = dict(result.get("completion") or {})
        completion["task_completed"] = False
        completion["false_success_detected"] = True
        required = list(completion.get("required_effects") or [])
        if "image_delivery" not in required:
            required.append("image_delivery")
        completion["required_effects"] = required
        missing = list(completion.get("missing_effects") or [])
        if "image_delivery" not in missing:
            missing.append("image_delivery")
        completion["missing_effects"] = missing
        result["completion"] = completion
    _reconcile_text_parts(parts, result.get("text") or "")

    error = result["error"]
    if result.get("resume_failed"):
        # 原生 session 已失效（例如被 CLI 清理）：重設此後端，
        # 下一次送訊息會用完整交接前言重開新 session，自動復原。
        conv.backends[backend_name] = {"session_id": None, "seen": 0}
        error = (f"{backend_name} 的原生 session 已失效，已自動重設。"
                 f"請直接重送這則訊息（會帶完整交接內容）。")
    elif result["session_id"]:
        conv.set_session_id(backend_name, result["session_id"])
    # 用真實 usage 校準 tokenizer/helper 不可用時的明示字元估算。
    usage = result.get("usage") or {}
    if usage.get("input") and usage.get("input_chars"):
        from .tokens import DEFAULT_CHARS_PER_TOKEN, calibrate
        conv.ui["chars_per_token"] = calibrate(
            conv.ui.get("chars_per_token", DEFAULT_CHARS_PER_TOKEN),
            usage["input_chars"], usage["input"])
    if backend_name == "qwen" and usage.get("last_input"):
        conv.ui["last_qwen_request_tokens"] = int(usage["last_input"])
        conv.ui["last_qwen_request_scope"] = "observed-server-request"
        # 這個觀測值有沒有把視覺 prefill 算進去。純文字重算一定比它低，
        # 所以壓縮判斷要優先採用它（見 compact.auto_compact_state）。
        conv.ui["last_qwen_request_had_images"] = bool(usage.get("request_images"))
        # 觀測值涵蓋到哪一則為止。這一輪的 assistant 訊息還沒加進去，所以
        # 記 len+1；之後新增的訊息由壓縮判斷再自己補文字計數。
        conv.ui["last_qwen_request_upto"] = len(conv.messages) + 1

    fresh_digests = result.get("vision_digests")
    if isinstance(fresh_digests, dict) and fresh_digests:
        from .vision_digest import merge as _merge_digests
        store = dict(conv.ui.get("vision_digests") or {})
        for key, entry in fresh_digests.items():
            store = _merge_digests(store, key, entry)
        conv.ui["vision_digests"] = store

    conv.add_assistant(backend_name, model or None, result["text"],
                       result["ok"], error, result["activities"],
                       images=stored_images, parts=parts,
                       completion=result.get("completion"),
                       trace_id=result.get("trace_id"),
                       turn_id=result.get("turn_id"),
                       outcome=result.get("outcome"),
                       evidence=result.get("evidence"),
                       pending_work=result.get("pending_work"),
                       durable_progress=result.get("durable_progress") or "",
                       prompt_reference=result.get("prompt_reference"))
    # 成功、或雖失敗但模型已產出文字（代表它看過上下文）都推進水位線
    # （含自己剛給的回覆），避免下一輪把同段內容重送進同一個 session。
    if not result.get("resume_failed") and (result["ok"] or result["text"]):
        conv.mark_seen(backend_name)
    conv.save()
    control.active_backend = None

    emit({"type": "assistant_done", "backend": backend_name, "model": model,
          "text": result["text"], "ok": result["ok"], "error": error,
          "activities": result["activities"], "images": stored_images,
          "parts": parts, "completion": result.get("completion") or {},
          "trace_id": result.get("trace_id"),
          "turn_id": result.get("turn_id"),
          "outcome": result.get("outcome"),
          "evidence": result.get("evidence") or [],
          "pending_work": result.get("pending_work") or [],
          "durable_progress": result.get("durable_progress") or "",
          "prompt_reference": result.get("prompt_reference") or {},
          "enforcement_reports": result.get("enforcement_reports") or [],
          "hook_diagnostics": result.get("hook_diagnostics") or [],
          "model_profile": result.get("model_profile") or {},
          "profile_diagnostics": result.get("profile_diagnostics") or []})
    return result
