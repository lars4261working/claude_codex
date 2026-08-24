# qwen-task-checkpoints Specification

## Purpose
TBD - created by archiving change add-qwen-resumable-execution. Update Purpose after archive.
## Requirements
### Requirement: Durable compact task checkpoint
The system SHALL atomically persist a versioned checkpoint at action-task start and after each tool result, containing the original task contract, sanitized ordered evidence, todos, phase, missing effects, timestamps, and repair count.

#### Scenario: Process stops after a file edit
- **WHEN** a Qwen action turn has changed a file and is interrupted before verification
- **THEN** the per-conversation checkpoint retains mutation evidence and identifies tests as missing

#### Scenario: Checkpoint data minimization
- **WHEN** a tool result contains stdout, stderr, model reasoning, or a generic shell command
- **THEN** those raw values are not written into the checkpoint

### Requirement: Explicit safe continuation
The system SHALL restore a valid unfinished checkpoint only when `/continue`, an explicit resume option, or a narrowly recognized natural-language continuation request is used.

#### Scenario: Continue unfinished task
- **WHEN** the user invokes `/continue` with a valid unfinished Qwen checkpoint
- **THEN** the system restores its contract, evidence, todos, and repair count and tells the model exactly what remains

#### Scenario: Ordinary follow-up
- **WHEN** the user asks an unrelated non-action question while a checkpoint exists
- **THEN** the system does not silently inject or delete the unfinished task state

#### Scenario: Invalid checkpoint
- **WHEN** stored checkpoint data has an unknown version or invalid shape
- **THEN** the system ignores it safely and reports that no resumable task is available

### Requirement: Checkpoint lifecycle
The system MUST clear the checkpoint only after verified completion, and MUST preserve it after stop, timeout, tool failure, or incomplete verification until a new action task replaces it.

#### Scenario: Verified task completion
- **WHEN** every required effect is satisfied and the turn completes successfully
- **THEN** no unfinished checkpoint remains for that conversation

#### Scenario: Failed verification
- **WHEN** required tests still fail at turn end
- **THEN** the checkpoint remains available for a later continuation

### Requirement: Continuation is user-visible
The system SHALL expose `/continue` separately from conversation `/resume` and SHALL report checkpoint phase and missing effects in user-visible status.

#### Scenario: Help and status
- **WHEN** an unfinished checkpoint exists
- **THEN** command help/status can identify `/continue` and summarize the resumable task without exposing raw tool output

### Requirement: Minimized Web task checkpoints
The checkpoint SHALL preserve Web source/download contract flags while excluding raw source URLs, search queries, retrieved bodies, response headers, and temporary download paths.

#### Scenario: Interrupted research task
- **WHEN** a Web research turn is interrupted after reading a page but before verified completion
- **THEN** the checkpoint retains the Web source obligation but omits the source event so continuation re-reads a source

#### Scenario: Interrupted completed download
- **WHEN** an atomically downloaded workspace file exists at interruption
- **THEN** checkpoint evidence may retain the local artifact path, byte count, digest, and success state without its origin URL

#### Scenario: Older checkpoint
- **WHEN** a version-1 checkpoint has no Web contract fields
- **THEN** it restores with Web source and download requirements disabled and preserves prior behavior
