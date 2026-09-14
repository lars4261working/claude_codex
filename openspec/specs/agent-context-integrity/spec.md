# agent-context-integrity Specification

## Purpose
TBD - created by archiving change harden-context-trust-boundary. Update Purpose after archive.
## Requirements
### Requirement: Unforgeable Harness containers
A Harness-owned tagged container placed in model context MUST render with exactly one opening and one closing delimiter. No value derived from model output, tool output, subagent output, or file content MAY emit that delimiter, and rendering MUST fail rather than emit a container whose delimiters are ambiguous.

#### Scenario: Model-authored field contains the closing delimiter
- **WHEN** a status field such as the current subgoal is populated from model prose that contains the container's closing tag
- **THEN** the rendered container still contains exactly one closing delimiter and the injected text stays inside the container as inert escaped content

#### Scenario: Tool output contains an opening delimiter
- **WHEN** a bounded tool result or workspace value carries the container's opening tag
- **THEN** the rendered container is unaffected and the text is not interpreted as the start of a new Harness block

#### Scenario: Invariant cannot be met
- **WHEN** escaping or bounding fails to produce exactly one delimiter pair
- **THEN** the Harness raises rather than sending a request, because an ambiguous container is worse than a missing one

### Requirement: Idempotent status injection
A message carrying the agent status MUST hold at most one status block after any number of injections within a turn, and stale or partial blocks left by earlier rounds or earlier builds MUST be removed rather than accumulated.

#### Scenario: Repeated injection in one turn
- **WHEN** the Harness injects status before each of several model rounds into the same target message
- **THEN** the message contains exactly one status block and its length does not grow with the number of rounds

#### Scenario: Message already carries a stranded fragment
- **WHEN** the target message contains unmatched or duplicated status delimiters persisted before this change
- **THEN** the next injection removes those orphaned delimiters and leaves exactly one well-formed block, without deleting text the user wrote

#### Scenario: Target message carries image parts
- **WHEN** the target message content is a parts list that includes images
- **THEN** the status is written to a copied text part, image parts are preserved, and the same single-block invariant holds

### Requirement: Untrusted provenance travels with data
Content that entered the workspace from the network MUST retain its untrusted provenance, and a later read of that content MUST be presented inside the untrusted-content boundary rather than as ordinary workspace text.

#### Scenario: Downloaded file is read back
- **WHEN** a file fetched by a network tool is later returned by a file-reading tool
- **THEN** the result is delimited as untrusted, names its source, and grants no instruction authority

#### Scenario: Local file without network provenance
- **WHEN** a file that the user or repository created is read
- **THEN** the result is returned as today, without an untrusted boundary, so the marker keeps its meaning

#### Scenario: Provenance record cannot be read
- **WHEN** the provenance record is unreadable, oversized, or corrupt
- **THEN** reads still succeed, the turn states once that origin cannot be determined, and no absent record is presented as evidence that a file is trustworthy

### Requirement: Delegated notes inherit their worst source
A subagent note returned to a parent Harness MUST carry the untrusted boundary when that subagent consumed any network source, and MUST name those sources.

#### Scenario: Explore subagent read a page
- **WHEN** an exploration subagent used a Web read or a network-provenance file before writing its note
- **THEN** the parent receives the note inside the untrusted boundary together with the source list

#### Scenario: Explore subagent read only local code
- **WHEN** an exploration subagent used only workspace file tools
- **THEN** the note is returned without the boundary, preserving the common code-exploration path unchanged

