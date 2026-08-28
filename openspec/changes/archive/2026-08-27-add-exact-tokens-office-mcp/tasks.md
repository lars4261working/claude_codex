## 1. Exact Qwen Token Accounting

- [x] 1.1 Add tokenizer-helper defaults, a persistent JSON-line tokenizer process, exact chat-template counting, cache invalidation, and labelled fallback results.
- [x] 1.2 Add Chat-Completions-to-Responses conversion and MLX-VLM `/v1/responses/input_tokens` client support for image-aware complete-request counts.
- [x] 1.3 Replace approximate TUI `/context`, `/status`, and auto-compact context accounting with exact scoped counts when available, and retain authoritative observed request usage.
- [x] 1.4 Add deterministic unit tests plus a configured local Qwen tokenizer parity smoke test.

## 2. Structured PDF and Office Tools

- [x] 2.1 Implement bounded package validation and structured DOCX, XLSX, and PPTX inspection helpers.
- [x] 2.2 Implement bounded PDF metadata/text extraction with page selection, encryption checks, timeouts, and explicit backend diagnostics.
- [x] 2.3 Implement safe no-overwrite DOCX/PPTX text replacement and typed XLSX cell assignment with package validation and atomic publication.
- [x] 2.4 Register `read_document`/`edit_document`, add permission/event handling and deterministic document tool-pack routing.
- [x] 2.5 Add synthetic PDF/DOCX/XLSX/PPTX tests covering structure, edits, preservation, traversal/size limits, malformed input, and write safety.

## 3. MCP Dynamic Tools and Connectors

- [x] 3.1 Add disabled-by-default MCP configuration validation, bounded server/tool descriptors, and user-facing configuration documentation.
- [x] 3.2 Implement MCP stdio JSON-RPC initialization, version negotiation, paginated discovery, unsupported-request handling, timeouts, stop checks, and process-group cleanup.
- [x] 3.3 Implement schema validation/adaptation, stable namespacing, explicit per-server allowlists, and deterministic relevance selection.
- [x] 3.4 Implement per-turn lazy MCP execution, first-use approval, argument coercion/validation, bounded result conversion, and tool-error propagation.
- [x] 3.5 Add fake-server integration tests for discovery, pagination, authorization, approval, execution, errors, timeouts, result limits, and cleanup.

## 4. Verification and Documentation

- [x] 4.1 Update user/developer documentation and capability status with exact scope labels, Office limits, MCP configuration, and explicit non-goals.
- [x] 4.2 Run OpenSpec validation, focused tests, the complete zero-model regression suite, and inspect the final diff for security-boundary regressions.
