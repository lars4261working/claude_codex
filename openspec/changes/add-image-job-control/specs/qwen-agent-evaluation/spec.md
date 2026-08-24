## ADDED Requirements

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
