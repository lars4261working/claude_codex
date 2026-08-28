# qwen-structured-documents Specification

## Purpose
Define bounded, format-aware inspection of PDF and Office Open XML documents and
safe creation of distinct edited Office packages.

## Requirements

### Requirement: Bounded structured document inspection
The system SHALL provide one structured read tool for PDF, DOCX, XLSX, and PPTX files inside the active read scope and SHALL return format-aware structure rather than raw binary data.

#### Scenario: PDF page inspection
- **WHEN** the user requests a valid bounded page range from an unencrypted PDF and local PDF helpers are available
- **THEN** the tool returns metadata and layout-preserving text for only that range

#### Scenario: DOCX inspection
- **WHEN** a valid DOCX is inspected
- **THEN** the tool returns ordered paragraph and table text with stable location labels

#### Scenario: XLSX inspection
- **WHEN** a valid XLSX is inspected
- **THEN** the tool returns sheet names and bounded cell values, formulas, and coordinates

#### Scenario: PPTX inspection
- **WHEN** a valid PPTX is inspected
- **THEN** the tool returns numerically ordered slides and paragraph text with stable location labels

### Requirement: Safe Office Open XML handling
The system MUST reject unsupported extensions, encrypted PDFs, path-traversing archive members, excessive member counts, excessive expanded sizes, oversized XML parts, and malformed package relationships before returning success.

#### Scenario: Zip bomb candidate
- **WHEN** an Office package exceeds any compressed, expanded, member, ratio, or XML limit
- **THEN** the tool stops with an actionable error and does not extract files to the workspace

#### Scenario: Legacy Office input
- **WHEN** the input is `.doc`, `.xls`, or `.ppt`
- **THEN** the tool states that only Open XML formats are supported and does not guess at the contents

### Requirement: Controlled Office output edits
The system SHALL create a distinct new DOCX, XLSX, or PPTX package from bounded structured edit operations, while preserving all unrelated package members and refusing source overwrite.

#### Scenario: DOCX or PPTX text replacement
- **WHEN** the source was inspected in the current turn and valid bounded replacements match document or slide paragraphs
- **THEN** the tool writes a new valid package, reports exact replacement counts, and leaves the source unchanged

#### Scenario: XLSX cell assignment
- **WHEN** valid sheet names, A1 coordinates, and typed values are provided
- **THEN** the tool writes those cells to a new valid workbook and reports each changed coordinate

#### Scenario: Existing output target
- **WHEN** the requested output path already exists or resolves to the source
- **THEN** the tool refuses the operation without overwriting either file

#### Scenario: PDF edit request
- **WHEN** `edit_document` receives a PDF source
- **THEN** it explicitly reports that PDF mutation is unsupported in this capability and creates no output

### Requirement: Document tool observability and routing
The system SHALL expose document tools only when permission allows them and SHALL select them for clear document inspection or edit intent.

#### Scenario: Read-only document question
- **WHEN** the request asks to inspect a PDF or Office file under read-only permission
- **THEN** the selected pack contains `read_document` but not `edit_document`

#### Scenario: Office edit request
- **WHEN** the request asks to modify and save a DOCX, XLSX, or PPTX under write permission
- **THEN** the selected pack contains both document tools and the mutation is recorded in the structured tool event journal
