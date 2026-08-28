## ADDED Requirements

### Requirement: Backend-safe runtime status injection
The system SHALL inject the current Harness-generated Agent Status into every Qwen request without persisting it as end-user speech or breaking Qwen3 tool-role semantics.

#### Scenario: First request in a turn
- **WHEN** the turn has no prior tool result
- **THEN** the status is attached to a copied current-request context and the stored user message remains unchanged

#### Scenario: Request after tool execution
- **WHEN** the next Qwen request follows a tool result
- **THEN** the status is attached to that result or an equivalent backend-safe slot rather than creating a new user-role boundary

#### Scenario: Status is rebuilt
- **WHEN** phase, counters, pending work, or budget changes
- **THEN** the next request receives a newly derived status and does not rely on an earlier model-authored summary

### Requirement: Two-tier context preservation
Context reduction SHALL keep immutable raw events or content-addressed payloads outside the prompt and SHALL place task-aware summaries with stable trace/evidence references inside the prompt. A summary MUST identify omitted or unresolved state and MUST NOT promote unverified activity to evidence.

#### Scenario: Large tool result is compacted
- **WHEN** a tool result exceeds the active context budget
- **THEN** the prompt retains a bounded task-relevant summary plus trace reference while the original local payload remains auditable subject to retention policy

#### Scenario: Interrupted call is compacted
- **WHEN** the compacted region contains a pending, cancelled, or failed tool call
- **THEN** the summary preserves that state and does not summarize the call as successful

### Requirement: Source-labelled delegated context
Prompts passed to Explore, writable workers, and optional reviewers SHALL label user instructions, parent-agent instructions, tool results, and cited evidence as distinct sources. Handoffs MUST be self-contained and bounded.

#### Scenario: Explore receives parent guidance
- **WHEN** the parent delegates a repository search
- **THEN** the child prompt distinguishes the original user goal from the parent's bounded search scope and from any previously observed tool data

#### Scenario: Reviewer receives evidence
- **WHEN** a reviewer checks a proposed finding
- **THEN** original evidence and proposed claims have separate labels and proposer reasoning is excluded

### Requirement: Interrupted work remains visible to later turns
When a Qwen turn stops or fails after activity, subsequent context SHALL include the trusted outcome, covered scope, verified evidence summary, pending effects, and trace reference. It MUST NOT reduce the turn to an empty assistant message.

#### Scenario: Explore was stopped after seven reads
- **WHEN** the next user asks what was done
- **THEN** Qwen receives the recorded tool count, verified read/evidence summary, incomplete outcome, and uncovered work rather than concluding that no tool was called

#### Scenario: Legacy activity-only turn
- **WHEN** no structured trace exists for an old interrupted turn
- **THEN** context includes only safely recognized activity as explicitly unverified legacy information

