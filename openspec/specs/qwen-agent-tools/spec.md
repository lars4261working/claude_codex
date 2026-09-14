# qwen-agent-tools Specification

## Purpose
TBD - created by archiving change harden-qwen-agent-execution. Update Purpose after archive.
## Requirements
### Requirement: Structured tool effect journal
The Qwen tool context SHALL append ordered, structured events for tool attempts and successful effects without changing the model-facing tool result format. Events MUST distinguish read-only actions, file mutations, command executions, and generated image artifacts.

#### Scenario: Native file edit succeeds
- **WHEN** `edit_file` or `write_file` completes successfully
- **THEN** the journal records the tool name, success state, sequence order, and affected path

#### Scenario: Same-content write is a no-op
- **WHEN** `write_file` writes exactly the bytes already present in an existing file
- **THEN** the journal records that no content changed and the event does not satisfy a required mutation effect

#### Scenario: Tool fails
- **WHEN** a tool returns a controlled or unexpected error
- **THEN** the journal records a failed attempt and the completion verifier does not count it as a completed effect

### Requirement: Structured command result
`run_bash` SHALL record the original command, numeric exit code, timeout state, and sequence order independently of its human-readable output. A command MUST count as successful verification only when it is recognized as a test command, did not time out, and exited with code zero.

#### Scenario: Test command fails
- **WHEN** a recognized test command exits nonzero
- **THEN** the event is retained but the test completion effect remains unmet

#### Scenario: Non-test command succeeds
- **WHEN** `ls` or `git status` exits zero
- **THEN** the event does not satisfy a required test effect

#### Scenario: Test name appears only as data
- **WHEN** a successful command merely prints a runner name, such as `echo pytest`
- **THEN** shell-token parsing does not classify it as a test execution

### Requirement: Image artifact evidence
The image tool SHALL record a successful image effect only after the returned output path exists as a file.

#### Scenario: Backend reports no output file
- **WHEN** image generation or editing returns an error, a null path, or a path that does not exist
- **THEN** the image completion effect remains unmet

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

### Requirement: Job-backed image artifact evidence
Image tool evidence SHALL distinguish queued, running, failed, cancelled, and succeeded jobs, and only a succeeded job with an existing artifact SHALL satisfy the image effect.

#### Scenario: Pending job
- **WHEN** an image job is queued or running
- **THEN** no successful image event is recorded

#### Scenario: Cancelled or failed job
- **WHEN** an image job ends cancelled or failed
- **THEN** the tool journal records failure/stop context without an image artifact effect

#### Scenario: Succeeded artifact disappears
- **WHEN** a job reports succeeded but the output path no longer exists at verification
- **THEN** the image completion effect remains unmet

### Requirement: Mask-directed image artifact evidence
The `generate_image` tool SHALL advertise an optional attached-image mask selector, route a valid selector through a Qwen masked-edit job recorded as mode `fill`, and satisfy the image effect only from that job's verified final artifact.

#### Scenario: Masked tool call succeeds
- **WHEN** Qwen calls `generate_image` with a valid `mask_image_index` and the Qwen masked-edit job succeeds with an existing file
- **THEN** the tool emits that final image, records artifact evidence, and identifies the operation as masked editing

#### Scenario: Preview exists but masked edit fails
- **WHEN** a masked-edit job publishes one or more previews and later fails or is cancelled
- **THEN** previews remain observational only and the image completion effect is unmet

#### Scenario: No mask selector is provided
- **WHEN** an image tool call has attached images but no `mask_image_index`
- **THEN** existing Qwen whole-image edit selection remains unchanged

#### Scenario: Pure image task can proceed without capability confirmation
- **WHEN** the image-only tool pack is selected and Qwen has enough prompt and attachment information to generate or edit
- **THEN** the pack omits `ask_user`, describes Qwen edit and masked edit as available capabilities, and directs the model to execute instead of claiming it can only redraw

### Requirement: Untrusted delimitation on network-provenance reads
A file-reading tool MUST consult workspace provenance before returning content and MUST delimit content of network origin as untrusted, naming its recorded source. Delimitation MUST NOT alter, filter, or truncate the bytes beyond the existing visible-truncation rules.

#### Scenario: Reading a downloaded document
- **WHEN** the model reads a file recorded as fetched by a network tool
- **THEN** the tool result carries the untrusted boundary and the source URL, and the content itself is unchanged

#### Scenario: Reading ordinary project code
- **WHEN** the model reads a file with no network provenance
- **THEN** the result is returned without a boundary and existing behaviour is preserved

#### Scenario: Provenance lookup fails
- **WHEN** the provenance record is unreadable or corrupt
- **THEN** the read still succeeds and the failure is reported once as a tool diagnostic rather than an exception, so a degraded store is never silently equivalent to a clean one

### Requirement: Confirmed full-access shell execution
While the `full-access` permission is active, the first command execution of each turn MUST obtain explicit user approval showing the exact command, and approval MUST NOT persist beyond that turn. Lower permission levels keep their current behaviour, and a denied approval MUST return a tool error the model can act on rather than terminating the turn.

#### Scenario: First shell call under full access
- **WHEN** the model calls the command tool for the first time in a turn while `full-access` is active
- **THEN** the exact command is shown for approval and runs only after the user approves

#### Scenario: Later shell calls in the same turn
- **WHEN** the model calls the command tool again in the same approved turn
- **THEN** no further confirmation is requested

#### Scenario: Workspace-write permission
- **WHEN** the active permission is `workspace-write`
- **THEN** command execution proceeds without the new confirmation, because the path boundary already applies

#### Scenario: Approval denied
- **WHEN** the user declines the confirmation
- **THEN** the tool returns an actionable error, the command does not run, and the turn continues

### Requirement: Recoverable bounded tool output
When a tool result exceeds its inline bound, the system SHALL persist the full result inside the conversation's working area and return the existing visible-omission preview together with the path to the full content. The path MUST be readable with the existing file tool, MUST stay inside the workspace boundary, and MUST be pruned with its conversation.

#### Scenario: Oversized command or file output
- **WHEN** a tool result exceeds the inline limit
- **THEN** the model receives the head/tail preview, the omitted-size marker, and a workspace path from which the complete output can be read

#### Scenario: Retrieving the omitted middle
- **WHEN** the model reads the persisted path
- **THEN** it receives the complete output, subject to the ordinary read limits, without re-running the original tool

#### Scenario: Persistence fails
- **WHEN** the full result cannot be written
- **THEN** the preview is still returned with its omission marker and the failure is reported, so no unusable path is offered

#### Scenario: Result fits inline
- **WHEN** a tool result is within the inline limit
- **THEN** nothing is persisted and the result is returned unchanged

