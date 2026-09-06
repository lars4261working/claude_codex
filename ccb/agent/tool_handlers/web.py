"""Controlled Web tools and anchored no-overwrite downloads."""

from __future__ import annotations

from pathlib import Path
from typing import Callable
from typing import TYPE_CHECKING
import os
import re
import secrets
import stat
import tempfile

from ..sandbox import NEED_WRITE, PERMISSION_LEVELS, ToolError, Workspace
from .. import web as web_mod
from ._shared import (
    _arg,
    _require,
    _as_int,
    _provenance_store,
)

if TYPE_CHECKING:
    from ..tools import ToolContext


def _web_domains(args: dict) -> list[str]:
    """把模型友善的逗號字串轉成 provider 的 domain allowlist。"""
    raw = _arg(args, "domains")
    return [part.strip() for part in re.split(r"[,，\n]+", raw)
            if part.strip()]


def _web_cancel(ctx: ToolContext) -> Callable[[], bool]:
    return ctx.should_stop or (lambda: False)


def _do_web_search(ctx: ToolContext, args: dict) -> str:
    query = _require(args, "query")
    limit = _as_int(args, "max_results", 5, 1, web_mod.SEARCH_MAX_RESULTS)
    try:
        results = web_mod.search_duckduckgo(
            query, domains=_web_domains(args), limit=limit,
            cancel=_web_cancel(ctx))
    except web_mod.WebError as exc:
        raise ToolError(f"Web 搜尋失敗（{exc.code}）：{exc}") from exc
    lines = []
    for index, result in enumerate(results, start=1):
        lines.append(f"R{index}　{result.title}\nURL: {result.url}")
        if result.snippet:
            lines.append(f"摘要: {result.snippet}")
    return ("搜尋候選（R 編號不是引用來源；回答前必須用 read_webpage 實際讀取）：\n"
            + web_mod.delimit_untrusted_content("\n".join(lines)))


def _do_read_webpage(ctx: ToolContext, args: dict) -> str:
    url = _require(args, "url")
    max_chars = _as_int(args, "max_chars", 12_000, 1_000, 30_000)
    try:
        page = web_mod.fetch_page(
            url, max_chars=max_chars, cancel=_web_cancel(ctx))
    except web_mod.WebError as exc:
        raise ToolError(f"讀取網頁失敗（{exc.code}）：{exc}") from exc

    existing = next((item for item in ctx.sources
                     if item.get("url") == page.url), None)
    if existing is None:
        source_id = f"S{len(ctx.sources) + 1}"
        existing = {"source_id": source_id, "url": page.url,
                    "title": page.title or page.url}
        ctx.sources.append(existing)
    source_id = str(existing["source_id"])
    ctx.set_event_details(source_id=source_id, url=page.url,
                          content_type=page.content_type,
                          byte_count=page.byte_count)
    # title 是外部資料，PageResult.untrusted_text 已把它和正文一起包進邊界；
    # boundary 外只留下核心驗證過、沒有換行的 URL 與數值 metadata。
    meta = (f"來源 {source_id}\n最終 URL: {page.url}\n"
            f"Content-Type: {page.content_type}；bytes={page.byte_count}"
            + ("；正文已截斷" if page.truncated else ""))
    return meta + "\n\n" + page.untrusted_text


def _safe_dir_open_flags() -> int:
    """Flags used for every restricted download directory hop.

    Downloads are the only file tool that waits on an untrusted network between
    resolving the destination and writing it.  Re-resolving a pathname after
    that wait is vulnerable to a parent-directory symlink swap, so restricted
    writes walk from an already-open workspace root with openat-style calls.
    """
    if not hasattr(os, "O_DIRECTORY") or not hasattr(os, "O_NOFOLLOW"):
        raise ToolError("這個平台缺少安全的目錄寫入能力，已拒絕保存下載檔。")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    if hasattr(os, "O_CLOEXEC"):
        flags |= os.O_CLOEXEC
    return flags


