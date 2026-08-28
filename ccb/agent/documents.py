"""Bounded structured PDF and Office Open XML inspection/editing.

This module deliberately uses only the standard library. PDF text extraction is
delegated to locally probed Poppler binaries; DOCX/XLSX/PPTX packages are read as
ZIP/XML without extracting members to disk or executing package content.
"""

from __future__ import annotations

import json
import os
import posixpath
import re
import shutil
import subprocess
import tempfile
import zipfile
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from xml.etree import ElementTree as ET


class DocumentError(Exception):
    pass


SUPPORTED = frozenset({".pdf", ".docx", ".xlsx", ".pptx"})
LEGACY = frozenset({".doc", ".xls", ".ppt"})
MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_MEMBERS = 4096
MAX_MEMBER_BYTES = 32 * 1024 * 1024
MAX_EXPANDED_BYTES = 192 * 1024 * 1024
MAX_COMPRESSION_RATIO = 500
MAX_XML_BYTES = 16 * 1024 * 1024
MAX_ITEMS = 1000
MAX_OPERATIONS = 100
MAX_OPERATION_CHARS = 200_000
MAX_PDF_PAGES = 50
PDF_TIMEOUT = 20

_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_S = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
_XML = "http://www.w3.org/XML/1998/namespace"
_CELL_RE = re.compile(r"^([A-Z]{1,3})([1-9][0-9]{0,6})$")


