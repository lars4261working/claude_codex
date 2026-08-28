"""Private JSON-lines tokenizer helper, executed inside the configured MLX venv."""

from __future__ import annotations

import json
import sys


def _token_length(rendered) -> int:
    try:
        ids = rendered["input_ids"]
    except (KeyError, TypeError):
        ids = rendered
    if hasattr(ids, "tolist"):
        ids = ids.tolist()
    if isinstance(ids, list) and ids and isinstance(ids[0], list):
        if len(ids) != 1:
            raise ValueError("tokenizer 回傳非預期 batch")
        ids = ids[0]
    if not isinstance(ids, list):
        raise ValueError("tokenizer 沒有回傳 input_ids")
    return len(ids)


def main() -> int:
    if len(sys.argv) != 2:
        return 2
    from transformers import AutoTokenizer

    tokenizer = AutoTokenizer.from_pretrained(
        sys.argv[1], local_files_only=True, trust_remote_code=False)
    for raw in sys.stdin:
        request_id = None
        try:
            request = json.loads(raw)
            request_id = request.get("id")
            kwargs = dict(request.get("chat_template_kwargs") or {})
            render_args = {
                "conversation": request.get("messages") or [],
                "add_generation_prompt": bool(request.get("add_generation_prompt")),
                "tokenize": True,
                **kwargs,
            }
            tools = request.get("tools") or []
            if tools:
                render_args["tools"] = tools
            rendered = tokenizer.apply_chat_template(**render_args)
            response = {"id": request_id, "ok": True,
                        "tokens": _token_length(rendered)}
        except Exception as exc:  # helper boundary: send a bounded error, stay alive
            response = {"id": request_id, "ok": False,
                        "error": f"{type(exc).__name__}: {str(exc)[:500]}"}
        sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

