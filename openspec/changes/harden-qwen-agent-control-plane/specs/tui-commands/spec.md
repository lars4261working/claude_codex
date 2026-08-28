## ADDED Requirements

### Requirement: Journal-backed live progress
TUI and Web chat SHALL derive durable progress rows from trajectory events and SHALL use transient status only for replaceable heartbeats. Progress MUST identify the active phase/task, covered scope, verified findings, pending calls, and elapsed/budget state without asking the model to summarize itself.

#### Scenario: Explore reads several files
- **WHEN** an Explore task reports file reads and bounded findings
- **THEN** the user sees durable causal activity plus a replaceable current-status line and can inspect what is already known before completion

#### Scenario: User asks status while busy
- **WHEN** a turn is still running and the user invokes status
- **THEN** the interface displays the current journal projection, queued follow-ups, and pending calls without interrupting or starting another model turn

#### Scenario: TUI restarts after stop
- **WHEN** an interrupted conversation is reopened
- **THEN** its terminal `stopped` outcome and verified partial summary remain visible instead of only the last transient heartbeat

### Requirement: Explicit terminal outcome display
Every settled Qwen turn SHALL display its semantic outcome separately from backend/model labels and transport errors. `partial`, `stopped`, `blocked`, and `failed` views MUST include verified completed work and remaining or blocking work when available.

#### Scenario: Permission blocks a path
- **WHEN** path preflight or a tool reports `out_of_scope`
- **THEN** the turn displays `blocked`, the path state, and the narrow `/scope` action rather than a generic tool-disabled message

#### Scenario: Bounded audit is partial
- **WHEN** some modules were covered and others remain
- **THEN** the view lists both coverage and remaining scope and does not visually present the turn as complete

### Requirement: Privacy-aware Markdown export modes
`/export` SHALL remain backward-compatible and SHALL support `concise`, `diagnostic-redacted`, and `full-local` modes. Export output MUST identify its mode, trace identifiers, omissions, and generation time.

#### Scenario: Existing export command is used without a mode
- **WHEN** the user invokes `/export` with the legacy syntax
- **THEN** the system produces the concise conversation export and preserves the existing path behavior

#### Scenario: Diagnostic export is requested
- **WHEN** the user requests `diagnostic-redacted`
- **THEN** the Markdown contains causal spans, normalized tool/outcome metadata, evidence identifiers, and redacted previews without raw secrets or unrestricted source bodies

#### Scenario: Full local export is requested
- **WHEN** the user explicitly requests `full-local`
- **THEN** the Markdown includes all locally retained model/tool/verifier records or content references, clearly warns that it may contain sensitive data, and labels reasoning as backend-emitted rather than hidden chain-of-thought

#### Scenario: Requested reasoning does not exist
- **WHEN** thinking was disabled or the backend emitted none
- **THEN** full-local export states that fact and does not generate substitute reasoning

### Requirement: Bounded expandable trace rendering
The UI SHALL render bounded previews for large activity, prompt, argument, result, and reasoning payloads. Width calculation and wrapping MUST operate on the visible window rather than repeatedly scanning an unbounded raw payload; expansion SHALL remain navigable and cancellable.

#### Scenario: Tool argument contains a very long command
- **WHEN** an activity contains tens of thousands of characters
- **THEN** redraw remains bounded, the collapsed row identifies omitted size, and expansion loads only the requested window

#### Scenario: Expanded payload contains CJK and zero-width characters
- **WHEN** the user expands such a record in a narrow terminal
- **THEN** wrapping and hit targets remain valid without raising or hanging in display-width calculation

#### Scenario: Payload is not a string
- **WHEN** a malformed legacy event contains a list, object, number, or null payload
- **THEN** rendering normalizes it safely or marks it invalid and never passes an unsupported type to character-width logic

### Requirement: Audit export provenance
Each exported claim, finding, and verification result SHALL link to a stable evidence or trace identifier when available. Legacy unverified activity MUST be marked as such.

#### Scenario: Finding has file evidence
- **WHEN** a report includes a verified code finding
- **THEN** the export identifies the source path/location metadata and evidence identifier without requiring the reader to infer it from activity prose

#### Scenario: Old conversation contains only activity text
- **WHEN** it is included in a diagnostic or full-local export
- **THEN** the record is labelled `legacy/unverified` and is not represented as a real reconstructed tool result

