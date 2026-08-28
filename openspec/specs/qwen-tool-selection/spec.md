# qwen-tool-selection Specification

## Purpose
TBD - created by archiving change add-qwen-coding-tool-packs. Update Purpose after archive.
## Requirements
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

### Requirement: Conservative ambiguity and explicit override
The system MUST use the full permitted tool set when intent is ambiguous and MUST preserve a non-empty `qwen_tool_names` allowlist exactly, subject only to permission and runtime availability.

#### Scenario: Ambiguous project request
- **WHEN** deterministic classification cannot safely choose one pack
- **THEN** no permitted capability is silently removed

#### Scenario: User-configured allowlist
- **WHEN** `qwen_tool_names` contains explicit names
- **THEN** automatic pack selection does not remove or add names beyond the configured allowlist

### Requirement: Selected pack is observable
The system SHALL report the selected pack name and exact exposed tools through activity output and machine-readable completion metrics.

#### Scenario: Tool pack selected
- **WHEN** a Qwen turn starts with tools enabled
- **THEN** the user can see which pack and tools were exposed and benchmarks can read the pack name without parsing prose

### Requirement: Network-aware Web tool packs
The system SHALL select a `web` pack for clear search/current/source/URL intent and a `coding-web` union pack when a task clearly requires both Web research and code mutation, subject to Web capability, permission, and explicit allowlist constraints.

#### Scenario: Explicit current-information request
- **WHEN** Web access is enabled and the user explicitly asks to search for current information or sources
- **THEN** the selected `web` pack exposes search and page reading without unrelated file mutation or shell tools

#### Scenario: Explicit English Web research request
- **WHEN** the user says `search for`, `browse`, `look up`, or asks to cite/provide/list/find sources, links, or references without a local-workspace qualifier
- **THEN** selection and completion inference both require Web page evidence, including either order of the source noun and request verb

#### Scenario: Explicit Chinese Web research request
- **WHEN** the user asks to 搜尋, 查一下, or 找一下 a non-local topic, or asks with common phrases such as 請附來源, 給我來源, or 有哪些參考連結
- **THEN** the same Web page-evidence obligation and disabled-capability preflight apply before model loading

#### Scenario: Explicit local search request
- **WHEN** the user asks to search the workspace, project, a named source-code file, or a local path without a strong Web/current/source-citation cue
- **THEN** the system selects local read/search tools and does not fail merely because Web capability is disabled

#### Scenario: Explicit file download
- **WHEN** Web access and write permission are enabled and the user explicitly asks to download a file
- **THEN** the selected Web pack exposes `download_file`, while a research-only request never exposes that write capability

#### Scenario: Download plus page interpretation
- **WHEN** an English request asks to download/save an HTTPS page or data file and then read, inspect, summarize, or explain it
- **THEN** the selected pack exposes both download and page-reading tools and completion requires both effects, while a pure binary download remains download-only

#### Scenario: Official documentation plus implementation
- **WHEN** Web access is enabled and the user asks to verify the latest official API and update project code
- **THEN** the selected `coding-web` pack contains both Web research and coding verification tools

#### Scenario: Web capability disabled
- **WHEN** the request needs Web research but `qwen_web_access` is disabled
- **THEN** the selected pack/status identifies Web as disabled and the backend returns an actionable failure before invoking the model, so model memory cannot be presented as current-source verification

#### Scenario: Read-only Web session
- **WHEN** Web access is enabled under read-only workspace permission
- **THEN** search and page reading remain available while `download_file` and all other write tools remain absent

#### Scenario: Explicit manual allowlist
- **WHEN** a non-empty `qwen_tool_names` allowlist is configured
- **THEN** automatic Web pack selection does not add names outside it and disabled Web tools remain unavailable
