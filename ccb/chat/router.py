"""「自動」模式的意圖路由器：判斷一則訊息該交給哪個後端與模型。

整條路徑都由 `.ai-shared/config.json` 決定，程式碼裡不寫死任何類別：

    routes            類別 → {backend, model, description, keywords}
                      description 給分類器看（改它就改變分類取向）
                      keywords 是分類器不可用時的 fallback
    router_backend    誰來分類：claude（準）/ qwen（離線）/ keyword（不呼叫模型）
    route_bias        整體取向，套在路由結果之上：balanced / local / quality / fast
    bias_models       quality / fast 取向下各後端要用的模型

想新增一個類別，只要在 routes 加一個 key——分類提示詞與關鍵字表都會自動跟上。
"""

from __future__ import annotations

import re
import subprocess

from ..config import Project
from .backends import MODEL_VARIANTS
from ..launcher import find_claude, find_codex

_VALID_BACKENDS = ("claude", "codex", "qwen")

_PROMPT_HEAD = """你是一個意圖分類器。把使用者訊息歸到下列其中一個類別，只回覆類別英文代號，不要有其他任何字：

"""
_PROMPT_TAIL = """
使用者訊息：
{msg}

只回覆一個代號（{codes}）："""


# ------------------------------------------------------------ 設定讀取

def _routes(project: Project) -> dict:
    """取出合法的 routes；壞掉的項目略過，全壞就給一個保底的 general。"""
    raw = project.config.get("routes")
    out: dict[str, dict] = {}
    if isinstance(raw, dict):
        for name, route in raw.items():
            if not isinstance(name, str) or not isinstance(route, dict):
                continue
            backend = route.get("backend", "claude")
            if backend not in _VALID_BACKENDS:
                backend = "claude"
            keywords = route.get("keywords")
            out[name] = {
                "backend": backend,
                "model": str(route.get("model") or ""),
                "description": str(route.get("description") or ""),
                "keywords": [str(k) for k in keywords
                             if isinstance(k, str)] if isinstance(keywords, list) else [],
            }
    if not out:
        out["general"] = {"backend": "claude", "model": "",
                          "description": "一般問答", "keywords": []}
    return out


def build_prompt(routes: dict, message: str) -> str:
    """從 routes 的 description 組出分類提示詞。"""
    lines = []
    for name, route in routes.items():
        desc = route["description"] or "（未描述）"
        lines.append(f"- {name}：{desc}")
    return (_PROMPT_HEAD + "\n".join(lines) + "\n"
            + _PROMPT_TAIL.format(msg=message[:1500], codes=" / ".join(routes)))


# ------------------------------------------------------------ 分類

def _keyword_hit(word: str, low: str) -> bool:
    """CJK 關鍵字用子字串比對；純 ASCII 用詞邊界，避免 fix⊂prefix 之類誤判。"""
    w = word.lower()
    if w.isascii() and w.isalpha():
        return re.search(rf"(?<![a-z]){re.escape(w)}(?![a-z])", low) is not None
    return w in low


def classify_by_keyword(routes: dict, message: str) -> str:
    """關鍵字比對。順序即優先序（依 config 裡 routes 的排列）。"""
    low = message.lower()
    for name, route in routes.items():
        if any(_keyword_hit(w, low) for w in route["keywords"]):
            return name
    return "general" if "general" in routes else next(iter(routes))


def _pick_code(text: str, routes: dict) -> str | None:
    """容忍模型多回幾個字，取第一個命中的類別代號。"""
    low = (text or "").strip().lower()
    for name in routes:
        if name.lower() in low:
            return name
    return None


