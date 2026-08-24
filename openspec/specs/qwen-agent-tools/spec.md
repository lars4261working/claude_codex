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

