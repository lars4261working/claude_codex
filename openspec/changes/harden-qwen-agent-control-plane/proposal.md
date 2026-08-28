## Why

CCB currently exposes tool activity while a local Qwen turn is running, but an interrupted or compacted turn can lose the causal link between model messages, tool calls, worker results, and verified findings. This allows a later turn to truthfully see an incomplete context and incorrectly claim that no work happened, leaving the user unable to audit progress or distinguish partial work from verified completion.

## What Changes

- Introduce an append-only, structured trajectory journal for user events, model output, tool calls/results, worker events, compaction, cancellation, verification, and final outcomes.
- Validate tool-call/result pairing and event ordering before every model request; repair interrupted product trajectories with explicit pending or cancelled placeholders while rejecting malformed evaluation fixtures.
- Inject a code-maintained agent status projection into every Qwen model round, including the original goal, current subgoal and phase, tool counters, repeated-call warnings, evidence state, pending work, budgets, workspace state, and unresolved blockers.
- Make stop, timeout, follow-up, late-result, and descendant cancellation behavior explicit at safe loop boundaries, preserving partial evidence instead of converting interruption into an empty turn.
- Move completion authority out of model prose: use explicit `running`, `partial`, `complete`, `stopped`, `blocked`, and `failed` outcomes backed by environment-generated evidence and result/process/quality verification layers.
- Make tool routing path-aware and capable of deterministic escalation when the current tool pack cannot satisfy a discovered need; surface not-found, out-of-scope, and permission failures without silent fallback.
- Add privacy-aware diagnostic and full-local Markdown exports backed by trace/span records. Export only reasoning actually emitted by the backend and never fabricate unavailable hidden reasoning.
- Protect concurrent coding work with task ownership, read-version/hash checks, isolated worktrees for writable workers, descendant cancellation, and post-merge validation.
- Add first-error trajectory-prefix tests, per-feature ablations, prompt snapshots, reliability/veto metrics, and regression fixtures derived from the observed kernel and interrupted iswitch conversations.

## Capabilities

### New Capabilities

- `qwen-agent-trajectory`: Append-only event and span records, trajectory invariants, code-maintained status projection, privacy-aware audit export, and causal handling of interruptions and late results.

### Modified Capabilities

- `qwen-agent-harness`: Replace prose-based completion with externally verified outcomes, evidence ownership, safe-point control flow, and layered verification.
- `qwen-agent-context`: Inject authoritative runtime status, preserve source labels and raw-trace references across compaction, and prevent interrupted tool activity from disappearing from later model context.
- `qwen-tool-selection`: Add path-aware preflight, explicit capability failures, and deterministic escalation from an insufficient tool pack.
- `qwen-task-checkpoints`: Persist pending/cancelled calls, partial evidence, interruption cause, and resumable causal state without treating placeholders as completed effects.
- `qwen-agent-evaluation`: Add first-error attribution, trajectory-prefix evaluation, one-variable ablation, prompt snapshots, consecutive-reliability metrics, and unsupported-claim vetoes.
- `qwen-writable-workers`: Add file/task ownership, optimistic write validation, isolated-worktree rules, idempotent settlement, and cancellation propagation.
- `tui-commands`: Present durable progress/outcome state and provide concise, redacted diagnostic, and warned full-local Markdown export modes.

## Impact

- Primary code areas: `ccb/agent/loop.py`, `completion.py`, `tools.py`, `prompt.py`, `limits.py`, worker orchestration, and new trajectory/verification modules.
- Conversation/UI areas: `ccb/chat/conversation.py`, `engine.py`, `controller.py`, `commands.py`, `tui.py`, `tuiview.py`, and the Web chat event stream.
- Persistence: versioned per-conversation event journals and derived checkpoints under `.ai-shared/`; existing conversation files require tolerant read-time migration.
- Configuration: feature flags, retention/redaction policy, status budgets, retry/watchdog limits, and export policy. Defaults remain local-only and backward-compatible.
- Testing: deterministic malformed-trajectory tests, stop/late-result races, dirty-worktree concurrency cases, path-routing fixtures, prompt snapshots, and paired model/harness evaluation runs.
- Dependencies: no new runtime dependency is required; structured records, hashing, redaction, and persistence remain Python standard-library implementations.
