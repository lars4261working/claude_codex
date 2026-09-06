"""Bounded document readers and protected document editing."""

from __future__ import annotations

from typing import TYPE_CHECKING
import json

from ..sandbox import NEED_WRITE, ToolError
from .. import documents as documents_mod
from ._shared import (
    _arg,
    _require,
    _as_int,
)

if TYPE_CHECKING:
    from ..tools import ToolContext


def _do_read_document(ctx: ToolContext, args: dict) -> str:
    ws = ctx.workspace
    path = ws.resolve(_require(args, "path"), must_exist=True, must_be_file=True)
    selector = _arg(args, "selector").strip()
    max_items = _as_int(args, "max_items", 300, 1, documents_mod.MAX_ITEMS)
    try:
        result = documents_mod.inspect_document(
            path, selector=selector, max_items=max_items)
    except documents_mod.DocumentError as exc:
        raise ToolError(f"文件讀取失敗：{exc}") from exc
    try:
        ctx.read_files[str(path)] = path.stat().st_mtime
    except OSError as exc:
        raise ToolError(f"文件在讀取後消失：{exc}") from exc
    ctx.set_event_details(path=str(path))
    return (f"{ws.display(path)} 的結構化內容：\n"
            + json.dumps(result, ensure_ascii=False, indent=2))


def _do_edit_document(ctx: ToolContext, args: dict) -> str:
    ws = ctx.workspace
    ws.require(NEED_WRITE, "修改 Office 文件")
    source = ws.resolve(_require(args, "path"), must_exist=True, must_be_file=True)
    destination = ws.resolve(_require(args, "output_path"), for_write=True)
    ctx.guard_mutation([destination], compare=[source, destination])
    if str(source) not in ctx.read_files:
        raise ToolError(
            f"{ws.display(source)} 尚未在這回合用 read_document 檢查過；"
            "先讀取結構再修改，避免覆寫錯誤內容。")
    try:
        if source.stat().st_mtime != ctx.read_files[str(source)]:
            raise ToolError("來源文件在讀取後已被其他程式修改；請重新 read_document。")
    except OSError as exc:
        raise ToolError(f"無法重新確認來源文件：{exc}") from exc
    if destination.exists():
        raise ToolError(f"{ws.display(destination)} 已存在；edit_document 不會覆寫檔案。")
    # The destination is the owned mutation target; both source and destination
    # are version-compared so a source replacement or absent-then-created output
    # cannot slip through after read_document.
    ctx.guard_mutation([destination], compare=[source, destination])
    try:
        operations = documents_mod.parse_operations(_require(args, "operations"))
        report = documents_mod.edit_document(source, destination, operations)
    except documents_mod.DocumentError as exc:
        raise ToolError(f"文件修改失敗：{exc}") from exc
    try:
        ctx.read_files[str(destination)] = destination.stat().st_mtime
    except OSError as exc:
        raise ToolError(f"文件寫入後無法驗證：{exc}") from exc
    ctx.refresh_mutation([source, destination])
    ctx.set_event_details(path=str(destination), artifact=str(destination), changed=True)
    return (f"已建立 {ws.display(destination)}；來源 {ws.display(source)} 未變更。\n"
            + json.dumps(report, ensure_ascii=False, indent=2))
