## ADDED Requirements

### Requirement: Structured Web source and download evidence
The tool effect journal SHALL distinguish search candidates, successfully read Web sources, and atomically persisted downloads without changing model-facing tool result formats.

#### Scenario: Search candidate is not source evidence
- **WHEN** `web_search` returns candidates but no page is read
- **THEN** the journal does not satisfy a required Web source effect

#### Scenario: Page read records source evidence
- **WHEN** `read_webpage` successfully extracts supported content
- **THEN** the journal records ordered success, source id, final URL, content type, and byte count

#### Scenario: Download records artifact evidence
- **WHEN** `download_file` atomically creates its target
- **THEN** the journal records ordered success, path, byte count, content type, SHA-256, and changed state

#### Scenario: Failed Web effect
- **WHEN** Web validation, transport, extraction, cancellation, hashing, or persistence fails
- **THEN** the journal records a failed attempt and no Web source or download effect is satisfied
