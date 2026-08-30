"""以正確的 RMSNorm 慣例啟動 `mlx_vlm.server`。

**這支不是由 ccb 的 Python 執行的**，而是由 `qwen_vlm_python`（mlx-vlm 的 venv）
執行，所以這裡可以 import mlx；ccb 本體的零第三方相依規則不適用於這個檔案。

存在的理由：mlx-vlm 的 `Qwen4ExpRMSNorm` 寫死假設 checkpoint 的 norm weight 是
zero-centered，算的是 `y * (1 + w)`（`self.weight = mx.zeros(dim)`）。但同一個
架構在 Hugging Face 上有兩種轉換慣例，未 zero-center 的那種（例如
`Sawfwair/Qwen3.8-Flash-Next-MLX-4bit`，實測 norm weight mean≈0.89~1.00）套進去
會變成每層 `y * 1.97`，48 層累積下來輸出全是亂碼——而且不會有任何錯誤訊息。
2026-08-29 實測：改成 `y * w` 後同一份權重立刻回到正常的中文問答與程式碼輸出。

判斷方式是讀 checkpoint 自己的 norm weight，不是看模型名字：mean 接近 0 就沿用
上游的 `(1 + w)`，接近 1 就改成 `w`。這樣官方之後修正慣例、或換成別人的轉換版，
都不需要再改這裡。判斷不出來時一律不動上游行為。
"""

from __future__ import annotations

import json
import runpy
import sys
from pathlib import Path

# norm weight 的**帶號**平均低於這個值就當作 zero-centered。
# 2026-08-30 兩份權重的實測值：未 center 的 +0.9108、已 center 的 -0.0892，
# 門檻落在中間很寬的空白帶裡。
#
# 這裡有兩個踩過的坑，改動前請先讀懂：
#
# 1. **不能用絕對值平均。**zero-centered 的權重有正有負，取絕對值之後平均會變成
#    離散程度而不是中心位置（同一份 REAP 權重：帶號 -0.089，取絕對值後 0.549），
#    於是一份好權重會被誤判成未 center 而套上錯誤的 patch。
# 2. **不能拿所有 `*norm.weight` 來測。**mlx-vlm 有兩種 RMSNorm：只有下面這幾個
#    欄位走 `y*(1+w)`；`linear_attn.norm` 是 `Qwen4ExpRMSNormGated`，用 ones 初始化
#    直接乘 w，兩份權重都是 +1.002，跟慣例無關。把它混進來就是拿錯的尺量錯的東西。
_CENTERED_MAX_MEAN = 0.35
_SAMPLE_LIMIT = 8
_CENTERED_NORM_SUFFIXES = (
    "q_layernorm.weight", "k_layernorm.weight",
    "q_norm.weight", "k_norm.weight", "hc_norm.weight",
    "norm_key.weight", "norm_query.weight", "norm_conv.weight",
)


def _model_path_from_argv(argv: list[str]) -> Path | None:
    for index, item in enumerate(argv):
        if item == "--model" and index + 1 < len(argv):
            return Path(item and argv[index + 1]).expanduser()
        if item.startswith("--model="):
            return Path(item.split("=", 1)[1]).expanduser()
    return None


def _norm_weight_mean(model_path: Path) -> float | None:
    """抽樣走 `(1+w)` 的那些 RMSNorm weight，回傳帶號 mean 的中位數。

    讀不到回 None。只開 index 指到的那一兩個分片，不會把整個模型讀進來。
    """
    try:
        import mlx.core as mx
    except ImportError:                          # 不在 mlx venv 裡（例如跑測試）
        return None

    index_file = model_path / "model.safetensors.index.json"
    try:
        weight_map = json.loads(index_file.read_text(encoding="utf-8"))["weight_map"]
    except (OSError, ValueError, KeyError):
        return None

    # 只取真正走 (1+w) 的那幾種，並排除 vision tower（慣例未必相同）。
    names = [
        key for key in weight_map
        if key.endswith(_CENTERED_NORM_SUFFIXES) and "vision" not in key
    ]
    if not names:
        return None

    by_file: dict[str, list[str]] = {}
    for name in sorted(names):
        by_file.setdefault(weight_map[name], []).append(name)

    means: list[float] = []
    for shard, keys in by_file.items():
        try:
            weights = mx.load(str(model_path / shard))
        except Exception:                        # noqa: BLE001 —— 讀不到就換下一個
            continue
        for key in keys:
            value = weights.get(key)
            if value is None:
                continue
            # 帶號平均：zero-centered 會落在 0 附近，未 center 會落在 1 附近。
            means.append(float(mx.mean(value.astype(mx.float32))))
            if len(means) >= _SAMPLE_LIMIT:
                break
        if len(means) >= _SAMPLE_LIMIT:
            break

    if not means:
        return None
    means.sort()
    return means[len(means) // 2]


def _needs_uncentered_rmsnorm(model_path: Path) -> bool | None:
    """True=要改成 `y*w`，False=沿用 `y*(1+w)`，None=不是這個架構或判斷不出來。"""
    try:
        config = json.loads((model_path / "config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if str(config.get("model_type") or "").strip().lower() != "qwen4_exp":
        return None
    mean = _norm_weight_mean(model_path)
    if mean is None:
        return None
    return mean > _CENTERED_MAX_MEAN


def _patch_rmsnorm() -> bool:
    """把 Qwen4ExpRMSNorm 換成不加 1 的版本。套用成功回 True。"""
    try:
        import mlx.core as mx
        from mlx_vlm.models.qwen4_exp import language
    except ImportError:
        return False

    target = getattr(language, "Qwen4ExpRMSNorm", None)
    if target is None:
        return False

    def __call__(self, x):                       # noqa: N807 —— 就是要覆蓋 dunder
        dtype = x.dtype
        y = x.astype(mx.float32)
        if self.group_size is not None:
            y = y.reshape(*y.shape[:-1], -1, self.group_size)
            weight = self.weight.reshape(-1, self.group_size)
        else:
            weight = self.weight
        y = y * mx.rsqrt(mx.mean(mx.square(y), axis=-1, keepdims=True) + self.eps)
        y = y * weight.astype(mx.float32)
        return y.reshape(x.shape).astype(dtype)

    target.__call__ = __call__
    return True


def main(argv: list[str] | None = None) -> None:
    argv = list(sys.argv[1:] if argv is None else argv)
    model_path = _model_path_from_argv(argv)
    if model_path is not None:
        try:
            verdict = _needs_uncentered_rmsnorm(model_path)
        except Exception as exc:                 # noqa: BLE001 —— 偵測失敗不能擋啟動
            verdict = None
            print(f"[ccb] RMSNorm 慣例偵測失敗，沿用上游行為：{exc}",
                  file=sys.stderr, flush=True)
        if verdict is True:
            ok = _patch_rmsnorm()
            print(
                "[ccb] 這份 checkpoint 的 norm weight 未 zero-center，"
                + ("已改用 y*w" if ok else "但 patch 套用失敗，輸出可能是亂碼"),
                file=sys.stderr, flush=True)

    sys.argv = ["mlx_vlm.server", *argv]
    runpy.run_module("mlx_vlm.server", run_name="__main__")


if __name__ == "__main__":
    main()
