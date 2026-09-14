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

### Requirement: Masked inpainting command
The TUI SHALL provide `/inpaint <source> <mask> -- <prompt>` to submit a Qwen per-step mask-constrained edit (persisted as mode `fill`) and SHALL validate the two local paths before accepting expensive work.

#### Scenario: Valid inpaint command
- **WHEN** the user supplies an existing source, matching mask, separator, and prompt
- **THEN** the controller queues a mode `fill` job and reports its id through the existing job controls

#### Scenario: Invalid inpaint syntax
- **WHEN** a path, separator, or prompt is missing
- **THEN** the TUI reports the exact usage without submitting a job

### Requirement: Preview-aware job listing
The TUI job display SHALL include the latest preview step and path when a preview is available.

#### Scenario: List a job with preview
- **WHEN** `/jobs` lists a running or recent job whose snapshot has a preview
- **THEN** the output shows the preview step and a usable local path in addition to numeric progress

### Requirement: Artifact command
The TUI SHALL provide `/artifact` to list artifacts landed on this machine and to
import one into the current conversation. It MUST be registered as a single entry in
the command registry so help text, tab completion, and did-you-mean derive from it
without further edits, and it MUST NOT be dispatched by a name comparison in the
controller or the view.

#### Scenario: List landed artifacts
- **WHEN** the user invokes `/artifact` with no argument
- **THEN** the TUI lists the artifacts discovered on this machine, newest first, with
  title, artifact id, and age, or states that none were found and how to supply a path

#### Scenario: Import by URL, id, or list position
- **WHEN** the user invokes `/artifact` with an artifact URL, an artifact id, or a
  position from the last listing
- **THEN** the matching landed artifact is imported into the current conversation and
  the TUI confirms the title and imported size

#### Scenario: Import by path
- **WHEN** the user invokes `/artifact` with a filesystem path to an artifact HTML file
- **THEN** that file is imported without consulting discovery

#### Scenario: Argument matches nothing
- **WHEN** the argument matches no landed artifact and is not an existing path
- **THEN** the TUI says the artifact has not been landed locally and states the one
  action that fixes it, rather than reporting an internal lookup failure

### Requirement: Import runs as interruptible background work
Artifact import SHALL run through the controller's background execution path, sharing
the busy lock with message sending, so that it cannot overlap a reply in progress and
can be interrupted by `/stop`.

#### Scenario: Import while a reply is running
- **WHEN** `/artifact` is invoked while a backend reply is in flight
- **THEN** the TUI reports that work is already in progress instead of starting a
  concurrent import

#### Scenario: Import is interrupted
- **WHEN** the user invokes `/stop` during a large import
- **THEN** the import stops and no partial artifact message is left in the conversation

