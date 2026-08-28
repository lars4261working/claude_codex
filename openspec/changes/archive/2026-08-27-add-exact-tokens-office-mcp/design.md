## Context

ccb runs in the system Python while Qwen tokenization and inference live in separate MLX virtual environments. The current UI estimates context from characters even though the configured Qwen model includes a local Hugging Face tokenizer. The static tool registry intentionally keeps schemas small for a 27B model, but it cannot inspect Office archives or expose application tools discovered from a user-configured MCP server.

The design must preserve four existing boundaries: Qwen remains local by default, workspace paths are canonicalized before access, a model-facing schema is not an execution authorization boundary, and tool results are bounded before entering model context.

## Goals / Non-Goals

**Goals:**

- Count stored conversation and complete text/tool requests with the configured Qwen tokenizer and exact chat template.
- Use the MLX-VLM input-token endpoint when vision preprocessing is required, and distinguish every exact or fallback scope in the UI.
- Inspect PDF, DOCX, XLSX, and PPTX structures with hard size/page/output limits.
- Produce new DOCX/XLSX/PPTX files through controlled edits without overwriting a source or unrelated package members.
- Discover and invoke explicitly configured MCP stdio tools with initialization, pagination, schema validation, authorization, timeouts, output caps, and cleanup.
- Keep static and discovered tools compatible with deterministic minimal tool packs.

**Non-Goals:**

- Pixel-perfect Office rendering, legacy `.doc`/`.xls`/`.ppt`, arbitrary PDF mutation, OCR, macros, or document scripting.
- Remote MCP Streamable HTTP/SSE, OAuth, server-initiated sampling/elicitation, resources/prompts, or experimental MCP tasks in this change.
- Treating MCP tool annotations as trusted authorization evidence.
- Replacing the inference server's reported usage; server usage remains the final authority after generation.

## Decisions

### Tokenization runs in a persistent helper process

ccb will launch a line-oriented JSON helper with the configured `qwen_vlm_python` or `qwen_python`. The helper imports only `transformers`, loads the local tokenizer once, applies the model's own chat template, and returns the length of `input_ids`. A process-wide client caches the helper by executable/model path and serializes requests with a lock.

This avoids adding `transformers` to ccb's system-Python dependencies and avoids a roughly one-second tokenizer reload on every status calculation. A failed helper is restarted once; failure then returns an explicitly labelled estimate and never blocks sending a chat request.

For an actual MLX-VLM request containing images, ccb will convert Chat Completions messages/tool calls into equivalent Responses input items and call `/v1/responses/input_tokens`. That endpoint runs the same chat template and vision preprocessing as generation. Text-only local counts use the tokenizer helper; completed generation usage is retained as the authoritative observed count.

### Document support is two compact first-class tools

The static registry gains `read_document` and `edit_document` rather than one tool per file type. `read_document` dispatches by extension:

- PDF: probe `pdfinfo` and `pdftotext`, reject encrypted/oversized input, permit a bounded page range, and return metadata plus layout-preserving text.
- DOCX: enumerate paragraphs and table text from WordprocessingML.
- XLSX: resolve workbook relationships, shared strings, formulas, and cells into sheet-aware rows.
- PPTX: order slides numerically and return paragraph text per slide.

Office Open XML is parsed with `zipfile` and `xml.etree.ElementTree`, with member-count, compressed/uncompressed-size, path, and XML-size limits. No package member is executed. `edit_document` requires the source to have been inspected in the current turn, requires a distinct non-existing output path inside the write boundary, edits only supported XML parts, copies all other members byte-for-byte, validates the result, and publishes through an atomic no-overwrite link.

DOCX/PPTX accept bounded JSON text replacements. XLSX accepts bounded JSON cell assignments and writes changed cells as inline strings or typed numeric/boolean/formula values. PDF edit requests return an explicit unsupported error rather than creating a misleading output.

### MCP uses a small stdlib stdio client and per-turn runtime

