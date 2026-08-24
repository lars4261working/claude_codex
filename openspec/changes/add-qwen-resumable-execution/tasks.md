## 1. Checkpoint Model and Persistence

- [x] 1.1 Add a versioned checkpoint module that validates contracts/events/todos and strips raw outputs and generic commands.
- [x] 1.2 Add optional per-conversation Qwen checkpoint persistence with backward-compatible load/save helpers.

## 2. Harness Restore and Lifecycle

- [x] 2.1 Add checkpoint callback/resume inputs to Qwen backend and `LoopConfig` without affecting other backends.
- [x] 2.2 Publish an initial checkpoint and tool-boundary updates, restore valid contract/evidence/todos, and clear only verified completion.
- [x] 2.3 Preserve incomplete checkpoints across stop, timeout, client/tool failure, and invalid finalization.

## 3. Continuation Experience

- [x] 3.1 Add strict natural-language continuation detection and engine restore plumbing.
- [x] 3.2 Add `/continue` as a Qwen task command distinct from conversation `/resume`, with no-task feedback.
- [x] 3.3 Show resumable phase/missing effects in status without exposing raw tool output.

## 4. Test Verification and Repair

- [x] 4.1 Make code mutation require post-mutation tests when `run_tests` is available, with explicit opt-out metrics.
- [x] 4.2 Replace the single generic correction flag with a persisted maximum of two test-repair corrections.
- [x] 4.3 Preserve event ordering and repair count across resume.

## 5. Verification

- [x] 5.1 Add checkpoint validation, minimization, lifecycle, conversation compatibility, and continuation tests.
- [x] 5.2 Add loop regressions for implicit verification, opt-out, successful repair, exhausted repair, and resume ordering.
- [x] 5.3 Run focused and full suites, an isolated Qwen continuation benchmark, and strict OpenSpec validation.
