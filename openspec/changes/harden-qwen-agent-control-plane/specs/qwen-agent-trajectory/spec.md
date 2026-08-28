## ADDED Requirements

### Requirement: Append-only causal trajectory
The system SHALL assign every Qwen turn a stable trace and turn identity and SHALL append versioned events for user input, model calls, tool calls/results, worker lifecycle, compaction, verification, cancellation, and terminal outcome in causal order. It MUST persist a model-emitted tool call before executing that tool and MUST persist the settlement event before using its result in another model request.

#### Scenario: Tool call completes normally
- **WHEN** a model emits a valid tool call and the handler returns
- **THEN** the journal contains a model event, a child tool-start event, and one linked tool-result event in strictly increasing sequence order

#### Scenario: Process exits during a tool
- **WHEN** the process terminates after persisting tool start but before settlement
- **THEN** the durable journal retains the incomplete call and restart reconciliation does not rewrite prior records

### Requirement: Structurally valid model trajectory
Before every Qwen request, the system MUST validate that each prior assistant tool call has exactly one model-facing result, identifiers are unique, event order is monotonic, and parent/child task relationships are valid. Product mode SHALL repair genuine interruption with an explicit non-evidence placeholder; evaluation mode MUST reject the malformed trajectory.

#### Scenario: Stop interrupts an in-flight tool
- **WHEN** stop is consumed after a tool call was emitted but before a real result is available
- **THEN** product mode supplies a linked cancelled placeholder and never presents the call as successfully completed

#### Scenario: Malformed evaluation fixture
- **WHEN** an evaluation trajectory contains a tool call with no result and no recorded interruption
- **THEN** the validator rejects the fixture instead of synthesizing a successful or pending result

#### Scenario: Real result arrives after placeholder
- **WHEN** a cancelled or pending placeholder is already recorded and the real asynchronous result arrives later
- **THEN** the system appends a linked late-result event and does not splice it into or replace the earlier history

### Requirement: Safe-point event handling
The control plane SHALL consume urgent cancellation, queued follow-up, timeout, and descendant-settlement events only at explicit safe points. Cancellation MUST propagate to registered descendant workers and settlement MUST be idempotent.

#### Scenario: Ordinary follow-up during a tool
- **WHEN** a user submits a non-urgent follow-up while a tool is running
- **THEN** the follow-up is queued with its own event identity and is not silently inserted before the tool settles

#### Scenario: Status request during a turn
- **WHEN** a user requests status while a turn is running
- **THEN** the interface can answer from the current journal projection without requiring the model to remember or summarize its own work

#### Scenario: Parent is stopped twice
- **WHEN** cancellation or descendant cleanup is requested more than once
- **THEN** all registered children settle at most once and repeated cancellation does not corrupt state

### Requirement: Authoritative agent status projection
The Harness SHALL derive a bounded Agent Status projection from trusted task, journal, environment, and budget state before every model call. The projection MUST NOT accept model-authored counters or verification state as authoritative.

#### Scenario: Later Qwen tool round
- **WHEN** at least one tool result exists before the next Qwen request
- **THEN** the latest model-facing tool result includes a tagged status block with goal/scope, phase/outcome, call counters, evidence counts, pending work, budgets, workspace state, and missing effects

#### Scenario: Initial Qwen round
- **WHEN** no tool result exists yet
- **THEN** the status projection is appended to the copied current request or another backend-safe location without creating a fake new user turn in persistent history

#### Scenario: Model claims a different tool count
- **WHEN** model prose contradicts the Harness tool-call counter
- **THEN** subsequent status and completion decisions continue to use the journal-derived count

### Requirement: Trace and span causality
Model, tool, exploration, worker, compaction, and verifier operations SHALL expose span identifiers and parent relationships sufficient to reconstruct their causal tree, together with bounded timing, token, state, and payload-reference metadata.

#### Scenario: Explore delegates reads
- **WHEN** the parent loop starts an Explore task that invokes multiple file tools
- **THEN** each read span is a descendant of the Explore span and the Explore span is a descendant of the parent model/tool decision

#### Scenario: Flat activity compatibility
- **WHEN** an existing UI consumes only activity strings
- **THEN** it receives a derived bounded activity view while the underlying span relationships remain available for audit

### Requirement: Harness-owned evidence provenance
Verified evidence SHALL be created only by successful environment/tool handlers or deterministic verifiers and SHALL reference its source event. Model prose, TODO state, placeholders, and UI activities MUST NOT create verified evidence.

#### Scenario: File finding cites evidence
- **WHEN** a file reader successfully returns a normalized path and relevant content
- **THEN** the Harness can issue an evidence identifier linked to the read event, path digest, and bounded location metadata

#### Scenario: Model invents an evidence identifier
- **WHEN** a report references an identifier not issued in the current task evidence ledger
- **THEN** quality verification marks the claim unsupported and completion cannot treat it as verified

#### Scenario: Cancelled tool placeholder
- **WHEN** a tool result is represented by a cancelled placeholder
- **THEN** the result contributes no completion effect or verified evidence

### Requirement: Privacy-aware trace storage
The system SHALL keep trace data local by default, store large payloads through content-addressed references, apply bounded previews and redaction to diagnostic projections, and distinguish backend-emitted thinking from unavailable hidden reasoning.

#### Scenario: Tool output contains a credential pattern
- **WHEN** a diagnostic projection is generated from a result containing a recognized credential or secret field
- **THEN** the projection replaces the sensitive value while retaining event type, digest, size, and outcome

#### Scenario: Thinking was disabled or not returned
- **WHEN** the backend did not emit reasoning content
- **THEN** an export states that no backend-emitted reasoning is available and does not synthesize an explanation

#### Scenario: Legacy conversation has activities only
- **WHEN** a pre-journal conversation is exported
- **THEN** the system may label its safe activities as unverified legacy records but MUST NOT reconstruct fictional tool arguments or results
