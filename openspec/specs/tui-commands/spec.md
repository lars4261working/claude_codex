# tui-commands Specification

## Purpose
TBD - created by archiving change harden-qwen-agent-execution. Update Purpose after archive.
## Requirements
### Requirement: Cursor visibility fallback
The TUI SHALL continue initialization when the active terminal rejects the request to make the cursor visible. It MUST catch only the terminal capability error at that operation and continue configuring keyboard input and the controller.

#### Scenario: Minimal terminal rejects curs_set
- **WHEN** `curses.curs_set(1)` raises `curses.error`
- **THEN** the TUI continues startup instead of exiting with a traceback

### Requirement: Unambiguous usage labels
The TUI statistics line SHALL label persisted conversation estimates, cumulative session input/output, and the prior turn input total as different measurements. It MUST NOT label an accumulated multi-round input total as the current context size.

#### Scenario: Conversation and model usage differ
- **WHEN** the saved conversation estimate is 248 tokens and the prior Qwen turn consumed 33.8k input tokens across tool rounds
- **THEN** the footer presents them as `對話估算` and `上回合 in` rather than displaying both as context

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
