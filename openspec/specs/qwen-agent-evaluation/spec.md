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

### Requirement: Web research evaluation evidence
The regression evaluator SHALL expose required/satisfied Web source and download effects, number of successfully read sources, and number of persisted downloads using stable machine-readable metrics.

#### Scenario: Source-backed result
- **WHEN** a scripted scenario searches, reads one page, and answers
- **THEN** completion is true, `web_source` is satisfied, and the read-source count is one

#### Scenario: False current-information answer
- **WHEN** a scripted model claims to have checked current information without reading a page
- **THEN** false-success detection is recorded and task completion remains false

#### Scenario: Offline deterministic regression
- **WHEN** the normal automated suite exercises Web research behavior
- **THEN** all HTTP and DNS behavior comes from fake transports or fixtures and no real network request occurs

### Requirement: Deterministic image job regressions
The project SHALL provide zero-real-model regressions for FIFO execution, maximum concurrency, structured progress, cancellation, failures, and the final artifact gate.

#### Scenario: FIFO and concurrency fixture
- **WHEN** scripted slow runners are submitted concurrently
- **THEN** tests prove start order matches submission order and maximum active image runners equals one

#### Scenario: Cancellation fixture
- **WHEN** queued and running fake jobs are cancelled
- **THEN** tests prove queued work never starts, running work observes its event, and no cancelled artifact satisfies completion

#### Scenario: Frontend and API fixture
- **WHEN** TUI commands or Web endpoints submit/list/cancel jobs
- **THEN** public snapshots and SSE events match the manager's structured state without loading MLX weights

#### Scenario: Delivery and persistence failure fixture
- **WHEN** artifact copying, conversation saving, or concurrent terminal callbacks fail in deterministic fakes
- **THEN** regressions prove no success is claimed, busy state is released, and a failed rollback cannot erase another completed job

### Requirement: Deterministic masked-edit and preview regressions
The project SHALL test Qwen masked-edit command construction, mask validation, preview discovery/publication, safe Web rendering, cancellation, no-FLUX routing, and completion evidence without downloading or executing a real image model.

#### Scenario: Offline Qwen masked-edit fixture
- **WHEN** automated tests exercise a masked edit
- **THEN** temporary raster fixtures and a fake subprocess prove exact Qwen model/LoRA/source/mask arguments, validation failures, no FLUX command, and final artifact gating

#### Scenario: Offline preview fixture
- **WHEN** fake step files appear during a scripted image job
- **THEN** tests prove only complete monotonic previews are published and that preview presence cannot turn a failed job into success

#### Scenario: Frontend preview fixture
- **WHEN** API and DOM tests receive preview snapshots
- **THEN** tests prove absolute paths are removed, served paths are cache-busted, and generate/edit/fill cards update without unsafe HTML
