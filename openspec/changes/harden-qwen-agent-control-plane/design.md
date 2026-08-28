## Context

CCB already has several useful pieces of a Qwen harness: `ToolEvent` completion evidence, an effect-based completion contract, a model-visible status string appended to tool results, compact resumable checkpoints, persisted activity/part lists, and detached worktrees for writable workers. These pieces solve local problems but do not yet share one durable causal model.

The observed failure demonstrates the gap. A long read-only exploration emitted many visible activities and was then stopped. The next Qwen turn received a conversation-level summary rather than a structurally complete tool trajectory, so it concluded that no tools had run. The UI knew more than the model, while neither side had an immutable record linking model round, tool call, tool result, exploration update, cancellation, and final outcome.

Current constraints:

- Qwen is a stateless MLX HTTP backend, so CCB rebuilds its message list on every request.
- Qwen3's chat template gives special meaning to the last real user message. Runtime status must not be injected as a separate fake user turn after tool activity.
- CCB uses only the Python standard library at runtime and defaults to local/offline operation.
- Existing conversation JSON, checkpoints, commands, tests, and archived OpenSpec capabilities must remain readable.
- The repository can be dirty and another coding process can be active. Planning and implementation must not overwrite unrelated work.
- Backend-emitted thinking may be recorded when enabled; hidden reasoning that the backend never returns does not exist as exportable data.

## Goals / Non-Goals

**Goals:**

- Make every Qwen turn causally auditable from user input through model calls, tools, workers, verification, and terminal outcome.
- Ensure every model request sees a structurally valid trajectory plus an authoritative, code-computed status projection.
- Preserve useful partial results across stop, timeout, compaction, restart, and ordinary follow-up.
- Separate transport success, semantic task outcome, evidence, and user-facing prose.
- Prevent a model from manufacturing evidence or approving its own unverified completion.
- Provide path-aware tool selection and permission-bounded capability escalation.
- Make concurrent writes detect stale reads and conflicting task ownership before overwriting files.
- Provide privacy-aware Markdown exports and evaluation fixtures that can attribute the first erroneous decision.

**Non-Goals:**

- Exposing chain-of-thought or hidden reasoning that a model backend did not emit.
- Replacing the current Qwen model, fine-tuning it, or claiming that Harness changes eliminate every model-level error.
- Turning one vague request to audit an entire kernel into a claim of exhaustive bug discovery.
- Replacing the existing conversation store, completion contract, checkpoint system, or worker implementation wholesale.
- Allowing two agents to edit overlapping core modules merely because both use a shared journal.
- Sending raw traces, source code, prompts, or paths to an external service by default.

## Decisions

### 1. Add an append-only per-turn trajectory journal

Each Qwen turn receives a random `trace_id` and `turn_id`. A single writer appends bounded JSON Lines records under:

```text
.ai-shared/chat/traces/<conversation-id>/<turn-id>.jsonl
.ai-shared/chat/traces/<conversation-id>/blobs/<sha256>
```

Every event contains at least:

```text
schema_version, sequence, timestamp,
trace_id, turn_id, span_id, parent_span_id,
kind, source, task_id, state, payload, payload_ref
```

Event kinds include turn/model/tool/worker lifecycle events, status snapshots, compaction, user follow-ups, cancellation, verification, and terminal outcome. Large or sensitive payloads are stored as content-addressed blobs; journal events retain a digest, byte count, media type, and redacted preview. Blob creation uses temporary-file-plus-replace and restrictive local permissions. Key causal boundaries—model tool-call emission before execution, tool settlement, and terminal outcome—are flushed before continuing.

Conversation JSON remains the user-facing summary and compatibility layer. Checkpoints and UI messages become projections of the journal, not competing sources of truth.

Alternative considered: add more strings to `activities`. Rejected because a flat list has no call identifiers, parent/child relation, durable pending state, or trustworthy result provenance.

### 2. Validate a model-facing trajectory at every safe point

A `TrajectoryValidator` runs before each model call and before terminal settlement. It enforces:

- strictly increasing per-turn sequence numbers;
- unique call/span identifiers;
- exactly one model-facing result for every emitted tool call;
- valid parent task relationships;
- no completed evidence derived from pending or cancelled placeholders;
- no descendant remaining live after its parent settles.

Product mode repairs an interrupted call by appending an explicit `pending`, `cancelled`, or `unknown-after-restart` placeholder. Evaluation/training mode rejects the malformed fixture instead of synthesizing data. A late real result is appended as a new `tool_result_late` event linked to the original call; it never rewrites or silently replaces the earlier placeholder.

