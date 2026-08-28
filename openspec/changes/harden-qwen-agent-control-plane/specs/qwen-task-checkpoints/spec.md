## ADDED Requirements

### Requirement: Trajectory-derived resumable state
Checkpoints SHALL be generated from trusted trajectory, contract, evidence, and outcome projections rather than independently reconstructed activity strings. They SHALL support bounded read-only audits as well as action tasks when meaningful work can span interruption.

#### Scenario: Read-only audit is stopped
- **WHEN** a long audit is stopped after verified reads or findings
- **THEN** its checkpoint retains target, declared scope, coverage, evidence identifiers, pending work, and stopped outcome without storing raw source bodies

#### Scenario: No meaningful long task exists
- **WHEN** an ordinary chat turn has no resumable contract, evidence, or pending work
- **THEN** the system does not create a resumable checkpoint merely because a model response was generated

### Requirement: Pending and cancelled call preservation
A checkpoint SHALL represent pending, cancelled, failed, and unknown-after-restart tool/worker states explicitly. These states MUST NOT satisfy completion effects or be restored as successful results.

#### Scenario: Process restarts with an in-flight call
- **WHEN** the last durable event is tool-start with no settlement
- **THEN** restore marks the call `unknown-after-restart`, requires safe re-observation or re-execution, and does not invent its output

#### Scenario: User stopped a worker bundle
- **WHEN** descendant workers were cancelled before merge
- **THEN** the checkpoint records their terminal states and keeps the parent mutation effect unsatisfied

### Requirement: Idempotent checkpoint reconciliation
Restoring or settling the same checkpoint more than once SHALL produce the same trusted state. A late event SHALL be linked and re-evaluated without rewriting the checkpoint's source journal or duplicating effects.

#### Scenario: Continue is invoked twice
- **WHEN** the same unfinished task is resumed more than once without new evidence
- **THEN** events and evidence are not duplicated and missing effects remain stable

#### Scenario: Late real result is observed
- **WHEN** a late tool result is appended after a placeholder
- **THEN** checkpoint regeneration evaluates the real event once and preserves the earlier interruption record

### Requirement: Versioned tolerant migration
The system SHALL read legacy version-1 checkpoints and conversations without destructive rewrite and SHALL write the new schema atomically. Unknown future versions MUST fail closed with an actionable diagnostic.

#### Scenario: Legacy action checkpoint
- **WHEN** a valid version-1 checkpoint is resumed
- **THEN** its existing contract/evidence is retained, new trajectory-only fields use safe defaults, and no successful effect is invented

#### Scenario: Unsupported checkpoint version
- **WHEN** a checkpoint version is newer than the reader supports
- **THEN** the system preserves the stored data, declines automatic continuation, and reports the version mismatch