`qwen_mcp_enabled` defaults to false. `qwen_mcp_servers` is a mapping of stable server ids to user-owned configuration. A valid enabled entry supplies a fixed argv array, optional cwd/env, an explicit tool allowlist, timeout/result limits, and approval policy. The model can never create or alter that command.

Discovery launches each server, sends `initialize` for protocol `2025-11-25`, accepts a supported negotiated version, sends `notifications/initialized`, and follows `tools/list` cursors. It validates names, descriptions, object input schemas, counts, and serialized schema sizes. Exposed names are deterministically namespaced as `mcp__<server>__<tool>` and collisions reject the affected tool.

The Qwen parser is most reliable with string/boolean top-level arguments. Therefore model-facing MCP schemas adapt non-string JSON values to JSON strings, while the handler validates and coerces them against the original schema before `tools/call`.

Discovery sessions close immediately. A lazy per-turn runtime opens a server on first actual call, re-initializes it, verifies the tool is still present and allowed, optionally asks for first-use confirmation, and reuses the process until the Qwen loop ends. The runtime closes stdin, then terminates and finally kills only its own process group if necessary. Unsupported server requests receive JSON-RPC method-not-found responses; notifications are ignored or recorded without entering model context.

### Authorization is independent from discovery

Only tools present in both the server's discovered list and its explicit configured allowlist can enter a model schema. The model-facing allowlist is copied into `ToolContext`, and execution resolves dynamic tools only from the same per-turn registry. First use defaults to interactive confirmation; when no frontend question channel exists, the call is refused unless the server configuration explicitly disables confirmation.

MCP result content is flattened into bounded text plus bounded JSON structured content. Binary/image/audio payloads are described but base64 is not injected into Qwen context. Protocol errors and `isError` tool results are returned as model-visible tool failures.

### Tool selection adds document and discovered-tool relevance

Document inspection/edit requests receive the appropriate document tools plus existing coordination tools. Dynamically discovered MCP tools are appended after static pack selection only when their server/tool name or description has deterministic lexical overlap with the request; explicit names and ambiguous full-tool turns preserve authorized tools. Selection remains a local heuristic and does not spend an extra model call.

## Risks / Trade-offs

- [Tokenizer helper or local model path is unavailable] → retain the old estimate only as a visibly labelled fallback with its error reason; never label it exact.
- [MLX input-token endpoint differs from Chat Completions formatting] → use an explicit message-to-Responses adapter and parity tests; completed server usage remains authoritative.
- [Malformed or hostile Office archive] → enforce archive/XML/page/time limits, reject traversal/encryption, never execute members, and never overwrite a source.
- [Text replacement crosses styled runs] → redistribute edited paragraph text across existing runs; formatting around the replacement is best-effort and documented.
- [Untrusted MCP server can access external state] → disabled by default, fixed user configuration, explicit tool allowlist, default first-use confirmation, timeouts, process-group cleanup, and clear activity output.
- [Large dynamic schemas confuse Qwen or invalidate KV cache] → cap server/tool/schema counts, normalize arguments, select only relevant discovered tools, and report dropped schemas.
- [MCP server changes tools after discovery] → verify the selected tool again when the lazy runtime connects; reject stale or unauthorized calls.

## Migration Plan

1. Add new defaults with token accounting enabled and MCP disabled.
2. Add token helper/client and UI fallback labels without removing legacy calibration fields, so older conversations remain readable.
3. Add document tools and deterministic routing.
4. Add MCP discovery/runtime behind its opt-in setting.
5. Run focused tests, the full zero-model suite, and a real local tokenizer parity smoke test.

Rollback is configuration-safe: disabling exact token accounting falls back to labelled estimation; disabling MCP removes all discovered schemas; document tools can be omitted through the existing `qwen_tool_names` allowlist.

## Open Questions

- Remote Streamable HTTP MCP and OAuth should be a separate change after stdio behavior is benchmarked.
- Rich Office editing (styles, charts, comments, tracked changes) should use dedicated optional backends rather than expanding the compact core tool schema.