def _open_workspace_root_fd(workspace: Workspace) -> int:
    """Pin the validated workspace directory before the network request."""
    try:
        return os.open(workspace.root, _safe_dir_open_flags())
    except OSError as exc:
        raise ToolError(f"無法鎖定專案根目錄以安全保存下載檔：{exc}") from exc


def _open_download_parent_fd(root_fd: int, workspace: Workspace,
                             path: Path) -> tuple[int, str]:
    """Open/create ``path.parent`` without ever following a symlink.

    The returned descriptor owns a reference to the actual parent directory;
    renaming or replacing a pathname after this function returns cannot redirect
    the subsequent temp-file creation or hard-link publish outside the workspace.
    """
    try:
        relative = path.relative_to(workspace.root)
    except ValueError as exc:  # Defence in depth; Workspace.resolve checked this.
        raise ToolError("下載目的地不在專案根目錄內。") from exc
    if not relative.parts or relative.name in {"", ".", ".."}:
        raise ToolError("下載目的地必須包含檔名。")

    current_fd = os.dup(root_fd)
    flags = _safe_dir_open_flags()
    try:
        for component in relative.parts[:-1]:
            try:
                child_fd = os.open(component, flags, dir_fd=current_fd)
            except FileNotFoundError:
                try:
                    os.mkdir(component, 0o755, dir_fd=current_fd)
                except FileExistsError:
                    # Another actor won the create race.  The O_NOFOLLOW open
                    # below decides whether what appeared is a safe directory.
                    pass
                child_fd = os.open(component, flags, dir_fd=current_fd)
            os.close(current_fd)
            current_fd = child_fd
        return current_fd, relative.name
    except OSError as exc:
        os.close(current_fd)
        raise ToolError(
            f"下載目的目錄在等待期間改變，已拒絕保存：{exc}") from exc


def _publish_restricted_download(root_fd: int, ctx: ToolContext,
                                 raw_path: str, path: Path,
                                 body: bytes) -> None:
    """Atomically create a new workspace file using directory descriptors."""
    parent_fd: int | None = None
    temp_name: str | None = None
    published = False
    validated = False
    try:
        parent_fd, target_name = _open_download_parent_fd(
            root_fd, ctx.workspace, path)
        create_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if hasattr(os, "O_NOFOLLOW"):
            create_flags |= os.O_NOFOLLOW
        if hasattr(os, "O_CLOEXEC"):
            create_flags |= os.O_CLOEXEC

        temp_fd: int | None = None
        for _ in range(16):
            candidate = f".ccb-download-{secrets.token_hex(12)}"
            try:
                temp_fd = os.open(
                    candidate, create_flags, 0o600, dir_fd=parent_fd)
            except FileExistsError:
                continue
            temp_name = candidate
            break
        if temp_fd is None:
            raise ToolError("無法建立不衝突的暫存下載檔。")

        with os.fdopen(temp_fd, "wb") as handle:
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())

        # Both names are relative to the pinned parent descriptor.  hard-link
        # publish is an atomic create and never overwrites an existing target.
        os.link(temp_name, target_name,
                src_dir_fd=parent_fd, dst_dir_fd=parent_fd,
                follow_symlinks=False)
        published = True

        # Avoid a false success if the visible path was renamed/replaced after
        # its parent descriptor was opened.  The artifact users see must be the
        # exact inode we just published through the pinned descriptor.
        visible = ctx.workspace.resolve(
            raw_path, must_exist=True, must_be_file=True, for_write=True)
        if visible != path:
            raise ToolError("下載目的路徑在保存期間改變，已中止。")
        anchored_stat = os.stat(
            target_name, dir_fd=parent_fd, follow_symlinks=False)
        visible_stat = os.stat(visible, follow_symlinks=False)
        if (not stat.S_ISREG(anchored_stat.st_mode)
                or (anchored_stat.st_dev, anchored_stat.st_ino)
                != (visible_stat.st_dev, visible_stat.st_ino)):
            raise ToolError("下載目的檔案在保存期間被替換，已中止。")
        validated = True
    except FileExistsError as exc:
        raise ToolError(
            f"{ctx.workspace.display(path)} 在下載期間被建立；為避免覆寫已中止。") from exc
    except ToolError:
        raise
    except OSError as exc:
        raise ToolError(f"保存下載檔失敗：{exc}") from exc
    finally:
        if parent_fd is not None:
            if published and not validated:
                # A validation failure must not leave a completed artifact under
                # a renamed directory.  Ignore cleanup races; the write itself
                # was still confined to the pinned workspace directory.
                try:
                    os.unlink(target_name, dir_fd=parent_fd)
                except OSError:
                    pass
            if temp_name is not None:
                try:
                    os.unlink(temp_name, dir_fd=parent_fd)
                except OSError:
                    pass
            os.close(parent_fd)


