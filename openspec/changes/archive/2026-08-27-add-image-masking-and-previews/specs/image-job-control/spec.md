## ADDED Requirements

### Requirement: Stepwise image preview lifecycle
Generate, edit, and Qwen masked-edit (`fill` mode) runners SHALL publish the latest complete stepwise image through monotonic job snapshot fields without using a preview as final artifact evidence.

#### Scenario: A new complete preview appears
- **WHEN** the runner creates a complete `seed_<seed>_step<step>of<total>.png` newer than the published step
- **THEN** the job snapshot advances `preview_path`, `preview_step`, and `preview_seq` and subscribers receive an update

#### Scenario: Preview is partial or malformed
- **WHEN** a matching file is still being written or is not a complete PNG
- **THEN** the job ignores it and continues inference without publishing a broken preview

#### Scenario: Preview callback fails
- **WHEN** a UI observer or Web preview copy raises an exception
- **THEN** image inference and its final success/failure outcome remain governed only by the runner and final artifact gate

#### Scenario: Late preview reaches a terminal job
- **WHEN** a preview callback arrives after a job is terminal
- **THEN** all terminal snapshot fields remain unchanged

### Requirement: Safe frontend preview delivery
The TUI SHALL expose the latest local preview for active/recent image jobs, and the Web server SHALL expose it only through an opaque owned job/revision route that accepts no local path.

#### Scenario: Web receives a preview update
- **WHEN** a running job publishes a verified local preview
- **THEN** ChatHub broadcasts path-free preview metadata and serves the exact current PNG only for the owned opaque job id and revision

#### Scenario: Browser attempts arbitrary preview access
- **WHEN** a client requests traversal or an arbitrary absolute local path as a preview
- **THEN** the existing image route rejects it and no local path is disclosed in job JSON or SSE

#### Scenario: Preview is disabled
- **WHEN** `image_preview_enabled` is false
- **THEN** no stepwise-output argument is added and all existing progress/final artifact behavior remains available

### Requirement: Masked-edit jobs share image queue control
Qwen masked edit recorded as mode `fill` SHALL use the same process-local FIFO, cancellation, progress, history and terminal artifact rules as generate and edit jobs.

#### Scenario: Masked edit is queued behind generation
- **WHEN** a fill job is submitted while a generate job is running
- **THEN** the mode `fill` job remains queued and no second MLX inference subprocess starts

#### Scenario: Running masked edit is cancelled
- **WHEN** the user cancels the masked-edit job
- **THEN** its process tree is cleaned up before `cancelled` is published and no masked-edit artifact satisfies completion
