"""量 1.6 字元/token 這個假設在真實素材上差多少。只載 tokenizer，不載權重。"""
import json, sys
from pathlib import Path
from transformers import AutoTokenizer

MODEL = Path("/Users/lars/Desktop/LLM類/LLM/Qwen3.8-27B")
ROOT = Path("/Users/lars/Desktop/LLM類/claude_codex")

tok = AutoTokenizer.from_pretrained(str(MODEL), trust_remote_code=True)

def sample(paths, limit=60_000):
    out = []
    total = 0
    for p in paths:
        try:
            text = (ROOT / p).read_text(encoding="utf-8")
        except OSError:
            continue
        out.append(text)
        total += len(text)
        if total >= limit:
            break
    return "\n".join(out)[:limit]

cases = {
    "cjk-prose": sample(["README.md", "docs/USAGE.md", "docs/ARCHITECTURE.md"]),
    "code-python": sample(["ccb/agent/loop.py", "ccb/chat/controller.py",
                           "ccb/agent/tools.py"]),
    "mixed-code-with-cjk-comments": sample(["ccb/agent/budget.py",
                                            "ccb/agent/tool_output.py",
                                            "ccb/agent/limits.py"]),
}

print(f"{'case':<32} {'chars':>8} {'tokens':>8} {'chars/token':>12} {'vs 1.6':>10}")
results = {}
for name, text in cases.items():
    if not text:
        continue
    n_chars = len(text)
    n_tokens = len(tok.encode(text))
    ratio = n_chars / n_tokens
    err = (1.6 - ratio) / ratio * 100
    results[name] = {"chars": n_chars, "tokens": n_tokens,
                     "chars_per_token": round(ratio, 3),
                     "assumption_error_percent": round(err, 1),
                     "tokens_if_assumed_1_6": int(n_chars / 1.6)}
    print(f"{name:<32} {n_chars:>8,} {n_tokens:>8,} {ratio:>12.3f} {err:>9.1f}%")

Path(sys.argv[1]).write_text(json.dumps(results, indent=2, ensure_ascii=False),
                             encoding="utf-8")
