"""Synthetic, dependency-free fixtures for structured document tools."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ccb.agent import documents
from ccb.agent.sandbox import Workspace
from ccb.agent.tools import ToolContext, available_tools, execute, select_tools_for_task


CONTENT_TYPES = b'<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>'


def _zip(path: Path, members: dict[str, bytes]) -> None:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", CONTENT_TYPES)
        for name, data in members.items():
            archive.writestr(name, data)


def make_docx(path: Path) -> None:
    _zip(path, {
        "word/document.xml": b'''<?xml version="1.0"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
 <w:body>
  <w:p><w:r><w:t>Hello </w:t></w:r><w:r><w:t>World</w:t></w:r></w:p>
  <w:tbl><w:tr><w:tc><w:p><w:r><w:t>Cell value</w:t></w:r></w:p></w:tc></w:tr></w:tbl>
 </w:body>
</w:document>''',
        "custom.bin": b"preserve-me",
    })


def make_xlsx(path: Path) -> None:
    _zip(path, {
        "xl/workbook.xml": b'''<?xml version="1.0"?>
<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
 xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
 <sheets><sheet name="Data" sheetId="1" r:id="rId1"/></sheets>
</workbook>''',
        "xl/_rels/workbook.xml.rels": b'''<?xml version="1.0"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
 <Relationship Id="rId1" Type="worksheet" Target="worksheets/sheet1.xml"/>
</Relationships>''',
        "xl/sharedStrings.xml": b'''<?xml version="1.0"?>
<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
 <si><t>Hello</t></si>
</sst>''',
        "xl/worksheets/sheet1.xml": b'''<?xml version="1.0"?>
<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
 <sheetData><row r="1"><c r="A1" t="s"><v>0</v></c>
 <c r="B1"><f>1+2</f><v>3</v></c></row></sheetData>
</worksheet>''',
        "custom.bin": b"preserve-me",
    })


def make_pptx(path: Path) -> None:
    slide = lambda text: f'''<?xml version="1.0"?>
<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"
 xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">
 <p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>{text}</a:t></a:r></a:p>
 </p:txBody></p:sp></p:spTree></p:cSld>
</p:sld>'''.encode()
    _zip(path, {
        "ppt/presentation.xml": b'''<?xml version="1.0"?>
<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"/>''',
        "ppt/slides/slide1.xml": slide("First slide"),
        "ppt/slides/slide2.xml": slide("Second slide"),
        "custom.bin": b"preserve-me",
    })


def make_pdf(path: Path, text: str = "Hello PDF") -> None:
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        (f"<< /Length {len(text) + 33} >>\nstream\nBT /F1 18 Tf 72 720 Td "
         f"({text}) Tj ET\nendstream").encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    data = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for number, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data.extend(f"{number} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = len(data)
    data.extend(f"xref\n0 {len(objects) + 1}\n".encode())
    data.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        data.extend(f"{offset:010d} 00000 n \n".encode())
    data.extend((f"trailer << /Size {len(objects) + 1} /Root 1 0 R >>\n"
                 f"startxref\n{xref}\n%%EOF\n").encode())
    path.write_bytes(data)


class StructuredInspectionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ccb-doc-"))

    def test_docx_paragraphs_and_tables(self):
        path = self.tmp / "sample.docx"
        make_docx(path)
        result = documents.inspect_document(path)
        self.assertEqual(result["paragraphs"][0]["text"], "Hello World")
        self.assertEqual(result["tables"][0]["rows"], [["Cell value"]])

    def test_xlsx_shared_string_formula_and_sheet_selector(self):
        path = self.tmp / "sample.xlsx"
        make_xlsx(path)
        result = documents.inspect_document(path, selector="Data")
        cells = result["sheets"][0]["cells"]
        self.assertEqual(cells[0], {"cell": "A1", "value": "Hello"})
        self.assertEqual(cells[1]["formula"], "1+2")
        with self.assertRaises(documents.DocumentError):
            documents.inspect_document(path, selector="Missing")

    def test_pptx_numeric_slide_order_and_range(self):
        path = self.tmp / "sample.pptx"
        make_pptx(path)
        result = documents.inspect_document(path, selector="2")
        self.assertEqual(result["slides"], [
            {"slide": 2, "paragraphs": ["Second slide"]},
        ])

    def test_pdf_metadata_and_text(self):
        if not shutil.which("pdfinfo") or not shutil.which("pdftotext"):
            self.skipTest("Poppler unavailable")
        path = self.tmp / "sample.pdf"
        make_pdf(path)
        result = documents.inspect_document(path, selector="1")
        self.assertEqual(result["total_pages"], 1)
        self.assertIn("Hello PDF", result["text"])

    def test_encrypted_pdf_is_rejected_before_text_extraction(self):
        path = self.tmp / "encrypted.pdf"
        path.write_bytes(b"%PDF-1.4")
        info = subprocess.CompletedProcess(
            ["pdfinfo"], 0, stdout="Pages: 2\nEncrypted: yes\n", stderr="")
        with mock.patch.object(documents.shutil, "which", return_value="/bin/tool"), \
                mock.patch.object(documents, "_run_pdf", return_value=info) as run:
            with self.assertRaisesRegex(documents.DocumentError, "已加密"):
                documents.inspect_document(path)
        self.assertEqual(run.call_count, 1)

    def test_traversal_member_is_rejected(self):
        path = self.tmp / "bad.docx"
        _zip(path, {"word/document.xml": b"<x/>", "../escape": b"x"})
        with self.assertRaisesRegex(documents.DocumentError, "不安全路徑"):
            documents.inspect_document(path)

    def test_member_size_limit_is_enforced(self):
        path = self.tmp / "large.docx"
        _zip(path, {"word/document.xml": b"<x>1234567890</x>"})
        with mock.patch.object(documents, "MAX_MEMBER_BYTES", 8):
            with self.assertRaisesRegex(documents.DocumentError, "成員過大"):
                documents.inspect_document(path)

    def test_malformed_xml_is_rejected(self):
        path = self.tmp / "bad.docx"
        _zip(path, {"word/document.xml": b"<not-closed>"})
        with self.assertRaisesRegex(documents.DocumentError, "XML 格式錯誤"):
            documents.inspect_document(path)

    def test_legacy_format_has_actionable_error(self):
        path = self.tmp / "old.doc"
        path.write_bytes(b"legacy")
        with self.assertRaisesRegex(documents.DocumentError, "另存為"):
            documents.inspect_document(path)


class StructuredEditTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ccb-doc-edit-"))

    def test_docx_cross_run_replacement_preserves_other_members_and_source(self):
        source, output = self.tmp / "in.docx", self.tmp / "out.docx"
        make_docx(source)
        before = source.read_bytes()
        report = documents.edit_document(
            source, output, [{"old": "Hello World", "new": "Good day"}])
        self.assertEqual(report["replacements"][0]["count"], 1)
        self.assertEqual(source.read_bytes(), before)
        self.assertEqual(documents.inspect_document(output)["paragraphs"][0]["text"],
                         "Good day")
        with zipfile.ZipFile(output) as archive:
            self.assertEqual(archive.read("custom.bin"), b"preserve-me")

    def test_pptx_replacement(self):
        source, output = self.tmp / "in.pptx", self.tmp / "out.pptx"
        make_pptx(source)
        documents.edit_document(
            source, output, [{"old": "Second slide", "new": "Updated"}])
        slides = documents.inspect_document(output)["slides"]
        self.assertEqual(slides[1]["paragraphs"], ["Updated"])

    def test_xlsx_typed_cells_and_formula(self):
        source, output = self.tmp / "in.xlsx", self.tmp / "out.xlsx"
        make_xlsx(source)
        documents.edit_document(source, output, [
            {"sheet": "Data", "cell": "B2", "value": 42},
            {"sheet": "Data", "cell": "C2", "value": " text "},
            {"sheet": "Data", "cell": "D2", "value": True},
            {"sheet": "Data", "cell": "E2", "formula": "=B2*2"},
        ])
        cells = {item["cell"]: item
                 for item in documents.inspect_document(output)["sheets"][0]["cells"]}
        self.assertEqual(cells["B2"]["value"], 42)
        self.assertEqual(cells["C2"]["value"], " text ")
        self.assertIs(cells["D2"]["value"], True)
        self.assertEqual(cells["E2"]["formula"], "B2*2")

    def test_missing_replacement_creates_no_output(self):
        source, output = self.tmp / "in.docx", self.tmp / "out.docx"
        make_docx(source)
        with self.assertRaisesRegex(documents.DocumentError, "找不到"):
            documents.edit_document(
                source, output, [{"old": "Absent", "new": "value"}])
        self.assertFalse(output.exists())

    def test_existing_output_and_pdf_edit_are_refused(self):
        source, output = self.tmp / "in.docx", self.tmp / "out.docx"
        make_docx(source)
        output.write_bytes(b"mine")
        with self.assertRaisesRegex(documents.DocumentError, "已存在"):
            documents.edit_document(
                source, output, [{"old": "Hello", "new": "Hi"}])
        pdf = self.tmp / "x.pdf"
        pdf.write_bytes(b"%PDF")
        with self.assertRaisesRegex(documents.DocumentError, "PDF 修改尚未支援"):
            documents.edit_document(pdf, self.tmp / "y.pdf", [{}])


class DocumentToolTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ccb-doc-tool-"))
        self.source = self.tmp / "in.docx"
        make_docx(self.source)

    def test_read_only_permission_exposes_only_reader(self):
        names = {spec.name for spec in available_tools(
            Workspace(self.tmp, permission="read-only"))}
        self.assertIn("read_document", names)
        self.assertNotIn("edit_document", names)

    def test_edit_requires_read_then_records_mutation(self):
        ctx = ToolContext(Workspace(self.tmp, permission="workspace-write"))
        output = self.tmp / "out.docx"
        args = {"path": str(self.source), "output_path": str(output),
                "operations": json.dumps([{"old": "Hello World", "new": "Hi"}])}
        text, failed = execute(ctx, "edit_document", args)
        self.assertTrue(failed)
        self.assertIn("read_document", text)
        _text, failed = execute(ctx, "read_document", {"path": str(self.source)})
        self.assertFalse(failed)
        text, failed = execute(ctx, "edit_document", args)
        self.assertFalse(failed, text)
        self.assertTrue(output.is_file())
        self.assertTrue(ctx.events[-1].changed)
        self.assertEqual(ctx.events[-1].artifact, str(output.resolve()))

    def test_document_routing_is_minimal(self):
        specs = available_tools(Workspace(self.tmp, permission="workspace-write"))
        pack, chosen = select_tools_for_task(specs, "請修改 report.docx 並另存新檔")
        names = {spec.name for spec in chosen}
        self.assertEqual(pack, "document-write")
        self.assertTrue({"read_document", "edit_document"} <= names)
        self.assertNotIn("run_bash", names)
        read_pack, read_chosen = select_tools_for_task(specs, "請讀取 report.pdf 第 2 頁")
        self.assertEqual(read_pack, "document-read")
        self.assertIn("read_document", {spec.name for spec in read_chosen})
        self.assertNotIn("edit_document", {spec.name for spec in read_chosen})


if __name__ == "__main__":
    unittest.main()
