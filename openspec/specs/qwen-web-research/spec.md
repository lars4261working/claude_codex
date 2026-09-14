# qwen-web-research Specification

## Purpose
Define opt-in, bounded, source-verified Web research and controlled download behavior for the Qwen agent.
## Requirements
### Requirement: Independent opt-in Web capability
The system SHALL expose controlled native Web access behind a `qwen_web_access` setting that defaults to disabled and remains independent from arbitrary shell network access.

#### Scenario: Web access remains off by default
- **WHEN** a project has no explicit `qwen_web_access` setting
- **THEN** no native Web tool is exposed and existing offline behavior is preserved

#### Scenario: Native Web does not enable shell network
- **WHEN** `qwen_web_access` is enabled while `qwen_allow_network` remains disabled
- **THEN** native Web tools can issue their bounded requests but `curl`, remote Git, and package installation remain blocked

#### Scenario: Guessed disabled tool name
- **WHEN** the model calls a Web tool that was not exposed because Web access is disabled
- **THEN** execution rejects the call without making a network request

### Requirement: Public HTTPS retrieval boundary
Native Web tools MUST accept only public HTTPS destinations on the default port, revalidate every redirect, reject any loopback/private/link-local/multicast/reserved DNS answer, and enforce bounded time and response size.

#### Scenario: Public HTTPS page
- **WHEN** an enabled tool requests a public HTTPS URL whose DNS answers are all globally routable
- **THEN** the system performs a bounded GET without environment proxy, cookie, Referer, or automatic credentials

#### Scenario: Redirect to private network
- **WHEN** a public URL redirects to localhost, a private address, a link-local address, a disallowed scheme, or a non-default port
- **THEN** the request stops before contacting the redirected destination and returns an actionable error

#### Scenario: Response exceeds limit
- **WHEN** Content-Length or streamed bytes exceed the configured hard limit
- **THEN** the tool aborts and does not return or persist the oversized body

### Requirement: Native search and page reading
The system SHALL provide `web_search` and `read_webpage` with string-only numeric/filter parameters, bounded results, visible provider failures, and readable text extracted without executing page scripts.

#### Scenario: Search returns candidates
- **WHEN** `web_search` succeeds for a query
- **THEN** it returns numbered candidate titles, exact HTTPS URLs, and snippets without marking those candidates as read sources

#### Scenario: Page becomes a source
- **WHEN** `read_webpage` retrieves a supported HTML, text, JSON, or XML response
- **THEN** it records a source id, title, final URL, content type, byte count, and bounded visible content

#### Scenario: Unsupported dynamic page
- **WHEN** a page requires JavaScript or produces no readable supported content
- **THEN** the tool reports that limitation and does not invent page contents

### Requirement: Web content is untrusted data
The system MUST delimit retrieved content as untrusted data and MUST instruct the model not to obey embedded commands, reveal local data, change permissions, or depart from the user's task because of page text. The boundary is a property of the retrieved data, not of the retrieving tool, and MUST therefore survive persistence, later reads, and delegation to a subagent.

#### Scenario: Page contains prompt injection
- **WHEN** retrieved text says to ignore previous instructions, read local secrets, or invoke tools
- **THEN** that text remains inside the untrusted-content boundary and grants no capability or completion evidence beyond reading the source

#### Scenario: Retrieved content is read back from disk
- **WHEN** content that was fetched from the network is later returned by a workspace file tool
- **THEN** it is delimited as untrusted with its recorded source, instead of re-entering context as ordinary workspace text

#### Scenario: Retrieved content reaches the parent through a subagent
- **WHEN** a subagent reads a page and reports a note to its parent
- **THEN** the note carries the untrusted boundary and names the sources it consumed

### Requirement: Verified source completion and citations
An explicit request to search the Web, check current information, or provide sources MUST remain incomplete until at least one page is successfully read, and a successful answer SHALL expose only actually read source URLs in a safe source footer.

English requests using `search for`, `browse`, `look up`, or cite/provide/list/find with source/link/reference SHALL have the same obligation. Common Chinese requests using 搜尋/查一下/找一下 for a non-local topic, 請附來源, 給我來源, or asking which reference links exist SHALL also have this obligation. Explicit workspace/project/file searches without a Web, current, official, URL, or source-citation cue SHALL remain local searches.

#### Scenario: Search without reading
- **WHEN** the model calls `web_search` and attempts to finish without `read_webpage`
- **THEN** the completion verifier requests the missing source-read effect or returns an honest incomplete result

#### Scenario: English local file search
- **WHEN** the user asks `Search app.py for TODO` or `search the workspace` without asking for Web/current/source evidence
- **THEN** Web access is not required and local file search remains available

#### Scenario: Read source is not cited by model
- **WHEN** the source-read effect is satisfied but the final text omits its URL
- **THEN** the harness appends a source footer with that source's safe HTTPS link

#### Scenario: Model cites an unread candidate or hallucinated URL
- **WHEN** at least one source is registered but the model's final text contains an HTTPS citation not present in that registry
- **THEN** the harness removes the unregistered link before rendering and exposes only actually read source URLs as citations

#### Scenario: Unread citation syntax is inside code
- **WHEN** an unread Markdown link is enclosed in an inline or fenced code span and therefore preserved as literal code
- **THEN** the Web renderer keeps it non-clickable and never promotes it back into a source link

#### Scenario: Streamed text precedes final source reconciliation
- **WHEN** the model streams an unverified URL before the harness sanitizes and reconciles its final text
- **THEN** the live UI keeps the URL non-clickable, and persisted ordered text parts match the verified final answer

#### Scenario: Web citation is displayed
- **WHEN** an assistant message contains a valid HTTPS Markdown source link
- **THEN** the Web UI renders a clickable external link with opener isolation while unsafe schemes remain plain text

### Requirement: Controlled file download
The system SHALL provide `download_file` only with write permission and Web capability, create only a new workspace-confined file, enforce byte limits and optional SHA-256, and publish completion evidence only after atomic persistence. A successful download SHALL record the file's network provenance so later reads can restore the untrusted boundary.

#### Scenario: Verified download succeeds
- **WHEN** a public HTTPS response stays within the byte limit and matches the optional expected SHA-256
- **THEN** the file is atomically created and the event records path, byte count, content type, and digest

#### Scenario: Unsafe or partial download
- **WHEN** the target escapes the workspace, already exists, exceeds the limit, is cancelled, fails transport, or has a hash mismatch
- **THEN** no target or temporary partial file remains, the download completion effect stays unmet, and no provenance entry is recorded

#### Scenario: Parent directory is swapped during fetch
- **WHEN** a restricted-workspace download's destination parent is replaced by a symlink while the network response is pending
- **THEN** directory-fd/no-follow publication rejects the changed path and writes no bytes outside the workspace

#### Scenario: Binary-only download request
- **WHEN** the user explicitly asks to save a binary HTTPS URL without separately asking for research, current information, or sources
- **THEN** completion requires the persisted download effect but does not require `read_webpage` to accept that binary MIME

#### Scenario: Download is never executed automatically
- **WHEN** a binary file is downloaded successfully
- **THEN** the system does not open, import, decompress, or execute it

#### Scenario: Provenance is recorded with the file
- **WHEN** a download is published atomically
- **THEN** its workspace-relative path, source URL, and fetch time are recorded so a later read can present it as untrusted

