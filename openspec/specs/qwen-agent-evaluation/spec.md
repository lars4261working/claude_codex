# qwen-agent-evaluation Specification

## Purpose
TBD - created by archiving change harden-qwen-agent-execution. Update Purpose after archive.
## Requirements
### Requirement: Deterministic completion regression suite
The project SHALL provide scripted, zero-real-model regression scenarios for completion contracts and agent convergence. Each scenario MUST assert the final completion state as well as tool calls and file or command effects.

#### Scenario: Read-only work cannot satisfy repair
- **WHEN** a scripted model reads the requested files and then claims completion without editing
- **THEN** the regression suite fails that completion and verifies that a correction turn is requested

#### Scenario: Correct repair passes
- **WHEN** a scripted model reads, edits, and runs a recognized test command successfully after the edit
- **THEN** the scenario reports complete and all fixture assertions pass

### Requirement: Evaluation metrics schema
The regression evaluator SHALL expose task completion, required-effect coverage, false-success detection, elapsed time, model rounds, tool calls, and token usage as named metrics. Image scenarios SHALL additionally reserve fields for edit-target hit and unchanged-content preservation, even when those visual fields require an external manual or nightly evaluator.

#### Scenario: Machine-readable result
- **WHEN** a benchmark scenario completes
- **THEN** its result can be serialized with stable metric names without parsing human-facing TUI text

#### Scenario: Completion metrics survive the turn
- **WHEN** a Qwen turn produces completion metrics
- **THEN** the metrics are stored on the assistant conversation message and emitted with `assistant_done` without being inserted into future prompt text

### Requirement: No production workspace mutation
Automated regression fixtures SHALL run in temporary workspaces and MUST NOT modify the caller's project or `.ai-shared` runtime records.

#### Scenario: Regression suite runs
- **WHEN** the completion benchmark is executed from the repository
- **THEN** all fixture writes occur under temporary directories and the repository status is unchanged except for deliberate source changes

