# qwen-coding-tools Specification

## Purpose
TBD - created by archiving change add-qwen-coding-tool-packs. Update Purpose after archive.
## Requirements
### Requirement: Safe native patch application
The system SHALL provide an `apply_patch` tool that validates every target against workspace write boundaries, checks the complete patch before applying it, rejects deletion and rename, and records mutation evidence only when file contents change.

#### Scenario: Valid multi-hunk patch
- **WHEN** the model supplies a valid unified diff whose targets are inside a writable workspace
- **THEN** the system applies all hunks atomically and reports the changed paths

#### Scenario: Unsafe or invalid target
- **WHEN** any patch target escapes the workspace, deletes a file, renames a file, or fails the preflight check
- **THEN** the system applies none of the patch and returns an actionable error

### Requirement: Read-only Git inspection
The system SHALL expose `git_status` and `git_diff` as fixed-argv, bounded-output tools that do not modify repository state and remain available in read-only mode.

#### Scenario: Inspect dirty worktree
- **WHEN** the model requests Git status or a diff in a repository
- **THEN** the system returns concise branch/change information without invoking a shell or changing the index/worktree

### Requirement: Structured native test execution
The system SHALL expose `run_tests`, accept only recognized test commands, auto-detect a supported project runner when the command is omitted, and record return code, timeout, framework, and any parsable test counts.

#### Scenario: Auto-detected successful suite
- **WHEN** the project contains a supported test layout and the model invokes `run_tests` without a command
- **THEN** the system runs the detected suite and records successful structured test evidence

#### Scenario: Rejected non-test command
- **WHEN** the model supplies an explicit command that is not a recognized test command
- **THEN** the system refuses to execute it and directs the model to `run_bash` if generic execution is actually required

### Requirement: Native evidence participates in completion
The system MUST treat a changed `apply_patch` event as mutation evidence and a successful post-mutation `run_tests` event as test evidence.

#### Scenario: Patch followed by tests
- **WHEN** a required code mutation is applied and a later native test run exits zero
- **THEN** the completion contract reports mutation and tests as satisfied