Safe points are: after persisting model output, before starting each tool, after each tool settles, before the next model request, before verification, and before final persistence. `/stop` sets an urgent cancellation token and is consumed at the next safe point. Ordinary follow-ups are queued and become visible events after the current safe unit; a read-only `/status` query may be answered directly from the journal without invoking Qwen.

Alternative considered: immediately splice asynchronous results into the middle of message history. Rejected because it changes causal order and creates training-incompatible tool-call/result sequences.

### 3. Derive one authoritative Agent Status projection

`AgentStatus` is calculated only from the task contract, trajectory journal, environment, and Harness counters. It includes:

- original goal and bounded audit scope;
- current subgoal, phase, and semantic outcome;
- model/tool round counts and repeated-call fingerprints;
- candidate/verified/rejected evidence counts;
- pending call and worker identifiers;
- remaining time, iteration, output, and retry budgets;
- project root, permission mode, Git branch/dirty state, and detected ownership conflicts;
- missing effects, unresolved questions, and queued follow-ups.

The model cannot submit or edit these fields. For the first model request, CCB appends a tagged status block to the copied current-user message. For later requests it appends the block to the most recent tool result, preserving the current Qwen3 template behavior. The status is a lossy projection; raw journal events remain available by trace reference.

Alternative considered: follow the generic pattern of adding a new user-role status message. Rejected for this backend because current project evidence shows that an extra real-looking user boundary can clear or distort Qwen3 multi-step tool context.

### 4. Separate semantic outcome from transport success and prose

The turn state machine uses:

```text
running -> complete | partial | stopped | blocked | failed
```

`ok` remains temporarily for compatibility but represents transport/execution health, not proof that the user's task is complete. The terminal `outcome` is decided by the control plane:

- `complete`: all required result and process checks pass;
- `partial`: useful verified work exists but declared scope/effects are incomplete;
- `stopped`: user cancellation settled and partial evidence was preserved;
- `blocked`: a concrete permission, missing-input, or external-state condition prevents progress;
- `failed`: infrastructure or unrecoverable execution failure prevented a reliable result.

Verification is layered:

1. Result verifier reads tool/environment facts and completion effects.
2. Process verifier checks trajectory structure, permissions, ordering, ownership, and prohibited shortcuts.
3. Quality verifier checks claims against evidence IDs and a task-specific rubric. It cannot override a deterministic failure. Any optional LLM reviewer receives original evidence and the proposed report, not the proposer's hidden reasoning, and its uncertainty is preserved.

For long read-only audits, the Harness creates an audit contract containing target identity, declared scope, coverage, and stopping budget. `complete` means that bounded contract was completed; it never means the entire Linux kernel is bug-free. A structured report submission references Harness-issued evidence IDs. Model-authored labels are proposals, not verification.

### 5. Extend existing completion evidence rather than duplicating it

Existing `completion.ToolEvent` remains the compact result-verifier input. Tool handlers additionally emit provenance-rich evidence records that point back to journal events. File evidence records contain normalized path, observed digest, optional line/snippet digest, and successful tool state. Test evidence contains command classification, exit status, counts, and the last relevant mutation sequence. Placeholder, model prose, and UI activity never create verified evidence.

Checkpoints are regenerated from these trusted projections. They remain deliberately smaller than the raw trace and exclude generic shell text, raw Web content, and reasoning.

### 6. Add filesystem-aware preflight and bounded tool escalation

Before model loading, routing performs a deterministic preflight over explicit local paths:

- an existing readable path inside an authorized root selects at least the read pack;
- an existing project directory plus an audit request selects the bounded audit/read pack;
- an existing path outside current scope returns an actionable `/scope <parent>` explanation;
- missing, invalid, permission-denied, and out-of-scope paths remain distinct machine-readable states.

Minimal non-chat packs include a `request_capability` coordination tool. It can ask for a named capability such as mutation, tests, document parsing, or Web reading. At the next safe boundary the Harness resolves the request against permission, explicit allowlists, runtime availability, and task contract, then either updates the tool schema or returns a structured denial. Escalation is journaled and cannot widen `qwen_tool_names` or security boundaries.

Every tool description is validated to contain intended-use guidance, boundary/failure semantics, and at least one argument example. This reduces reliance on the model inferring subtle contracts from a name alone.

### 7. Add parent-turn stale-read and ownership protection

Detached worktrees and scoped worker bundles remain the preferred worker isolation. The new control plane adds protection for the parent worktree and for multiple CCB processes:

- each turn has a task identity and may atomically claim exact paths before mutation;
- successful reads populate a `ReadVersionLedger` with existence, type, and SHA-256;
- a write compares the current file state to the last observed version immediately before mutation;
- a mismatch fails closed with a re-read/conflict result instead of overwriting;
- worker settlement remains idempotent and cancellation cascades to registered descendants;
- post-merge validation checks both file union and semantic project checks.