def _classify_by_claude(project: Project, routes: dict, message: str) -> str | None:
    binary = find_claude()
    if not binary:
        return None
    from ..model_profiles import project_config, bind_dispatch, mode_for
    cfg = project_config(project)
    model = cfg.get("router_model") or "haiku"
    if mode_for(cfg) != "legacy":
        _, profile = bind_dispatch({"model_capabilities_mode":mode_for(cfg),
            "model_capability_metadata":cfg.get("model_capability_metadata")},
            "claude", model, purpose="classifier")
        model = profile.wire_model
    try:
        proc = subprocess.run(
            [binary, "-p", "--model", model, "--", build_prompt(routes, message)],
            capture_output=True, text=True, timeout=45, cwd=project.root,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    if proc.returncode != 0:
        return None
    return _pick_code(proc.stdout, routes)


def _classify_by_qwen(project: Project, routes: dict, message: str) -> str | None:
    """用本機模型分類。**只在服務已經載入時才用**——為了分類去載 52 GB 權重
    是本末倒置，那種情況直接退回關鍵字比對。"""
    from .backends import QwenBackend, _qwen_health
    from ..model_profiles import project_config
    cfg = project_config(project)
    base_url = str(cfg.get("qwen_base_url") or "http://127.0.0.1:8766")
    if not _qwen_health(base_url):
        return None
    options = {"qwen": {
        key: cfg.get(key) for key in (
            # 權重版本與路徑要一起帶，否則分類器會去載原檔而不是選用的版本
            "qwen_model_variant", *MODEL_VARIANTS.values(),
            "model_capabilities_mode", "model_capability_metadata",
            "qwen_python", "qwen_vlm_python",
            "qwen_base_url", "qwen_server", "qwen_worker_request_concurrency",
            "qwen_enable_thinking", "qwen_temperature", "qwen_top_p", "qwen_top_k",
        )
    }}
    options["qwen"].update({"qwen_auto_start": False, "qwen_tools": False,
                            "qwen_project_memory": False, "qwen_max_tokens": 16,
                            "qwen_system_prompt": "", "qwen_max_iterations": 1})
    options["_model_purpose"] = "classifier"
    if cfg.get("model_capabilities_mode") == "enforce":
        options["qwen"]["qwen_enable_thinking"] = False
    try:
        result = QwenBackend().run(build_prompt(routes, message), None, None,
                                   project.root, options, lambda *_: None)
    except Exception:                       # noqa: BLE001 —— 分類失敗絕不能拖垮送訊息
        return None
    return _pick_code(result.get("text") or "", routes)


# ------------------------------------------------------------ 取向

def apply_bias(project: Project, backend: str, model: str,
               category: str) -> tuple[str, str, str]:
    """把 route_bias 套在路由結果上。回傳 (backend, model, 說明)。"""
    bias = str(project.config.get("route_bias") or "balanced").lower()
    if bias in ("", "balanced"):
        return backend, model, ""
    if bias == "local":
        # 以前這裡把 image 類排除，理由是「生圖本機做不到」。有 Qwen-Image 之後
        # 那句話不成立了，所以排除拿掉——local 的意思就是盡量留在這台電腦上。
        if backend == "qwen":
            return backend, model, ""
        return "qwen", "", "取向 local → 改用本機 Qwen"
    if bias in ("quality", "fast"):
        table = project.config.get("bias_models")
        table = table if isinstance(table, dict) else {}
        picks = table.get(bias)
        picks = picks if isinstance(picks, dict) else {}
        chosen = str(picks.get(backend) or "")
        if chosen and chosen != model:
            return backend, chosen, f"取向 {bias} → 模型改用 {chosen}"
        return backend, model, ""
    return backend, model, ""


# ------------------------------------------------------------ 對外

def classify(project: Project, message: str) -> dict:
    """回傳 {"backend", "model", "category", "reason"}。永不拋例外。"""
    routes = _routes(project)
    who = str(project.config.get("router_backend") or "claude").lower()

    category = None
    source = ""
    if who == "claude":
        category = _classify_by_claude(project, routes, message)
        source = "模型分類"
    elif who == "codex":
        category = None                      # codex 沒有便宜的一次性分類模式
        source = ""
    elif who == "qwen":
        category = _classify_by_qwen(project, routes, message)
        source = "本機分類"
    if category is None:
        category = classify_by_keyword(routes, message)
        source = "關鍵字"

    route = routes.get(category) or routes.get("general") or next(iter(routes.values()))
    backend, model, bias_note = apply_bias(
        project, route["backend"], route["model"], category)
    reason = f"{source} → {category}"
    if bias_note:
        reason += f"（{bias_note}）"
    return {"backend": backend, "model": model,
            "category": category, "reason": reason}


# 舊介面：仍有測試/程式碼引用
CATEGORIES = ("find_files", "image", "code", "general")
