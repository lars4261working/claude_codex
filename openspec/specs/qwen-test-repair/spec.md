# qwen-test-repair Specification

## Purpose
TBD - created by archiving change add-qwen-resumable-execution. Update Purpose after archive.
## Requirements
### Requirement: Code changes require post-mutation verification
The system MUST require a successful test event after the latest code mutation whenever `run_tests` is available, unless the user explicitly instructs it not to run tests.

#### Scenario: Fix request without explicit test wording
- **WHEN** the user asks Qwen to modify code and native tests are available
- **THEN** the completion contract remains incomplete until tests pass after the latest mutation

#### Scenario: Explicit test opt-out
- **WHEN** the user clearly says not to run tests
- **THEN** mutation completion does not require a test event and the opt-out is visible in completion metrics

### Requirement: Bounded automatic repair
The system SHALL give the model no more than two corrective tool turns when a post-mutation test fails and the model attempts to finish.

#### Scenario: Repair succeeds
- **WHEN** an initial test fails, the model edits the code, and a later test passes
- **THEN** completion succeeds and the repair count is recorded

#### Scenario: Repair budget exhausted
- **WHEN** tests remain failing after the bounded corrective opportunities
- **THEN** the system returns an honest incomplete result and retains a resumable checkpoint

### Requirement: Test ordering survives resume
The system MUST preserve event sequence ordering across checkpoint restore so a test before the latest mutation cannot satisfy verification.

#### Scenario: Resume after another edit
- **WHEN** a checkpoint contains an old successful test followed by a later mutation
- **THEN** the resumed task still requires a new successful test

