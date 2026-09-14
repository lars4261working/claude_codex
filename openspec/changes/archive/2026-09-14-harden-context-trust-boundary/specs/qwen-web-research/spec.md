## MODIFIED Requirements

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