def _do_download_file(ctx: ToolContext, args: dict) -> str:
    ctx.workspace.require(NEED_WRITE, "下載檔案")
    url = _require(args, "url")
    raw_path = _require(args, "path")
    path = ctx.workspace.resolve(raw_path, for_write=True)
    if path.exists():
        raise ToolError(f"{ctx.workspace.display(path)} 已存在；download_file 不會覆寫檔案。")
    expected = _arg(args, "expected_sha256").strip().lower()
    if expected and not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise ToolError("expected_sha256 必須是 64 個十六進位字元。")
    max_bytes = _as_int(
        args, "max_bytes", web_mod.DOWNLOAD_DEFAULT_MAX_BYTES, 1,
        web_mod.DOWNLOAD_HARD_MAX_BYTES)
    root_fd: int | None = None
    if ctx.workspace.level < PERMISSION_LEVELS["full-access"]:
        root_fd = _open_workspace_root_fd(ctx.workspace)
    try:
        try:
            response = web_mod.fetch_binary(
                url, max_bytes=max_bytes, cancel=_web_cancel(ctx))
        except web_mod.WebError as exc:
            raise ToolError(f"下載失敗（{exc.code}）：{exc}") from exc
        if expected and response.sha256 != expected:
            raise ToolError(
                f"SHA-256 不符；預期 {expected}，實際 {response.sha256}。沒有留下檔案。")

        if root_fd is not None:
            _publish_restricted_download(
                root_fd, ctx, raw_path, path, response.body)
        else:
            # full-access explicitly removes the workspace boundary.  Keep the
            # portable pathname implementation for destinations outside root.
            temp_path: Path | None = None
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(
                        mode="wb", dir=path.parent, prefix=f".{path.name}.",
                        suffix=".ccb-download", delete=False) as handle:
                    temp_path = Path(handle.name)
                    handle.write(response.body)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.link(temp_path, path)
            except FileExistsError as exc:
                raise ToolError(
                    f"{ctx.workspace.display(path)} 在下載期間被建立；為避免覆寫已中止。") from exc
            except OSError as exc:
                raise ToolError(f"保存下載檔失敗：{exc}") from exc
            finally:
                if temp_path is not None:
                    try:
                        temp_path.unlink(missing_ok=True)
                    except OSError:
                        pass
    finally:
        if root_fd is not None:
            os.close(root_fd)

    ctx.set_event_details(path=str(path), artifact=str(path), changed=True,
                          content_type=response.content_type,
                          byte_count=response.byte_count,
                          sha256=response.sha256)
    # 邊界要跟著資料走：記下這個路徑是從哪個 URL 來的，之後 read_file 讀到它
    # 才知道要把內容當成外部資料。記不起來是降級，不是失敗——檔案已經好好地
    # 落地了，不能因為記錄寫不進去就把成功的下載說成失敗。
    store = _provenance_store(ctx)
    record = store.record(path, url=url, tool="download_file")
    trace = ("" if record is not None else
             f"\n注意：這個檔案的來源沒記起來（{store.degraded}），"
             "之後讀它不會自動標示成外部資料。")
    return (f"已下載 {ctx.workspace.display(path)}（{response.byte_count} bytes；"
            f"Content-Type={response.content_type or '未提供'}；"
            f"SHA-256={response.sha256}）。檔案未解壓、未執行。" + trace)
