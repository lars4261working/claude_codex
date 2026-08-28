## ADDED Requirements

### Requirement: Filesystem-aware path preflight
Before loading Qwen, deterministic routing SHALL resolve explicit local paths, classify their existence/type/scope/permission state, and use that state when selecting a tool pack. Path evidence MUST take precedence over a generic-chat lexical classification.

#### Scenario: Existing project path is queried
- **WHEN** the user asks what an existing file or directory inside the authorized workspace is
- **THEN** the turn receives at least the local read/search pack and does not start as tool-free chat

#### Scenario: Existing path is outside read scope
- **WHEN** an explicit path exists but is outside all authorized roots
- **THEN** preflight reports `out_of_scope` with the narrow parent directory suitable for `/scope` and does not pretend that the path was missing

#### Scenario: Path does not exist
- **WHEN** resolution confirms that the explicit path is absent
- **THEN** the user and model receive a machine-readable `not_found` result distinct from permission denial and tool unavailability

### Requirement: Permission-bounded capability escalation
Non-chat Qwen packs SHALL expose a coordination mechanism for requesting a newly discovered capability. The Harness SHALL resolve the request at a safe boundary and MUST filter it through explicit allowlists, permission mode, network policy, and runtime availability before changing the tool schema.

#### Scenario: Read-only investigation discovers a requested fix
- **WHEN** the active contract permits mutation and the model requests mutation capability from a read pack
- **THEN** the next model round receives authorized mutation tools and the escalation is recorded in the trajectory

#### Scenario: Escalation exceeds explicit allowlist
- **WHEN** a requested tool is absent from non-empty `qwen_tool_names`
- **THEN** the request returns a structured denial and the allowlist is not widened

#### Scenario: Web capability is disabled
- **WHEN** a local investigation discovers that current Web documentation is required but Web access is disabled
- **THEN** escalation reports the disabled capability and does not silently answer from model memory

### Requirement: Explicit capability failure states
Tool selection and execution SHALL preserve `not_found`, `out_of_scope`, `permission_denied`, `disabled`, `unavailable`, and `invalid_request` as distinct structured failures through status, checkpoint, and final outcome.

#### Scenario: Tool pack cannot satisfy task
- **WHEN** no authorized tool can satisfy a required task effect
- **THEN** the turn becomes `blocked` with the concrete missing capability rather than running a tool-free model that claims completion

### Requirement: Actionable tool contracts
Every exposed tool schema SHALL describe when to use the tool, when not to use it, material side effects or boundaries, structured failure behavior, and at least one valid argument example. Schema validation MUST fail tests for missing required contract fields.

#### Scenario: Dedicated report tool is exposed
- **WHEN** the structured audit-report tool is part of a pack
- **THEN** its description states that it proposes claims referencing Harness-issued evidence and cannot itself verify or complete the task

#### Scenario: Mutation tool is exposed
- **WHEN** a file mutation tool is available
- **THEN** its contract explains workspace boundaries and stale-read conflict behavior before the model calls it

