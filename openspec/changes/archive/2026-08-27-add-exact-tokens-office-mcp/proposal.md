## Why

ccb currently estimates Qwen context usage from character counts, treats common office files as opaque binaries, and can only expose tools compiled into its static registry. This makes context decisions misleading and prevents the local agent from safely working with structured documents or user-configured MCP applications.

## What Changes

- Add tokenizer-backed accounting for text, chat-template, and tool-schema tokens, with an MLX server path for image-aware request counts and explicit accuracy/scope labels.
- Add bounded structured inspection and safe output tools for PDF, DOCX, XLSX, and PPTX files, without silently overwriting source files.
- Add opt-in MCP stdio server discovery, schema validation, namespaced dynamic tools, bounded results, lifecycle cleanup, and explicit per-server tool authorization.
- Extend dynamic tool-pack selection so discovered tools are exposed only when configured and relevant, while preserving the existing static-tool security boundary.

## Capabilities

### New Capabilities

- `qwen-token-accounting`: Exact tokenizer and chat-template request accounting, including image-aware server counting when available.
- `qwen-structured-documents`: Structured PDF and Office inspection plus controlled DOCX/XLSX/PPTX output editing.
- `qwen-mcp-tools`: Secure opt-in MCP server discovery and dynamically namespaced tool execution.

### Modified Capabilities

- `qwen-tool-selection`: Permit validated, authorized runtime-discovered MCP tools alongside minimal static tool packs.

## Impact

- Affects Qwen configuration, chat context/status reporting, MLX client integration, agent tool discovery/dispatch, prompt construction, and tests.
- Adds no mandatory Python package dependency: Office Open XML support uses the standard library and PDF text extraction uses a probed local backend.
- MCP child processes are user-configured, local stdio transports and remain disabled by default.
