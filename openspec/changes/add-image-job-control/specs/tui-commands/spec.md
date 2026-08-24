## ADDED Requirements

### Requirement: Image job commands
The TUI SHALL provide `/jobs` to list active/recent image jobs and `/cancel [job-id|latest]` to cancel a precise queued/running job, while `/stop` cancels the currently running image job when image work owns the busy state.

#### Scenario: List image work
- **WHEN** the user invokes `/jobs`
- **THEN** the TUI shows each active/recent id, mode, state, queue position or step progress, and elapsed time

#### Scenario: Cancel by id
- **WHEN** the user invokes `/cancel <job-id>` for a queued or running job
- **THEN** only that job receives cancellation and the TUI confirms its resulting state

#### Scenario: Cancel latest
- **WHEN** the user invokes `/cancel` or `/cancel latest`
- **THEN** the controller selects the latest cancellable image job or reports that none exists

#### Scenario: Queue with image command
- **WHEN** `/image <prompt>` is used while another controller-owned image job is active
- **THEN** the TUI accepts the new job, reports its id and queue position, and continues exposing `/jobs`, `/cancel`, and `/stop`
