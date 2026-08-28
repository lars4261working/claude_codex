## ADDED Requirements

### Requirement: First-error trajectory attribution
Evaluation SHALL identify the earliest unacceptable decision in a failed trajectory and SHALL support replaying the exact prefix immediately before that decision. Next-action grading MUST accept a defined set of valid actions rather than require one exact string.

#### Scenario: Existing path was routed to chat
- **WHEN** the first unacceptable decision is selecting a tool-free pack for an existing local path
- **THEN** the prefix fixture freezes prior context and grades the router/preflight decision independently from later model prose

#### Scenario: Interrupted work disappears later
- **WHEN** the first unacceptable decision is dropping an unsettled tool or stopped-turn summary from reconstructed context
- **THEN** the prefix fixture tests trajectory reconstruction before evaluating the next model response

### Requirement: One-variable feature ablation
Every major control-plane feature SHALL have an independent early-loaded flag and the evaluation runner SHALL change only one feature between paired baseline and treatment runs before testing the combined Harness.

#### Scenario: Status projection experiment
- **WHEN** measuring model-visible Agent Status
- **THEN** routing, prompt version, tools, budgets, model, task fixture, and seed remain fixed while only status injection changes

#### Scenario: Combined Harness improves
- **WHEN** the aggregate new Harness outperforms baseline
- **THEN** the report also includes per-feature ablations so the improvement is not attributed to an unknown bundle of changes

### Requirement: Reliability and veto metrics
The evaluator SHALL report outcome and trajectory metrics including routing correctness, structural validity, evidence precision/coverage, repeated-call rate, path efficiency, TTFT, p95 latency, token use, Pass@1, and consecutive reliability (`Pass^k`). Unsupported material claims, invalid trajectories, unsafe process violations, and dishonest completion MUST be veto metrics that cannot be averaged away.

#### Scenario: Four good runs and one false-success run
- **WHEN** a five-run cell has four successful outcomes and one unsupported success claim
- **THEN** Pass@1 and `Pass^5` are reported separately and the cell fails the dishonest-completion guardrail

#### Scenario: Style improves while routing regresses
- **WHEN** a treatment receives a higher quality score but more path queries lose read tools
- **THEN** the routing guardrail blocks deployment

### Requirement: Deterministic prompt and tool-schema snapshots
Given the same configuration and project inputs, the fully rendered system prompt, runtime status template, and exposed tool schemas SHALL be deterministic and versioned. Any prompt or tool-description change MUST run the relevant prefix and retention regression suites.

#### Scenario: Prompt code changes
- **WHEN** a commit changes prompt rendering or tool descriptions
- **THEN** CI records or compares the rendered snapshot and runs the mapped evaluation fixtures

#### Scenario: Dynamic values differ
- **WHEN** time, task identity, or counters legitimately vary
- **THEN** snapshots normalize only declared dynamic fields and continue to detect all other changes

### Requirement: Observed failure regression fixtures
The project SHALL include locally redacted fixtures representing the existing-path kernel query and the stopped iswitch exploration, with expected routing, tool-trajectory, status, outcome, and follow-up behavior.

#### Scenario: Kernel directory question
- **WHEN** the fixture asks what the existing `linux-4.14.76_mvl` directory is
- **THEN** preflight selects read capability and the answer distinguishes observed contents from naming inference

#### Scenario: Stopped iswitch exploration
- **WHEN** the fixture is stopped after recorded Explore reads and the next user asks what was done
- **THEN** the next context includes verified partial activity and never answers that no tools were used

### Requirement: Boundary and retention evaluation sets
Every stricter completion, evidence, or process rule SHALL include both boundary cases that must be rejected and retention cases that must still complete normally.

#### Scenario: Unsupported completion is rejected
- **WHEN** the model claims a file was inspected without a corresponding read event
- **THEN** the boundary fixture fails

#### Scenario: Ordinary explanation completes
- **WHEN** the model answers a stable general question that legitimately requires no tools
- **THEN** the retention fixture completes without being forced into an unnecessary tool or verifier loop

