"""Image tool facade over the host-owned inference workflow."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..sandbox import ToolError
from ._shared import (
    _arg,
)

if TYPE_CHECKING:
    from ..tools import ToolContext


def _do_generate_image(ctx: ToolContext, args: dict) -> str:
    prompt = _arg(args, "prompt").strip()
    if not prompt:
        raise ToolError("generate_image 需要 prompt：要畫什麼")
    if ctx.image is None:
        raise ToolError("這個回合不能生圖。請告訴使用者可以自己打 "
                        "`/image <描述>`，或切到 /codex 用它的 imagegen")
    return ctx.image(prompt, _arg(args, "text_mode"),
                     _arg(args, "edit_source"),
                     _arg(args, "mask_image_index"))
