## 1. Capability and HTTP Safety

- [x] 1.1 Add the independent `qwen_web_access` config/Workspace/ToolSpec capability axis with schema and execute-time enforcement.
- [x] 1.2 Implement standard-library public-HTTPS URL, DNS, redirect, timeout, cancellation, MIME, and bounded-stream validation in `ccb/agent/web.py`.
- [x] 1.3 Implement the best-effort search provider adapter and bounded visible-content extraction with explicit untrusted-content boundaries.

## 2. Native Web Tools

- [x] 2.1 Add `web_search` with candidate ids, domains filtering, stable exact URLs, and bounded results.
- [x] 2.2 Add `read_webpage` with source registry ids and structured title/final-URL/content metadata.
- [x] 2.3 Add atomic `download_file` with workspace confinement, no overwrite/execution/decompression, size limits, and optional SHA-256.

## 3. Agent Harness and Selection

- [x] 3.1 Extend structured events, completion contracts, phases, correction prompts, metrics, and source footer generation for Web source/download effects.
- [x] 3.2 Extend minimized checkpoint persistence while excluding source URLs, queries, bodies, headers, and temporary paths.
- [x] 3.3 Add `web`, `coding-web`, and `web-disabled` selection behavior while preserving manual allowlists and permission filtering.
- [x] 3.4 Add prompt-injection/source-use rules and pass Web capability/transport controls through engine, backend, and loop.

## 4. User Experience and Documentation

- [x] 4.1 Expose `qwen_web_access` consistently in CLI status, TUI settings, Web settings API, and the browser settings panel.
- [x] 4.2 Safely render HTTPS Markdown citations as isolated external links while keeping unsafe schemes as plain text.
- [x] 4.3 Update README, usage, architecture, tool counts, and the test checklist with privacy/security/provider limitations.

## 5. Verification

- [x] 5.1 Add offline Web transport/parser/SSRF/redirect/size/MIME/cancellation/download/hash unit tests.
- [x] 5.2 Add tool permission, pack/backend plumbing, completion/checkpoint/source-footer, fake-Qwen, and Web-link XSS regressions.
- [x] 5.3 Run focused and full suites, strict OpenSpec validation, secret/status checks, and an explicit opt-in live public-page smoke.
