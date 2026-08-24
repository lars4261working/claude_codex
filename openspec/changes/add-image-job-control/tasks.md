## 1. Job Model and Scheduler

- [x] 1.1 Implement `ImageJob`, immutable public snapshots, legal state transitions, ids, queue positions, and bounded recent history.
- [x] 1.2 Implement a process-global single-worker FIFO manager with submit/get/list/wait/cancel/shutdown and isolated callback failures.
- [x] 1.3 Add deterministic manager tests for FIFO, max concurrency one, terminal immutability, failure, missing artifact, and shutdown.

## 2. Image Runner Integration

- [x] 2.1 Add structured step/total/elapsed callbacks to synchronous `imagegen.generate/edit` while preserving existing APIs and heartbeats.
- [x] 2.2 Map timeout, user stop, runner failure, missing output, and success into exact job terminal states with bounded subprocess/drain cleanup.
- [x] 2.3 Require the edit runner for image-conditioned tasks and add regressions for generate-only installations.

## 3. Qwen Tool Integration

- [x] 3.1 Change Qwen `generate_image` execution to submit-and-wait, surface id/position/progress, and cancel its exact job on `/stop`.
- [x] 3.2 Record image effect evidence only for a succeeded job whose artifact exists and preserve incomplete checkpoint behavior otherwise.
- [x] 3.3 Add scripted loop regressions for queued/running/cancelled/failed/succeeded jobs without real MLX weights.

## 4. TUI and Web Controls

- [x] 4.1 Route controller `/image` through the manager, retain image-busy across owned jobs, and persist terminal conversation output safely.
- [x] 4.2 Add `/jobs` and `/cancel [job-id|latest]`, help/completion/status output, and `/stop` running-job behavior.
- [x] 4.3 Add Web submit/list/cancel endpoints, Host/Origin enforcement, 202/status semantics, and SSE `image_job` broadcasts.
- [x] 4.4 Add Web `/image` submission shortcut and job cards with queue/progress/elapsed/cancel UI.

## 5. Verification and Documentation

- [x] 5.1 Add controller, command, server, API/SSE, frontend, and completion regressions using isolated fake managers/runners.
- [x] 5.2 Update README, usage, architecture, local image specs, and test checklist with process-local/serial/no-mask/no-preview boundaries.
- [x] 5.3 Run focused and full suites, strict OpenSpec validation, cancellation smoke, Git/secret checks, and document why no 34-minute rerun is required.