Claims are advisory for unknown external editors, so digest comparison is still mandatory. Stale leases are recoverable using task terminal state plus process liveness/expiry; a live conflicting owner is never silently stolen.

### 8. Make export a privacy-aware projection of the trace

`/export` remains backward-compatible and gains explicit modes:

- `concise`: conversation prose and short activity summaries;
- `diagnostic-redacted`: causal spans, tool names, normalized outcomes, evidence IDs, timings, and redacted arguments/results;
- `full-local`: locally available prompts, backend-emitted thinking, tool arguments/results or blob references, verifier records, and outcome metadata, with a prominent sensitivity warning.

The redactor uses deterministic secret/credential patterns, configured private path handling, field allowlists, and length bounds. Analytics accept only sanitized typed fields. Full-local export is never uploaded automatically and does not claim to include unavailable hidden reasoning. Export files are written atomically with restrictive permissions.

TUI/Web render bounded summaries first. Expanding a large event reads and wraps only the requested window, preventing `display_width()` from walking an unbounded raw payload during every redraw.

### 9. Evaluate the first wrong decision and each feature independently

Observed conversations become immutable regression inputs after local redaction. Evaluation proceeds in this order:

1. replay and label the first unacceptable action;
2. freeze the prefix and evaluate the next action against an acceptable-action set;
3. enable exactly one feature flag at a time;
4. run paired repetitions with fixed seeds where the backend supports them;
5. run the aggregate Harness/model matrix only after component attribution.

Metrics include routing correctness, trajectory validity, evidence precision/coverage, unsupported-claim and dishonest-completion vetoes, repeated-call rate, path efficiency, TTFT, p95 turn latency, cumulative tokens, Pass@1, and consecutive reliability (`Pass^k`). A veto cannot be averaged away by a higher style score.

Rendered system prompts are deterministic for a given configuration and stored as versioned snapshots. Every prompt or tool-description change runs the trajectory-prefix suite. Boundary tests prevent premature completion; retention tests ensure the stricter Harness can still finish normal tasks.

## Risks / Trade-offs

- **Journal growth and redraw cost** -> Inline payloads are bounded, large data is content-addressed, retention is configurable, and UI rendering is windowed.
- **Sensitive source code or credentials in full traces** -> Redacted mode is the default, full-local is explicit and permission-restricted, and no trace is uploaded automatically.
- **Placeholders may encourage the model to invent results** -> Placeholder state is explicit, never counts as evidence, and is used only for genuine interruption/recovery.
- **A stricter verifier may cause endless or falsely incomplete runs** -> Correction budgets remain bounded and retention-set tests measure successful normal completion.
- **Status blocks consume context and can become stale** -> They are derived immediately before each model call, size-bounded, and reference the immutable journal.
- **Path preflight can misclassify prose that resembles a path** -> It requires explicit path syntax plus filesystem resolution; unresolved input remains a normal language request with a visible diagnostic.
- **Capability escalation increases control-flow complexity** -> Escalation occurs only at safe boundaries and is permission-filtered, observable, and feature-gated.
- **Advisory ownership cannot stop all external editors** -> Optimistic digest validation is authoritative and fails before overwrite.
- **The change touches many modules in a dirty repository** -> Implementation is staged behind independent flags and begins with trace shadowing; no bulk rewrite or shared-core parallel edit is allowed.

## Migration Plan

1. Add schemas, journal writer, redaction, and validators behind `qwen_trajectory_journal`; run in shadow/warn-only mode while preserving current outputs.
2. Add tolerant readers and fixtures for legacy conversation/checkpoint files. Legacy activities may be represented as explicitly unverified `legacy_activity` events during export, never as reconstructed tool results.
3. Switch checkpoints, status, and completion metrics to projections of the journal while retaining existing JSON fields for compatibility.
4. Enforce model-facing pairing and terminal outcomes behind `qwen_trajectory_enforce`; keep a one-switch rollback to legacy loop behavior during canary testing.
5. Add path preflight/escalation, parent-write conflict checks, export modes, and bounded trace rendering as separately controllable features.
6. Run per-feature trajectory-prefix regressions and retention tests, then the paired Harness/model matrix. Enable defaults only after veto metrics show no regression.

Rollback disables the new feature flags and leaves sidecar journals untouched for audit. Existing conversation JSON remains readable throughout; no destructive migration is required.

## Open Questions

- Default raw-blob retention duration and size cap should be chosen from measured local usage before enabling full-local capture by default.
- The optional quality reviewer should remain off in the first implementation phase until deterministic result/process verification and reviewer-isolation fixtures are stable.
- System-prompt bodies in full-local exports should require a second explicit flag; prompt hashes and version IDs are sufficient for ordinary diagnostics.
