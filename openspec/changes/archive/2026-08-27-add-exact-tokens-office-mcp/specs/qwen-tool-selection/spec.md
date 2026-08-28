## MODIFIED Requirements

### Requirement: Deterministic task-aware tool packs
The system SHALL select a minimal authorized tool subset for confidently identified ordinary chat, read-only project inspection, coding, document, image, Web, and MCP-connector turns without an additional model call. Static tools SHALL remain permission-filtered, and discovered MCP tools SHALL be included only when validated, configured, and deterministically relevant or explicitly requested.

#### Scenario: Coding request
- **WHEN** the user clearly asks to modify or test code
- **THEN** the model receives core inspection tools plus coding, Git, and test tools but not image generation

#### Scenario: Image edit request
- **WHEN** the user clearly requests image generation/editing or supplies an image with an edit instruction
- **THEN** the model receives image and minimal coordination tools but not coding mutation or shell tools

#### Scenario: Document request
- **WHEN** the user clearly asks to inspect or edit a PDF, DOCX, XLSX, or PPTX file
- **THEN** the model receives the permission-appropriate document tools without unrelated image or shell tools

#### Scenario: Relevant MCP connector request
- **WHEN** the request names or lexically matches a configured server or authorized discovered tool
- **THEN** the model receives only the matching namespaced MCP tools in addition to the minimal static pack

#### Scenario: Ordinary chat
- **WHEN** the request has no project, execution, document, image, Web, or connector intent
- **THEN** the model receives no unnecessary static or discovered tools