def _check_extension(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in LEGACY:
        raise DocumentError(
            f"舊版 {suffix} 格式不支援；請先另存為 DOCX/XLSX/PPTX。")
    if suffix not in SUPPORTED:
        raise DocumentError("只支援 PDF、DOCX、XLSX、PPTX。")
    return suffix


def _check_file_size(path: Path) -> None:
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise DocumentError(f"無法讀取文件資訊：{exc}") from exc
    if size > MAX_FILE_BYTES:
        raise DocumentError(f"文件大小 {size} bytes，超過 {MAX_FILE_BYTES} bytes 上限。")


def _safe_member_name(name: str) -> bool:
    if not name or "\x00" in name or "\\" in name:
        return False
    pure = PurePosixPath(name)
    return not pure.is_absolute() and ".." not in pure.parts \
        and not (pure.parts and ":" in pure.parts[0])


@contextmanager
def _package(path: Path, required: tuple[str, ...]):
    _check_file_size(path)
    try:
        archive = zipfile.ZipFile(path, "r")
    except (OSError, zipfile.BadZipFile) as exc:
        raise DocumentError(f"不是有效的 Office Open XML package：{exc}") from exc
    try:
        infos = archive.infolist()
        if len(infos) > MAX_MEMBERS:
            raise DocumentError(f"package 有 {len(infos)} 個成員，超過 {MAX_MEMBERS} 上限。")
        seen: set[str] = set()
        expanded = 0
        for info in infos:
            if not _safe_member_name(info.filename):
                raise DocumentError(f"package 含不安全路徑：{info.filename!r}")
            if info.filename in seen:
                raise DocumentError(f"package 含重複成員：{info.filename}")
            seen.add(info.filename)
            if info.flag_bits & 0x1:
                raise DocumentError(f"package 成員已加密：{info.filename}")
            if info.file_size > MAX_MEMBER_BYTES:
                raise DocumentError(f"package 成員過大：{info.filename}")
            expanded += info.file_size
            if expanded > MAX_EXPANDED_BYTES:
                raise DocumentError("package 展開大小超過安全上限。")
            compressed = max(1, info.compress_size)
            if info.file_size > 1_000_000 \
                    and info.file_size / compressed > MAX_COMPRESSION_RATIO:
                raise DocumentError(f"package 成員壓縮比異常：{info.filename}")
        for name in ("[Content_Types].xml", *required):
            if name not in seen:
                raise DocumentError(f"package 缺少必要成員：{name}")
        yield archive
    finally:
        archive.close()


def _xml(archive: zipfile.ZipFile, name: str) -> ET.Element:
    try:
        info = archive.getinfo(name)
    except KeyError as exc:
        raise DocumentError(f"package 缺少 XML：{name}") from exc
    if info.file_size > MAX_XML_BYTES:
        raise DocumentError(f"XML 成員過大：{name}")
    try:
        data = archive.read(info)
    except (OSError, RuntimeError, zipfile.BadZipFile) as exc:
        raise DocumentError(f"無法讀取 {name}：{exc}") from exc
    upper = data[:4096].upper()
    if b"<!DOCTYPE" in upper or b"<!ENTITY" in upper:
        raise DocumentError(f"{name} 含不允許的 DTD/entity。")
    try:
        return ET.fromstring(data)
    except ET.ParseError as exc:
        raise DocumentError(f"XML 格式錯誤（{name}）：{exc}") from exc


def _xml_bytes(root: ET.Element) -> bytes:
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _bounded_items(value, default: int = 300) -> int:
    try:
        return max(1, min(MAX_ITEMS, int(value or default)))
    except (TypeError, ValueError):
        return default


def _paragraph_text(node: ET.Element, text_tag: str) -> str:
    return "".join(child.text or "" for child in node.iter(text_tag))


def _inspect_docx(path: Path, max_items: int) -> dict:
    with _package(path, ("word/document.xml",)) as archive:
        root = _xml(archive, "word/document.xml")
        parent = {child: node for node in root.iter() for child in node}
        table_tag = f"{{{_W}}}tbl"
        paragraph_tag = f"{{{_W}}}p"
        text_tag = f"{{{_W}}}t"
        paragraphs = []
        for node in root.iter(paragraph_tag):
            ancestor = parent.get(node)
            in_table = False
            while ancestor is not None:
                if ancestor.tag == table_tag:
                    in_table = True
                    break
                ancestor = parent.get(ancestor)
            text = _paragraph_text(node, text_tag)
            if text and not in_table:
                paragraphs.append({"paragraph": len(paragraphs) + 1, "text": text})
                if len(paragraphs) >= max_items:
                    break
        tables = []
        for table_no, table in enumerate(root.iter(table_tag), 1):
            rows = []
            for row in table.findall(f"{{{_W}}}tr"):
                cells = []
                for cell in row.findall(f"{{{_W}}}tc"):
                    pieces = [_paragraph_text(p, text_tag)
                              for p in cell.iter(paragraph_tag)]
                    cells.append("\n".join(piece for piece in pieces if piece))
                rows.append(cells)
                if sum(len(item) for item in rows) >= max_items:
                    break
            tables.append({"table": table_no, "rows": rows})
            if len(paragraphs) + sum(len(t["rows"]) for t in tables) >= max_items:
                break
        return {"format": "docx", "paragraphs": paragraphs, "tables": tables,
                "truncated": len(paragraphs) >= max_items}


def _relationships(archive: zipfile.ZipFile, name: str,
                   source_part: str) -> dict[str, str]:
    root = _xml(archive, name)
    base = posixpath.dirname(source_part)
    result: dict[str, str] = {}
    for rel in root.findall(f"{{{_REL}}}Relationship"):
        rel_id = rel.get("Id")
        target = rel.get("Target")
        if not rel_id or not target or rel.get("TargetMode") == "External":
            continue
        if target.startswith("/"):
            resolved = target.lstrip("/")
        else:
            resolved = posixpath.normpath(posixpath.join(base, target))
        if not _safe_member_name(resolved):
            raise DocumentError(f"relationship 目標不安全：{target!r}")
        result[rel_id] = resolved
    return result


def _workbook_sheets(archive: zipfile.ZipFile) -> list[tuple[str, str]]:
    workbook = _xml(archive, "xl/workbook.xml")
    rels = _relationships(archive, "xl/_rels/workbook.xml.rels", "xl/workbook.xml")
    sheets = []
    for node in workbook.iter(f"{{{_S}}}sheet"):
        name = node.get("name") or ""
        rel_id = node.get(f"{{{_R}}}id")
        part = rels.get(rel_id or "")
        if not name or not part:
            raise DocumentError("workbook sheet relationship 不完整。")
        try:
            archive.getinfo(part)
        except KeyError as exc:
            raise DocumentError(f"worksheet 不存在：{part}") from exc
        sheets.append((name, part))
    if not sheets:
        raise DocumentError("workbook 沒有 worksheet。")
    return sheets


def _shared_strings(archive: zipfile.ZipFile) -> list[str]:
    try:
        archive.getinfo("xl/sharedStrings.xml")
    except KeyError:
        return []
    root = _xml(archive, "xl/sharedStrings.xml")
    return ["".join(t.text or "" for t in item.iter(f"{{{_S}}}t"))
            for item in root.findall(f"{{{_S}}}si")]


def _cell_value(cell: ET.Element, shared: list[str]):
    kind = cell.get("t") or "n"
    value_node = cell.find(f"{{{_S}}}v")
    formula_node = cell.find(f"{{{_S}}}f")
    raw = value_node.text if value_node is not None else None
    if kind == "inlineStr":
        value = "".join(t.text or "" for t in cell.iter(f"{{{_S}}}t"))
    elif kind == "s" and raw is not None:
        try:
            value = shared[int(raw)]
        except (ValueError, IndexError):
            value = f"#INVALID_SHARED_STRING:{raw}"
    elif kind == "b":
        value = raw == "1"
    elif kind == "n" and raw is not None:
        try:
            value = int(raw) if re.fullmatch(r"-?[0-9]+", raw) else float(raw)
        except ValueError:
            value = raw
    else:
        value = raw or ""
    result = {"cell": cell.get("r") or "?", "value": value}
    if formula_node is not None:
        result["formula"] = formula_node.text or ""
    return result


def _inspect_xlsx(path: Path, selector: str, max_items: int) -> dict:
    with _package(path, ("xl/workbook.xml", "xl/_rels/workbook.xml.rels")) as archive:
        shared = _shared_strings(archive)
        sheets = _workbook_sheets(archive)
        wanted = {part.strip().casefold() for part in selector.split(",") if part.strip()}
        if wanted:
            sheets = [(name, part) for name, part in sheets if name.casefold() in wanted]
            if not sheets:
                raise DocumentError(f"找不到指定 worksheet：{selector}")
        result = []
        remaining = max_items
        for name, part in sheets:
            root = _xml(archive, part)
            cells = []
            for cell in root.iter(f"{{{_S}}}c"):
                value = _cell_value(cell, shared)
                if value["value"] != "" or "formula" in value:
                    cells.append(value)
                    remaining -= 1
                    if remaining <= 0:
                        break
            result.append({"sheet": name, "cells": cells})
            if remaining <= 0:
                break
        return {"format": "xlsx", "sheets": result, "truncated": remaining <= 0}


def _numeric_parts(names: list[str], pattern: re.Pattern) -> list[tuple[int, str]]:
    found = []
    for name in names:
        match = pattern.fullmatch(name)
        if match:
            found.append((int(match.group(1)), name))
    return sorted(found)


def _parse_range(selector: str, total: int, max_count: int) -> tuple[int, int]:
    if total < 1:
        raise DocumentError("文件沒有可讀頁面。")
    raw = selector.strip()
    if not raw:
        return 1, min(total, max_count)
    match = re.fullmatch(r"\s*(\d+)\s*(?:-\s*(\d+)\s*)?", raw)
    if not match:
        raise DocumentError("範圍請用單一數字或 start-end，例如 2 或 2-8。")
    start = int(match.group(1))
    end = int(match.group(2) or start)
    if start < 1 or end < start or end > total:
        raise DocumentError(f"範圍 {start}-{end} 超出 1-{total}。")
    if end - start + 1 > max_count:
        raise DocumentError(f"一次最多讀 {max_count} 頁/張。")
    return start, end


def _inspect_pptx(path: Path, selector: str, max_items: int) -> dict:
    slide_re = re.compile(r"ppt/slides/slide([0-9]+)\.xml")
    with _package(path, ("ppt/presentation.xml",)) as archive:
        slides = _numeric_parts(archive.namelist(), slide_re)
        start, end = _parse_range(selector, len(slides), min(MAX_PDF_PAGES, max_items))
        output = []
        for number, name in slides[start - 1:end]:
            root = _xml(archive, name)
            paragraphs = []
            for paragraph in root.iter(f"{{{_A}}}p"):
                text = _paragraph_text(paragraph, f"{{{_A}}}t")
                if text:
                    paragraphs.append(text)
            output.append({"slide": number, "paragraphs": paragraphs})
        return {"format": "pptx", "slides": output,
                "selected": f"{start}-{end}", "total_slides": len(slides)}


def _pdf_environment() -> dict[str, str]:
    return {"PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin",
            "LANG": "C", "LC_ALL": "C"}


def _run_pdf(argv: list[str]) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(argv, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, encoding="utf-8", errors="replace",
                              timeout=PDF_TIMEOUT, env=_pdf_environment(), check=False)
    except subprocess.TimeoutExpired as exc:
        raise DocumentError(f"PDF 工具超過 {PDF_TIMEOUT} 秒，已停止。") from exc
    except OSError as exc:
        raise DocumentError(f"無法啟動 PDF 工具：{exc}") from exc


def _inspect_pdf(path: Path, selector: str) -> dict:
    _check_file_size(path)
    pdfinfo = shutil.which("pdfinfo", path=_pdf_environment()["PATH"])
    pdftotext = shutil.which("pdftotext", path=_pdf_environment()["PATH"])
    if not pdfinfo or not pdftotext:
        raise DocumentError("找不到 pdfinfo/pdftotext；請安裝 Poppler。")
    info_result = _run_pdf([pdfinfo, str(path)])
    if info_result.returncode != 0:
        raise DocumentError("pdfinfo 失敗：" + info_result.stderr.strip()[:500])
    metadata = {}
    for line in info_result.stdout.splitlines():
        key, sep, value = line.partition(":")
        if sep:
            metadata[key.strip()] = value.strip()
    if metadata.get("Encrypted", "").lower().startswith("yes"):
        raise DocumentError("PDF 已加密，拒絕讀取。")
    try:
        total = int(metadata.get("Pages") or 0)
    except ValueError as exc:
        raise DocumentError("pdfinfo 沒有提供有效頁數。") from exc
    start, end = _parse_range(selector, total, MAX_PDF_PAGES)
    text_result = _run_pdf([
        pdftotext, "-f", str(start), "-l", str(end), "-layout", "-nopgbrk",
        str(path), "-",
    ])
    if text_result.returncode != 0:
        raise DocumentError("pdftotext 失敗：" + text_result.stderr.strip()[:500])
    safe_metadata = {key: metadata[key] for key in
                     ("Title", "Author", "Subject", "Creator", "Producer",
                      "CreationDate", "ModDate", "Pages", "Page size", "PDF version")
                     if metadata.get(key)}
    return {"format": "pdf", "metadata": safe_metadata,
            "selected_pages": f"{start}-{end}", "total_pages": total,
            "text": text_result.stdout}


def inspect_document(path: Path, *, selector: str = "", max_items=300) -> dict:
    suffix = _check_extension(path)
    maximum = _bounded_items(max_items)
    if suffix == ".pdf":
        return _inspect_pdf(path, selector)
    if suffix == ".docx":
        return _inspect_docx(path, maximum)
    if suffix == ".xlsx":
        return _inspect_xlsx(path, selector, maximum)
    return _inspect_pptx(path, selector, maximum)


def parse_operations(raw: str):
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise DocumentError(f"operations 不是合法 JSON：{exc}") from exc
    if isinstance(value, dict):
        value = value.get("replacements", value.get("cells"))
    if not isinstance(value, list) or not value:
        raise DocumentError("operations 必須是非空 JSON 陣列。")
    if len(value) > MAX_OPERATIONS:
        raise DocumentError(f"一次最多 {MAX_OPERATIONS} 個操作。")
    if len(raw) > MAX_OPERATION_CHARS:
        raise DocumentError("operations 超過安全長度上限。")
    if not all(isinstance(item, dict) for item in value):
        raise DocumentError("operations 每一項都必須是 JSON object。")
    return value


def _set_paragraph_text(nodes: list[ET.Element], text: str) -> None:
    remaining = text
    for index, node in enumerate(nodes):
        original_len = len(node.text or "")
        if index == len(nodes) - 1:
            piece, remaining = remaining, ""
        else:
            piece, remaining = remaining[:original_len], remaining[original_len:]
        node.text = piece
        space_key = f"{{{_XML}}}space"
        if piece.startswith(" ") or piece.endswith(" "):
            node.set(space_key, "preserve")
        else:
            node.attrib.pop(space_key, None)


def _replace_paragraphs(root: ET.Element, paragraph_tag: str, text_tag: str,
                        replacements: list[tuple[str, str]]) -> list[int]:
    counts = [0] * len(replacements)
    for paragraph in root.iter(paragraph_tag):
        nodes = list(paragraph.iter(text_tag))
        if not nodes:
            continue
        original = "".join(node.text or "" for node in nodes)
        updated = original
        for index, (old, new) in enumerate(replacements):
            found = updated.count(old)
            if found:
                updated = updated.replace(old, new)
                counts[index] += found
        if updated != original:
            _set_paragraph_text(nodes, updated)
    return counts


def _replacement_operations(operations: list[dict]) -> list[tuple[str, str]]:
    output = []
    for item in operations:
        old = item.get("old")
        new = item.get("new")
        if not isinstance(old, str) or not old:
            raise DocumentError("每個 replacement 都需要非空字串 old。")
        if not isinstance(new, str):
            raise DocumentError("每個 replacement 都需要字串 new。")
        if old == new:
            raise DocumentError("replacement 的 old 與 new 不可相同。")
        output.append((old, new))
    return output


def _edit_text_package(path: Path, suffix: str,
                       operations: list[dict]) -> tuple[dict[str, bytes], dict]:
    replacements = _replacement_operations(operations)
    required = ("word/document.xml",) if suffix == ".docx" \
        else ("ppt/presentation.xml",)
    modified: dict[str, bytes] = {}
    totals = [0] * len(replacements)
    with _package(path, required) as archive:
        if suffix == ".docx":
            pattern = re.compile(
                r"word/(?:document|header[0-9]+|footer[0-9]+|footnotes|endnotes)\.xml")
            paragraph_tag, text_tag = f"{{{_W}}}p", f"{{{_W}}}t"
        else:
            pattern = re.compile(r"ppt/slides/slide[0-9]+\.xml")
            paragraph_tag, text_tag = f"{{{_A}}}p", f"{{{_A}}}t"
        for name in archive.namelist():
            if not pattern.fullmatch(name):
                continue
            root = _xml(archive, name)
            counts = _replace_paragraphs(root, paragraph_tag, text_tag, replacements)
            if any(counts):
                modified[name] = _xml_bytes(root)
                totals = [left + right for left, right in zip(totals, counts)]
    missing = [replacements[i][0] for i, count in enumerate(totals) if count == 0]
    if missing:
        shown = "、".join(repr(item[:80]) for item in missing[:5])
        raise DocumentError(f"找不到 replacement old：{shown}")
    report = [{"old": old[:120], "count": totals[index]}
              for index, (old, _new) in enumerate(replacements)]
    return modified, {"replacements": report, "parts_changed": len(modified)}


def _column_number(letters: str) -> int:
    value = 0
    for char in letters:
        value = value * 26 + ord(char) - 64
    return value


def _validated_cell(ref: str) -> tuple[str, int, int]:
    value = str(ref or "").strip().upper()
    match = _CELL_RE.fullmatch(value)
    if not match:
        raise DocumentError(f"不是有效 A1 cell：{ref!r}")
    column = _column_number(match.group(1))
    row = int(match.group(2))
    if column > 16384 or row > 1_048_576:
        raise DocumentError(f"cell 超出 Excel 範圍：{value}")
    return value, row, column


def _find_or_create_cell(root: ET.Element, ref: str, row_no: int,
                         column_no: int) -> ET.Element:
    sheet_data = root.find(f"{{{_S}}}sheetData")
    if sheet_data is None:
        sheet_data = ET.SubElement(root, f"{{{_S}}}sheetData")
    row = next((item for item in sheet_data.findall(f"{{{_S}}}row")
                if int(item.get("r") or 0) == row_no), None)
    if row is None:
        row = ET.Element(f"{{{_S}}}row", {"r": str(row_no)})
        inserted = False
        for index, existing in enumerate(sheet_data.findall(f"{{{_S}}}row")):
            if int(existing.get("r") or 0) > row_no:
                sheet_data.insert(index, row)
                inserted = True
                break
        if not inserted:
            sheet_data.append(row)
    cell = next((item for item in row.findall(f"{{{_S}}}c")
                 if (item.get("r") or "").upper() == ref), None)
    if cell is None:
        cell = ET.Element(f"{{{_S}}}c", {"r": ref})
        inserted = False
        for index, existing in enumerate(row.findall(f"{{{_S}}}c")):
            existing_ref = existing.get("r") or "A1"
            match = _CELL_RE.fullmatch(existing_ref.upper())
            existing_col = _column_number(match.group(1)) if match else 0
            if existing_col > column_no:
                row.insert(index, cell)
                inserted = True
                break
        if not inserted:
            row.append(cell)
    return cell


def _clear_cell_value(cell: ET.Element) -> None:
    for child in list(cell):
        if child.tag in (f"{{{_S}}}f", f"{{{_S}}}v", f"{{{_S}}}is"):
            cell.remove(child)
    cell.attrib.pop("t", None)


def _write_cell(cell: ET.Element, operation: dict) -> None:
    _clear_cell_value(cell)
    if "formula" in operation:
        formula = operation.get("formula")
        if not isinstance(formula, str) or not formula.strip():
            raise DocumentError("formula 必須是非空字串。")
        ET.SubElement(cell, f"{{{_S}}}f").text = formula.lstrip("=")
        return
    value = operation.get("value")
    if value is None:
        return
    if isinstance(value, bool):
        cell.set("t", "b")
        ET.SubElement(cell, f"{{{_S}}}v").text = "1" if value else "0"
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        ET.SubElement(cell, f"{{{_S}}}v").text = str(value)
    elif isinstance(value, str):
        cell.set("t", "inlineStr")
        inline = ET.SubElement(cell, f"{{{_S}}}is")
        text = ET.SubElement(inline, f"{{{_S}}}t")
        text.text = value
        if value.startswith(" ") or value.endswith(" "):
            text.set(f"{{{_XML}}}space", "preserve")
    else:
        raise DocumentError("XLSX value 只接受 string、number、boolean 或 null。")


def _edit_xlsx(path: Path, operations: list[dict]) -> tuple[dict[str, bytes], dict]:
    with _package(path, ("xl/workbook.xml", "xl/_rels/workbook.xml.rels")) as archive:
        sheets = dict(_workbook_sheets(archive))
        grouped: dict[str, list[tuple[str, int, int, dict]]] = {}
        report = []
        for item in operations:
            sheet = item.get("sheet")
            if not isinstance(sheet, str) or sheet not in sheets:
                raise DocumentError(f"找不到 worksheet：{sheet!r}")
            ref, row_no, column_no = _validated_cell(item.get("cell"))
            if "value" not in item and "formula" not in item:
                raise DocumentError(f"{sheet}!{ref} 需要 value 或 formula。")
            grouped.setdefault(sheet, []).append((ref, row_no, column_no, item))
            report.append(f"{sheet}!{ref}")
        modified: dict[str, bytes] = {}
        for sheet, changes in grouped.items():
            part = sheets[sheet]
            root = _xml(archive, part)
            for ref, row_no, column_no, item in changes:
                cell = _find_or_create_cell(root, ref, row_no, column_no)
                _write_cell(cell, item)
            modified[part] = _xml_bytes(root)
    return modified, {"cells_changed": report, "parts_changed": len(modified)}


def _write_package(source: Path, destination: Path,
                   modified: dict[str, bytes], required: tuple[str, ...]) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
                dir=destination.parent, prefix=f".{destination.name}.",
                suffix=".ccb-document", delete=False) as handle:
            temporary = Path(handle.name)
        with _package(source, required) as archive, \
                zipfile.ZipFile(temporary, "w") as output:
            for info in archive.infolist():
                data = modified.get(info.filename)
                if data is None:
                    data = archive.read(info)
                output.writestr(info, data)
        with temporary.open("rb") as handle:
            os.fsync(handle.fileno())
        with _package(temporary, required):
            pass
        os.link(temporary, destination)
        try:
            directory_fd = os.open(destination.parent, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        except OSError:
            pass
    except FileExistsError as exc:
        raise DocumentError(f"輸出檔已存在：{destination}") from exc
    except (OSError, zipfile.BadZipFile) as exc:
        raise DocumentError(f"寫入 Office package 失敗：{exc}") from exc
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


def edit_document(source: Path, destination: Path,
                  operations: list[dict]) -> dict:
    suffix = _check_extension(source)
    if suffix == ".pdf":
        raise DocumentError("PDF 修改尚未支援；此工具不會建立假輸出。")
    if destination.suffix.lower() != suffix:
        raise DocumentError(f"輸出副檔名必須同為 {suffix}。")
    if source.resolve() == destination.resolve():
        raise DocumentError("輸出路徑不可與來源相同。")
    if destination.exists():
        raise DocumentError(f"輸出檔已存在：{destination}")
    if suffix in (".docx", ".pptx"):
        modified, report = _edit_text_package(source, suffix, operations)
        required = ("word/document.xml",) if suffix == ".docx" \
            else ("ppt/presentation.xml",)
    else:
        modified, report = _edit_xlsx(source, operations)
        required = ("xl/workbook.xml", "xl/_rels/workbook.xml.rels")
    if not modified:
        raise DocumentError("操作沒有產生任何可寫入的變更。")
    _write_package(source, destination, modified, required)
    return {"format": suffix.lstrip("."), "output": str(destination), **report}
