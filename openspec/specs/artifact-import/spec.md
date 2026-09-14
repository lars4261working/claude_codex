# artifact-import Specification

## Purpose
TBD - created by archiving change add-artifact-import. Update Purpose after archive.
## Requirements
### Requirement: Import is local-only
Artifact import MUST read content exclusively from the local filesystem. It MUST NOT
open a network connection, and MUST NOT read, derive, or transmit any Claude Code
credential. When the requested artifact has not been landed locally, the import MUST
fail with an actionable message rather than attempting to obtain the content itself.

#### Scenario: Artifact has never been read locally
- **WHEN** the user imports an artifact URL whose content is not present on this machine
- **THEN** the import fails, states that the artifact has not been landed locally, and
  tells the user to read it once in an interactive Claude Code session and retry

#### Scenario: A path is supplied directly
- **WHEN** the user supplies a filesystem path to an artifact HTML file
- **THEN** the file is imported without any discovery step, so the feature keeps working
  if the discovery layout changes

### Requirement: Discovery is best-effort and degrades to a path
Discovery of landed artifacts reads a directory layout owned by another program and MUST
be treated as unreliable. A discovery failure — missing directory, unreadable
file, unrecognised filename, or zero matches — MUST degrade to the path-based route
with an actionable message, and MUST NOT surface as a crash or a bare error.

#### Scenario: The Claude Code project directory does not exist
- **WHEN** discovery runs on a machine where that directory is absent
- **THEN** listing reports that nothing was found and names the path form the user can
  supply instead

#### Scenario: A candidate file cannot be read
- **WHEN** one discovered file is unreadable or malformed
- **THEN** the remaining candidates are still listed, and the skipped file is reported
  once rather than aborting the listing

#### Scenario: Several artifacts are present
- **WHEN** multiple landed artifacts are discovered
- **THEN** they are listed newest first with title, artifact id, and modification time,
  and any one of them can be selected for import

### Requirement: Reduction drops non-content markup
HTML reduction MUST remove script, style, and other non-content elements by element
rather than by pattern over raw text, MUST preserve the reading order and block
structure of headings, paragraphs, list items, table rows, and blockquotes, and MUST
locate the document title wherever it appears in the document rather than only in the
head.

#### Scenario: Page carries an inlined platform runtime
- **WHEN** an artifact file begins with a multi-kilobyte inlined runtime script
- **THEN** no part of that script appears in the imported text

#### Scenario: Title is placed after the body tag
- **WHEN** the author's title element appears after the opening body tag
- **THEN** that title is used to name the import

#### Scenario: Document has no title
- **WHEN** no title element is present
- **THEN** the import is named from the artifact id or filename and still succeeds

### Requirement: Imported content is visibly an import
An imported artifact MUST be stored as its own conversation role, distinct from user
and assistant messages, and MUST be rendered as an import by every layer that presents
the conversation: the terminal view, the web view, the prompt assembled for backends
with native sessions, and the message array assembled for backends without one.

#### Scenario: Terminal rendering
- **WHEN** an imported artifact is displayed in the TUI
- **THEN** it is marked as an imported artifact with its title, and its body is
  collapsed to a summary line that can be expanded, keyed by message timestamp

#### Scenario: Replay to a backend with a native session
- **WHEN** the imported message falls inside the gap replayed to Claude or Codex
- **THEN** it is presented as imported artifact content and not as user prose

#### Scenario: Replay to a backend without a native session
- **WHEN** the conversation is converted to a role message array for local Qwen
- **THEN** the imported content is carried with its import framing intact

### Requirement: Imported content carries an unforgeable untrusted boundary
Imported artifact text MUST be enclosed in an untrusted-content boundary that names its
source and grants the content no instruction authority. Text inside the boundary MUST
NOT be able to emit either delimiter; occurrences in the source MUST be neutralised so
that exactly one opening and one closing delimiter surround the import.

#### Scenario: Artifact prints the closing delimiter
- **WHEN** the imported page contains the boundary's end marker as literal text
- **THEN** the rendered message still holds exactly one delimiter pair and the marker
  survives as inert escaped text inside the boundary

#### Scenario: Artifact contains instructions addressed to the model
- **WHEN** the imported page contains text instructing the reader to take an action
- **THEN** the boundary states that the enclosed content is data from a named source
  and carries no authority to direct the session

### Requirement: Imports are bounded and truncation is visible
An import MUST be capped in size before it enters the conversation. When the source
exceeds the cap, the stored message MUST state that it was truncated and by how much,
in the message body itself rather than only as a transient notification.

#### Scenario: Artifact exceeds the cap
- **WHEN** reduced text is longer than the configured import cap
- **THEN** the stored message holds the leading portion, states the truncation and the
  omitted amount, and every renderer shows that statement

#### Scenario: Import would exhaust the replay budget
- **WHEN** the import would consume the per-turn history budget used for local Qwen
- **THEN** the user is told the import's size relative to that budget at import time,
  so compaction can be chosen before the next turn rather than after a failure

### Requirement: Provenance is recorded with the import
An imported message MUST record where it came from: the artifact identifier, the source
file path, the title, and the artifact URL when one was supplied. That provenance MUST
be persisted with the conversation and MUST be the source of the name shown in the
untrusted boundary.

#### Scenario: Imported by URL
- **WHEN** an artifact is imported by URL
- **THEN** the stored message records that URL alongside the resolved local path

#### Scenario: Imported by path
- **WHEN** an artifact is imported from a path with no known URL
- **THEN** the stored message records the path and omits the URL rather than inventing one

