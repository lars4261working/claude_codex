# qwen-agent-harness Specification

## Purpose
TBD - created by archiving change harden-qwen-agent-execution. Update Purpose after archive.
## Requirements
### Requirement: Effect-based completion contract
The harness SHALL derive a conservative completion contract from the latest explicit user request and the tools available in the current turn. The contract MUST represent required file mutation, test execution, and image output as separate effects, and MUST NOT infer an effect from ambiguous analysis-only language.

#### Scenario: Explicit code fix and test request
- **WHEN** the user explicitly asks the agent to fix code and run all tests while mutation and shell tools are available
- **THEN** the contract requires both a file mutation and a successful test run

#### Scenario: Analysis-only request
- **WHEN** the user asks why a bug occurs or explicitly says not to modify files
- **THEN** the contract does not require a mutation or test effect

### Requirement: Ordered execution phases
The harness SHALL expose the current phase as understand, plan, act, verify, or final and SHALL derive phase transitions from actual tool events. The harness MUST NOT accept final success while any actionable contract effect remains unmet.

#### Scenario: Model reads but does not edit
- **WHEN** a repair contract requires mutation and the model only calls read-only tools before attempting a final answer
- **THEN** the harness rejects that completion and returns the model to the act phase with the missing effect stated

#### Scenario: Tests ran before final edit
- **WHEN** a successful test event occurred before the most recent file mutation
- **THEN** the harness remains in verify and requires a later successful test event

#### Scenario: Contract is fulfilled
- **WHEN** all required effects exist in the correct order
- **THEN** the harness permits final and records no incomplete-task error

### Requirement: Bounded completion correction
The harness SHALL give an unfinished actionable task one additional tool-enabled correction opportunity. If the task is still unfinished or a hard turn limit prevents further action, the harness MUST return an explicit incomplete result and MUST NOT preserve an unsupported success claim as the answer.

#### Scenario: Model acts after correction
- **WHEN** the first final attempt is incomplete and the next model turn performs the missing effects
- **THEN** the harness continues normally and accepts a later verified answer

#### Scenario: Model refuses to act twice
- **WHEN** the model makes a second final attempt with required effects still missing
- **THEN** the result is unsuccessful and names each missing effect without claiming completion

#### Scenario: Error fuse enters a direct final call
- **WHEN** repeated tool errors or a hard limit routes the loop through a direct pure-text finalization path while required effects remain missing
- **THEN** a centralized final contract check still returns an unsuccessful incomplete result

### Requirement: Action-aware thinking policy
The harness SHALL force continuous thinking off for turns with an action completion contract, even when the project setting enables thinking. It SHALL preserve the configured thinking behavior for planning, explanation, and review turns with no action effects.

#### Scenario: Action task with thinking enabled globally
- **WHEN** `qwen_enable_thinking` is true and the user explicitly requests a code modification
- **THEN** tool-round sampling sets `enable_thinking=false`, removes `reasoning_effort`, and emits a visible activity explaining the override

#### Scenario: Planning task with thinking enabled globally
- **WHEN** `qwen_enable_thinking` is true and the user requests a plan without implementation
- **THEN** the configured thinking settings remain unchanged

