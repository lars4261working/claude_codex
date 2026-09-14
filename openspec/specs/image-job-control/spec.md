# image-job-control Specification

## Purpose
Define queued image-job execution, observable lifecycle and progress, precise cancellation, frontend controls, and verified artifact delivery.
## Requirements
### Requirement: Single-worker FIFO image queue
The system SHALL assign every submitted image generation/edit request a stable job id and SHALL execute non-cancelled jobs in FIFO order with no more than one image inference running in a process.

#### Scenario: Multiple jobs are submitted
- **WHEN** two image jobs are submitted before the first completes
- **THEN** both receive distinct ids, the second remains queued, and its runner does not start until the first reaches a terminal state

#### Scenario: Heavy inference concurrency
- **WHEN** any image job is running
- **THEN** the process starts no other image inference subprocess

### Requirement: Observable immutable lifecycle
Each job SHALL expose a public snapshot with mode, prompt summary, source count, state, queue position, timestamps, elapsed time, progress, output, and error; terminal states MUST be immutable.

#### Scenario: Successful lifecycle
- **WHEN** a runner starts and produces an existing output artifact
- **THEN** the job transitions `queued → running → succeeded` and exposes the artifact path

#### Scenario: Runner failure or missing artifact
- **WHEN** the runner errors, times out, or reports success without an existing output file
- **THEN** the job reaches `failed` with an actionable error and never reports success

#### Scenario: Terminal job receives late progress
- **WHEN** a callback arrives after a job is terminal
- **THEN** state and public progress remain unchanged

### Requirement: Structured progress
Image execution SHALL report numeric step, total steps, and elapsed seconds to the job manager without requiring a frontend to parse human heartbeat text.

#### Scenario: mflux emits step output
- **WHEN** the image runner output advances from `1/8` to `2/8`
- **THEN** the job snapshot updates monotonically to step 2 of 8 and subscribers receive an `image_job` update

#### Scenario: Runner has not emitted a step
- **WHEN** model loading is still in progress
- **THEN** the job remains running with elapsed time visible and no fabricated completed step

### Requirement: Precise cancellation
The system SHALL cancel a queued job without starting it and SHALL cancel a running job through its own stop event, waiting for the runner subprocess tree to exit before publishing `cancelled`.

#### Scenario: Queued job is cancelled
- **WHEN** the user cancels a queued id
- **THEN** it becomes cancelled immediately and its runner is never invoked

#### Scenario: Running job is cancelled
- **WHEN** the user cancels the running id or invokes stop
- **THEN** imagegen terminates or kills its process group and the job reaches cancelled within the bounded shutdown interval only after the direct child and descendants have exited

#### Scenario: Runner spawned a descendant
- **WHEN** a runner shell exits on TERM but a descendant ignores TERM and retains the output pipe
- **THEN** imagegen escalates the same process group to KILL and the next FIFO job does not start while that descendant remains alive

#### Scenario: Unknown or terminal id
- **WHEN** cancel targets an unknown or already terminal job
- **THEN** the system returns a clear no-op/error and does not affect any other job

### Requirement: Qwen waits for artifact completion
The Qwen image tool SHALL submit a job and wait for its terminal result, and SHALL record image completion evidence only for a succeeded job whose output still exists.

#### Scenario: Job is only queued
- **WHEN** the Qwen tool's job has not started or is running
- **THEN** the turn remains in progress and no image effect is satisfied

#### Scenario: Job succeeds
- **WHEN** the waited job succeeds with an existing artifact
- **THEN** the tool emits the image, records artifact evidence, and allows the image completion contract to proceed

#### Scenario: Stop while waiting
- **WHEN** the user stops the Qwen turn while its image job is queued or running
- **THEN** that job is cancelled and the turn reports an honest stopped/incomplete result

### Requirement: TUI and Web job controls
The TUI SHALL expose `/jobs` and `/cancel [job-id|latest]`, and the local Web server SHALL expose submit/list/cancel image-job endpoints plus SSE job updates under existing Host/Origin protections.

#### Scenario: TUI queues another image
- **WHEN** an image job owns the controller busy state and the user invokes another `/image`
- **THEN** the second job is accepted into the queue while ordinary chat remains locked

#### Scenario: Web submits a job
- **WHEN** a valid local-origin request posts an image prompt
- **THEN** the server returns HTTP 202 with job id and queue position and broadcasts later status changes

#### Scenario: Web cancels a job
- **WHEN** the local Web client cancels a queued or running id
- **THEN** the response and SSE snapshots reflect that exact job without stopping unrelated work

#### Scenario: Terminal conversation persistence fails
- **WHEN** a terminal image job cannot save its user/assistant conversation pair
- **THEN** the in-memory pair is rolled back, the owned job is removed from busy state in a finally path, and TUI/Web reports the persistence failure without claiming the conversation was saved

#### Scenario: Concurrent terminal callbacks
- **WHEN** two terminal image callbacks attempt to persist into the same conversation concurrently and one save fails
- **THEN** snapshot, save, and rollback are serialized so one callback cannot remove the other callback's successfully persisted pair

#### Scenario: Generated artifact cannot enter the conversation image store
- **WHEN** inference succeeds but the output cannot be copied into the conversation's served image directory
- **THEN** the assistant message is persisted as failed with the original output path and MUST NOT claim that the image was displayed

#### Scenario: Local server origin authority is deceptive
- **WHEN** a request uses a localhost-prefix hostname, userinfo, non-HTTP origin, or an origin/Host port different from the bound server
- **THEN** the local Web API returns forbidden without submitting, listing, or cancelling an image job

### Requirement: Honest edit availability
The system MUST verify the edit runner when an image-conditioned edit is requested and MUST NOT expose a known-failing edit path.

#### Scenario: Generate runner exists but edit runner does not
- **WHEN** a turn includes an image edit instruction and only the text-to-image runner is installed
- **THEN** the backend reports the missing edit capability rather than offering `generate_image` and failing after a long model turn

### Requirement: End-to-end image delivery evidence
An image-producing backend turn SHALL count delivery as successful only after its emitted artifact is copied into the conversation image store. A delivery failure MUST override backend success and remain machine-readable in completion evidence.

#### Scenario: Backend emits an image that cannot be stored
- **WHEN** a backend reports success and emits a local image path but the conversation store rejects or cannot copy that path
- **THEN** the final result is failed, contains no served image, replaces any success claim with an actionable delivery error, and records `image_delivery` as a missing completion effect

### Requirement: Process-local persistence boundary
Image inference handles SHALL remain process-local, and shutdown SHALL cancel non-terminal jobs without claiming that denoising can resume after restart. A versioned unified Job journal SHALL retain only bounded diagnostic lifecycle metadata when enabled; retained records MUST NOT replay image inference, replace completion evidence, or imply that an unknown process has been cleaned up.

#### Scenario: Process shuts down
- **WHEN** queued or running jobs exist during clean shutdown
- **THEN** they are cancelled with bounded cleanup while already succeeded artifacts remain untouched

#### Scenario: Process restarts with diagnostic history
- **WHEN** the application opens diagnostic records from an earlier runtime with unfinished image work
- **THEN** it shows interrupted execution with unknown resource state and performs no inference until an explicit new submission

#### Scenario: Rollback to baseline
- **WHEN** the older application reads the same conversations after unified jobs are disabled
- **THEN** its process-local image manager and existing artifacts remain usable while the independent Job sidecar is ignored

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

