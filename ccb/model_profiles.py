"""Immutable model/runtime/resource facts, without model loading or inference.

Native model functionality is unknown unless explicitly declared. Legacy CLI
enums describe the existing safe interface, not verified cloud-model support.
Small JSON metadata is data only; it cannot load code or replace a runtime.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import stat
import copy
from dataclasses import asdict, dataclass
from enum import StrEnum
from functools import lru_cache
from itertools import islice
from pathlib import Path

from .config import (DEFAULTS, EFFORT_SETTINGS, EFFORT_DISPATCH, EFFORT_UNSET,
                     MODEL_VARIANTS, NATIVE_MODEL_CHOICES,
                     VARIANT_DISPLAY, VARIANT_LIMIT_KEYS, effort_value,
                     variant_limits, variant_profile, variant_settings)

SCHEMA_VERSION = 1
MODES = frozenset({"legacy", "observe", "enforce"})
_UNSET = object()
_MODEL_KEYS = frozenset({"backend", "model", "variant", "runtime", "efforts",
    "image_input", "tools", "context_tokens", "output_tokens", "runtime_fingerprint",
    "weights_fingerprint", "source", "declared_at"})


class ProfileError(ValueError):
    pass


class Knowledge(StrEnum):
    VERIFIED = "verified"
    DECLARED = "declared"
    UNKNOWN = "unknown"


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(_json(value).encode()).hexdigest()


def mode_for(cfg):
    mode = cfg.get("model_capabilities_mode", "legacy")
    if mode is None:
        mode = "legacy"
    if not isinstance(mode, str) or mode not in MODES:
        raise ProfileError("model_capabilities_mode 必須是 legacy、observe 或 enforce")
    return mode


def model_variant(cfg):
    name = str(cfg.get("qwen_model_variant") or "original").strip().lower()
    return name if name in MODEL_VARIANTS else "original"


def qwen_model_path(cfg):
    return Path(str(cfg.get(MODEL_VARIANTS[model_variant(cfg)]) or "")).expanduser()


def runtime_flavor(cfg):
    value = str(cfg.get("qwen_server") or "mlx_lm").strip().lower()
    return "mlx_vlm" if value == "mlx_vlm" else "mlx_lm"


def _bool(value, default=False):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() not in ("0", "false", "no", "off", "")
    return default if value is None else bool(value)


def _positive(value):
    return value if type(value) is int and 0 < value <= 100_000_000 else None


def _bounded_int(value, fallback, low=1, high=32768):
    try:
        value = int(value)
    except (TypeError, ValueError, OverflowError):
        value = fallback
    return min(high, max(low, value))


@dataclass(frozen=True)
class Fact:
    value: bool | str | int | float | None
    knowledge: Knowledge
    source: str
    unit: str | None = None
    verified_at: str | None = None

    def __post_init__(self):
        object.__setattr__(self, "knowledge", Knowledge(self.knowledge))
        if self.value is not None and not isinstance(self.value, (bool, str, int, float)):
            raise ProfileError("capability facts must be scalar data")
        if isinstance(self.value, float) and not math.isfinite(self.value):
            raise ProfileError("capability facts must be finite")
        if self.value is None and self.knowledge != Knowledge.UNKNOWN:
            raise ProfileError("missing capability facts must remain unknown")


def fact(value, source, *, unit=None, verified=False):
    return Fact(value, Knowledge.UNKNOWN if value is None else
                Knowledge.VERIFIED if verified else Knowledge.DECLARED, source, unit)


@dataclass(frozen=True)
class EffortChoice:
    value: str
    label: str
    wire_value: str | None
    source: str = "ccb.config.EFFORT_SETTINGS"


@dataclass(frozen=True)
class ModelCapability:
    backend: str
    identity: str | None
    variant: str | None
    image_input: Fact
    tools: Fact
    efforts: tuple[EffortChoice, ...]
    context: Fact
    output: Fact
    tokenizer: str | None
    tokenizer_fingerprint: str | None
    template_fingerprint: str | None
    weights_fingerprint: str | None
    fingerprint_precision: str
    metadata_digest: str | None = None


@dataclass(frozen=True)
class RuntimeCapability:
    flavor: str
    version: Fact
    executable: str | None
    fingerprint: str
    image_input: Fact
    tools: Fact
    context: Fact
    output: Fact


@dataclass(frozen=True)
class ResourceProfile:
    variant: str | None
    resident: Fact
    safe_request: Fact
    managed_settings_json: str
    source: str = "ccb.config; recorded M5 Max / 128 GiB budget, not a fresh benchmark"

    @property
    def managed_settings(self):
        return json.loads(self.managed_settings_json)


@dataclass(frozen=True)
class ResolvedModelProfile:
    schema_version: int
    mode: str
    model: ModelCapability
    runtime: RuntimeCapability
    resources: ResourceProfile
    requested_effort: str
    effective_effort: str
    wire_effort: str | None
    effort_status: str
    thinking: bool
    image_input: bool | None
    tools: bool | None
    workers: bool
    context_tokens: int | None
    output_tokens: int | None
    final_output_tokens: int | None
    context_chars: int | None
    settings_json: str
    reasons: tuple[str, ...]
    purpose: str = "turn"

    @property
    def revision(self):
        return digest(asdict(self))

    @property
    def settings(self):
        return json.loads(self.settings_json)

    @property
    def wire_model(self):
        if self.model.backend == "qwen":
            return self.model.identity if self.runtime.flavor == "mlx_vlm" else "default_model"
        return self.model.identity

    def template_kwargs(self):
        kwargs = {"enable_thinking": self.thinking}
        if self.thinking and self.wire_effort is not None:
            kwargs["reasoning_effort"] = self.wire_effort
        return kwargs

    def reference(self):
        # Shareable correlation, without prompts, environment or credentials.
        return {"schema_version": self.schema_version, "revision": self.revision,
                "backend": self.model.backend, "variant": self.model.variant,
                "model_identity_digest": digest(self.model.identity),
                "runtime_fingerprint": self.runtime.fingerprint,
                "tokenizer_fingerprint": self.model.tokenizer_fingerprint,
                "template_fingerprint": self.model.template_fingerprint,
                "wire_effort": self.wire_effort, "effort_status": self.effort_status}

    def as_dict(self):
        return {**asdict(self), "revision": self.revision}


def _stamp(path):
    try:
        value = path.stat()
        return [value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns]
    except OSError:
        return None


def _small_json(path, maximum=65536):
    return _read_json(str(path), maximum, tuple(_stamp(path) or ()))


@lru_cache(maxsize=128)
def _read_json(path, maximum, expected_stamp):
    raw = _read_bytes(path, maximum, expected_stamp)
    value = json.loads(raw, parse_constant=lambda _value: (_ for _ in ()).throw(ProfileError("nonfinite metadata")))
    return value, hashlib.sha256(raw).hexdigest()


@lru_cache(maxsize=128)
def _read_bytes(path, maximum, expected_stamp):
    # Data files only: bounded regular-file reads, no executable/provider import.
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > maximum:
            raise ProfileError("model metadata exceeds the bounded regular-file contract")
        chunks, remaining = [], maximum + 1
        while remaining:
            chunk = os.read(fd, remaining)
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        raw = b"".join(chunks)
        if len(raw) > maximum:
            raise ProfileError("model metadata is too large")
        return raw
    finally:
        os.close(fd)


def _metadata(cfg):
    path = cfg.get("model_capability_metadata")
    if not path:
        return [], None, []
    try:
        path = Path(str(path)).expanduser()
        if not path.is_absolute():
            raise ProfileError("model_capability_metadata 必須是明確的絕對路徑")
        data, fingerprint = _small_json(path)
        if (not isinstance(data, dict) or type(data.get("schema_version")) is not int
                or data["schema_version"] != SCHEMA_VERSION):
            raise ProfileError("未知 model metadata schema version")
        if set(data) - {"schema_version", "models"} or not isinstance(data.get("models"), list):
            raise ProfileError("model metadata 只能提供版本與 models 資料")
        if len(data["models"]) > 128:
            raise ProfileError("model metadata 超過 128 個條目")
        for entry in data["models"]:
            if not isinstance(entry, dict) or set(entry) - _MODEL_KEYS:
                raise ProfileError("model metadata 不接受 import、argv、env 或未知欄位")
            if entry.get("backend") not in EFFORT_SETTINGS or not isinstance(entry.get("model"), str):
                raise ProfileError("model metadata 缺少 backend/model identity")
            for key in ("model", "variant", "runtime", "runtime_fingerprint",
                        "weights_fingerprint", "source", "declared_at"):
                if key in entry and (not isinstance(entry[key], str) or len(entry[key]) > 4096):
                    raise ProfileError("metadata identity/source 必須是有界字串")
            for key in ("image_input", "tools"):
                if key in entry and type(entry[key]) is not bool:
                    raise ProfileError("modality/tool declarations must be boolean")
            for key in ("context_tokens", "output_tokens"):
                if key in entry and _positive(entry[key]) is None:
                    raise ProfileError("model limits must be positive integer tokens")
            if "efforts" in entry:
                values = entry["efforts"]
                allowed = EFFORT_SETTINGS[entry["backend"]][1]
                if (not isinstance(values, list) or not values or len(values) > 16
                        or any(not isinstance(v, str) or v not in allowed for v in values)
                        or len(set(values)) != len(values)):
                    raise ProfileError("efforts 必須縮限原後端的安全值集合")
        return data["models"], fingerprint, []
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        return [], None, ["能力 metadata 未採用；沿用介面預設：" + str(exc)[:200]]


def _weight_facts(model):
    parts, json_config = {}, {}
    tokenizer, template = {}, {}
    for name in ("config.json", "tokenizer_config.json", "chat_template.jinja", "model.safetensors.index.json"):
        path = model / name
        stamp = _stamp(path)
        if stamp is None:
            continue
        fingerprint = None
        try:
            if name.endswith(".json"):
                data, fingerprint = _small_json(path, 131072)
                if name == "config.json" and isinstance(data, dict):
                    json_config = data
                if name == "tokenizer_config.json" and isinstance(data, dict):
                    template["embedded"] = digest(data.get("chat_template"))
            elif stamp[2] <= 131072:
                fingerprint = hashlib.sha256(_read_bytes(str(path), 131072, tuple(stamp))).hexdigest()
        except (OSError, ValueError, TypeError, RecursionError):
            pass
        parts[name] = {"stamp": stamp, "sha256": fingerprint}
        if name in {"tokenizer_config.json", "chat_template.jinja"}:
            tokenizer[name] = parts[name]
        if name == "chat_template.jinja":
            template[name] = parts[name]
    # Weight bytes can be tens of GB. This is explicitly a metadata/stat
    # fingerprint; it never claims content verification or loads a model.
    try:
        weights = sorted(islice(model.glob("*.safetensors"), 257)) if model.is_dir() else []
    except OSError:
        weights = []
    for path in weights[:256]:
        parts[path.name] = {"stamp": _stamp(path)}
    if len(weights) > 256:
        parts["truncated_weight_inventory"] = True
    return (digest(parts) if parts else None, digest(tokenizer) if tokenizer else None,
            digest(template) if template else None, json_config)


def _intersection(*values):
    return False if False in values else None if None in values else True


def _minimum(*values):
    known = [v for v in values if _positive(v) is not None]
    return min(known) if known else None


def resolve_profile(config, backend, model=_UNSET, runtime_facts=None, *, purpose="turn"):
    cfg = dict(config or {})
    if backend not in EFFORT_SETTINGS:
        raise ProfileError("unknown profile backend")
    mode = mode_for(cfg)
    facts = dict(runtime_facts or {})  # Host facts, never read from custom JSON.
    local = backend == "qwen"
    variant = model_variant(cfg) if local else None
    identity = str(qwen_model_path(cfg)) if local else (
        (cfg.get(backend + "_model") if model is _UNSET else model) or None)
    identity = None if identity is None else str(identity)
    flavor = runtime_flavor(cfg) if local else backend + "-cli"
    python_key = "qwen_vlm_python" if flavor == "mlx_vlm" else "qwen_python"
    executable = (str(Path(str(cfg.get(python_key) or "")).expanduser().absolute()) if local
                  else shutil.which(backend))
    runtime_fp = digest({"flavor": flavor, "executable": executable,
                         "stamp": _stamp(Path(executable)) if executable else None,
                         "facts": facts})
    # Host transport facts cannot be expanded by a model's declaration.
    runtime_images = (flavor == "mlx_vlm") if local else facts.get("image_input")
    runtime_tools = True if local else facts.get("tools")
    if facts.get("image_input") is False:
        runtime_images = False
    if facts.get("tools") is False:
        runtime_tools = False
    runtime = RuntimeCapability(flavor, fact(facts.get("version"), "host runtime facts"),
        executable, runtime_fp, fact(runtime_images, "ccb transport", verified=local),
        fact(runtime_tools, "ccb transport", verified=local),
        fact(_positive(facts.get("context_tokens")), "host runtime facts", unit="tokens"),
        fact(_positive(facts.get("output_tokens")), "host runtime facts", unit="tokens"))
    weight_fp, tokenizer_fp, template_fp, model_config = _weight_facts(Path(identity)) if local else (None, None, None, {})
    entries, metadata_fp, reasons = _metadata(cfg)
    declaration = {}
    for entry in entries:
        if entry["backend"] != backend or entry["model"] != identity:
            continue
        if entry.get("variant", variant) != variant or entry.get("runtime", flavor) != flavor:
            continue
        if (entry.get("weights_fingerprint", weight_fp) != weight_fp
                or entry.get("runtime_fingerprint", runtime_fp) != runtime_fp):
            reasons.append("能力 metadata fingerprint 已改變；舊查核狀態不沿用")
            continue
        if declaration:
            raise ProfileError("multiple model metadata records match the selected identity")
        declaration = entry
    source = "custom model metadata (declared)" if declaration else "ccb legacy model declaration"
    known_local = local and identity == str(Path(DEFAULTS[MODEL_VARIANTS[variant]]).expanduser())
    declared_images = declaration.get("image_input", True if known_local else None)
    declared_tools = declaration.get("tools", True if known_local else None)
    text_config = model_config.get("text_config") or model_config
    context = declaration.get("context_tokens", _positive(text_config.get("max_position_embeddings"))
                              if isinstance(text_config, dict) else None)
    output = declaration.get("output_tokens")
    key, allowed, fallback = EFFORT_SETTINGS[backend]
    choices = tuple(value for value in allowed if value in declaration.get("efforts", allowed))
    # A native default remains a valid delegate-to-CLI route. Qwen has a fixed
    # template default; without that value its declared interface is unusable.
    if fallback not in choices:
        if local:
            raise ProfileError("Qwen metadata 必須保留既有 low template fallback")
        choices = (fallback, *choices)
    model_cap = ModelCapability(backend, identity, variant,
        fact(declared_images, source), fact(declared_tools, source),
        tuple(EffortChoice(value, "預設（不指定）" if not value else value, value or None) for value in choices),
        fact(context, source if declaration else "local config.json declaration", unit="tokens"),
        fact(output, source, unit="tokens"), str(Path(identity).resolve()) if local else None,
        tokenizer_fp, template_fp, weight_fp, "small metadata hashes + bounded weight stat inventory" if local else "unknown",
        metadata_fp)
    budget = variant_profile(variant) if local else {}
    managed = variant_settings(variant) if local else {}
    resource = ResourceProfile(variant, fact(budget.get("resident_gib"), "recorded local resource profile", unit="GiB"),
        fact(budget.get("safe_request_tokens"), "recorded local resource profile", unit="tokens"), _json(managed))
    requested = str(cfg.get(key, fallback) or "").strip().lower()
    effective = effort_value(cfg, backend)
    if effective not in choices:
        reasons.append("此模型宣告不支援已存 effort；採既有後端預設 " + (fallback or "omit"))
        effective = fallback
    if requested != effective:
        reasons.append("effort 偏好不相容；實際採用 " + (effective or "omit"))
    thinking = _bool(cfg.get("qwen_enable_thinking")) if local else bool(effective)
    if local and purpose in {"summary", "classifier"}:
        thinking = False
    wire_effort = effective or None
    status = "declared" if declaration or known_local else "unverified-passthrough"
    if not wire_effort:
        status = "omitted"
    if local and not thinking:
        wire_effort, status = None, "inactive"
    image_input = _intersection(declared_images, runtime_images)
    tools = _intersection(declared_tools, runtime_tools)
    limits = variant_limits(variant) if local else {}
    if local and (not _bool(cfg.get("qwen_tools"), True) or limits.get("qwen_tools") is False):
        tools = False
    if limits.get("qwen_tools") is False:
        reasons.append("此權重版本的本機資源策略關閉 tools/worker")
    workers = local and tools is not False and _bool(cfg.get("qwen_writable_workers"), True) and limits.get("qwen_writable_workers") is not False
    settings = {key: effective}
    normal = final = context_tokens = chars = None
    if local:
        normal = _minimum(_bounded_int(cfg.get("qwen_max_tokens"), 2048),
                          limits.get("qwen_max_tokens"), output, runtime.output.value)
        final = _minimum(_bounded_int(cfg.get("qwen_final_max_tokens"), 8192),
                         limits.get("qwen_final_max_tokens"), output, runtime.output.value)
        reserve = max(normal or 0, final or 0)
        total_cap = _minimum(context, runtime.context.value, resource.safe_request.value)
        if total_cap is not None and total_cap < 2:
            raise ProfileError("模型 context 不足以同時容納輸入與生成 token")
        if total_cap is not None and total_cap <= reserve:
            reserve = max(1, total_cap // 2)
            normal, final = min(normal, reserve), min(final, reserve)
            reasons.append("模型/runtime token 上限縮小單次生成預算")
        context_tokens = _minimum(_positive(cfg.get("context_window_tokens", DEFAULTS["context_window_tokens"])),
                                  limits.get("context_window_tokens"),
                                  total_cap - reserve if total_cap is not None else None)
        chars = _minimum(_positive(cfg.get("qwen_context_chars", DEFAULTS["qwen_context_chars"])),
                         limits.get("qwen_context_chars"))
        settings.update({"qwen_model_variant": variant, MODEL_VARIANTS[variant]: identity,
            "qwen_server": flavor, python_key: executable,
            "qwen_enable_thinking": thinking, "qwen_max_tokens": normal,
            "qwen_final_max_tokens": final, "context_window_tokens": context_tokens,
            "qwen_context_chars": chars, "qwen_tools": tools is not False,
            "qwen_writable_workers": bool(workers)})
        for name in VARIANT_LIMIT_KEYS:
            if name in settings:
                continue
            value = cfg.get(name, DEFAULTS.get(name))
            if name not in limits:
                settings[name] = _bounded_int(value, DEFAULTS[name], low=0, high=10_000_000)
                continue
            limit = limits[name]
            if isinstance(limit, bool):
                settings[name] = _bool(value) and limit
            elif type(limit) is int:
                selected = _bounded_int(value, DEFAULTS[name], low=0, high=10_000_000)
                settings[name] = min(selected, limit) if selected else limit
        if context_tokens != cfg.get("context_window_tokens", DEFAULTS["context_window_tokens"]):
            reasons.append("effective token 視窗受模型、runtime 或本機安全上限縮限")
    return ResolvedModelProfile(SCHEMA_VERSION, mode, model_cap, runtime, resource,
        requested, effective, wire_effort, status, thinking, image_input, tools, bool(workers),
        context_tokens, normal, final, chars, _json(settings), tuple(dict.fromkeys(reasons)), purpose)


def project_config(project):
    """Snapshot user data once; startup overrides do not write config files."""
    cfg = copy.deepcopy(project.config)
    override = getattr(project, "_model_capabilities_override", None)
    if override is not None:
        cfg["model_capabilities_mode"] = override
    return cfg


class ProjectSnapshot:
    """Read-only config view for internal compact/router subrequests."""
    def __init__(self, project, config):
        self._project = project
        self.config = config

    def __getattr__(self, name):
        return getattr(self._project, name)


def bind_dispatch(config, backend, model=_UNSET, *, purpose="turn"):
    """Only host code can carry the frozen object across dispatch boundaries."""
    cfg = dict(config)
    profile = cfg.get("_model_profile")
    if profile is not None:
        if not isinstance(profile, ResolvedModelProfile) or profile.model.backend != backend:
            raise ProfileError("invalid frozen model profile")
    elif mode_for(cfg) != "legacy":
        profile = resolve_profile(cfg, backend, model, purpose=purpose)
    if profile is not None:
        cfg["model_capabilities_mode"] = profile.mode
        if profile.mode == "enforce":
            cfg.update(profile.settings)
        cfg["_model_profile"] = profile
    return cfg, profile


def validate_local_identity(profile):
    if profile.model.backend != "qwen" or profile.mode != "enforce":
        return
    weights, tokenizer, template, _ = _weight_facts(Path(profile.model.identity))
    if (weights, tokenizer, template) != (profile.model.weights_fingerprint,
            profile.model.tokenizer_fingerprint, profile.model.template_fingerprint):
        raise ProfileError("回合開始後模型／tokenizer／template 檔案已變更，請重新送出")


def expected_sampling(profile, sampling):
    """Preserve sanctioned per-request thinking-off and smaller output budgets.

    Action, final, rescue and classifier calls may turn thinking off. They may
    never turn it on when the turn profile is off or exceed its output reserve.
    """
    out = dict(sampling or {})
    kwargs = dict(out.get("chat_template_kwargs") or {})
    thinking = profile.thinking and kwargs.get("enable_thinking", True) is not False
    kwargs["enable_thinking"] = thinking
    kwargs.pop("reasoning_effort", None)
    if thinking and profile.wire_effort is not None:
        kwargs["reasoning_effort"] = profile.wire_effort
    out["chat_template_kwargs"] = kwargs
    cap = max(profile.output_tokens or 0, profile.final_output_tokens or 0)
    if cap:
        out["max_tokens"] = min(_bounded_int(out.get("max_tokens"), profile.output_tokens or cap), cap)
    return out


def observation(profile, phase, actual, expected):
    # Inputs are host-selected wire identity fields, never payloads or argv.
    allowed = {"model", "effort", "max_tokens", "thinking", "runtime", "tokenizer", "template"}
    actual = {key:value for key,value in actual.items() if key in allowed}
    expected = {key:value for key,value in expected.items() if key in allowed}
    return {"schema_version": SCHEMA_VERSION, "revision": profile.revision,
            "mode": profile.mode, "phase": phase,
            "differences": sorted(key for key in actual.keys() | expected.keys()
                                  if actual.get(key) != expected.get(key)),
            "actual_digest": digest(actual), "expected_digest": digest(expected)}


def effort_catalog(profile, config):
    backend = profile.model.backend
    key, baseline, fallback = EFFORT_SETTINGS[backend]
    selected = profile.effective_effort if profile.mode == "enforce" else effort_value(config, backend)
    values = [choice.value for choice in profile.model.efforts] if profile.mode == "enforce" else baseline
    options = []
    for value in values:
        dispatch = (EFFORT_DISPATCH[backend].format(value=value) if value
                    else EFFORT_UNSET.get(backend, "不指定"))
        options.append({"value":value, "label":f"{value or '預設（不指定）'} · {dispatch}",
                        "wire_value":value or None})
    wire = selected or None
    status = profile.effort_status
    if backend == "qwen" and not profile.thinking:
        wire, status = None, "inactive"
    elif not selected:
        status = "omitted"
    dispatch = (EFFORT_DISPATCH[backend].format(value=wire) if wire else
                "不送 reasoning_effort（未開思考）" if backend == "qwen" else EFFORT_UNSET[backend])
    return {"key": key, "default":fallback, "selected":selected, "wire_value":wire,
            "status":status, "dispatch":dispatch, "options":options}


def capability_catalog(config, selections=None):
    """One JSON catalog for CLI, controller and Web; no runtime/model probes."""
    cfg = dict(config)
    selected = selections or {}
    entries = {}
    for backend in EFFORT_SETTINGS:
        try:
            p = resolve_profile(cfg, backend, selected.get(backend, _UNSET))
            entries[backend] = {"revision":p.revision, "profile":p.as_dict(),
                "effort":effort_catalog(p, cfg), "reasons":list(p.reasons)}
        except ProfileError as exc:
            entries[backend] = {"error":str(exc), "reasons":[str(exc)],
                               "effort":{"options":[], "selected":""}}
    variants = {name:{"name":display[0], "size":display[1], "path_key":MODEL_VARIANTS[name],
                      "available":qwen_model_path({**cfg,"qwen_model_variant":name}).is_dir()}
                for name,display in VARIANT_DISPLAY.items()}
    data = {"schema_version":SCHEMA_VERSION, "mode":mode_for(cfg), "backends":entries,
            "models":{name:list(values) for name,values in NATIVE_MODEL_CHOICES.items()},
            "variants":variants}
    return {**data,"revision":digest(data)}
