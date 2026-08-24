## Context

The current Qwen harness has one parent agent loop and one reusable `MlxClient`. Its only sub-agent path is `explore`, which deliberately receives a read-only workspace and cannot change files. A writable worker therefore cannot be implemented by merely widening `explore`: doing so would give a recursively callable child access to the user's checkout, share cancellation state incorrectly, and make concurrent writes race in one worktree.

This change introduces an ephemeral parent/worker protocol. The parent remains the sole authority over the main worktree. It delegates one or two explicitly independent assignments, each to a fresh client and a detached temporary Git worktree at the same recorded base. Workers produce patches; they never publish edits directly. The parent validates and merges a complete bundle only after every worker finishes.

The local MLX service is shared and expensive. Concurrent workers may improve latency through server batching, but they also compete for memory bandwidth. The safety property is therefore a hard maximum of two in-flight worker requests, not a promise of linear speedup.

## Goals / Non-Goals

**Goals:**

- Run at most two clearly independent writable assignments concurrently.
- Isolate every worker from the main worktree and from every other worker.
- Make worker authority smaller than parent authority through a hard-coded tool allowlist and workspace boundary.
- Return machine-readable worker outcomes and bounded textual patches.
- Reject stale, out-of-scope, destructive, renamed, or binary changes before the main worktree is touched.
- Apply an accepted multi-worker bundle to the main worktree as one parent-controlled operation, then require parent-side tests.
- Make `/stop` close every active model client and clean temporary worktrees.
- Cap both orchestration and MLX request concurrency at two.

**Non-Goals:**

- Supporting dirty worktrees, repositories without Git/HEAD, or untracked pre-existing inputs.
- Inferring that semantically cross-dependent assignments are independent.
- Allowing overlapping scopes, worker-to-worker communication, recursive delegation, or more than two workers.
- Giving workers generic shell, network, image, user-question, or external read scopes.
- Deletion, rename, copy, mode change, symlink, submodule, or binary patch support.
- Durable worker bundles or resuming workers after a process restart.
- Guaranteeing that two workers finish twice as fast as one.

## Decisions

### 1. Use an explicit two-step parent protocol

The parent receives two tools: one launches workers and records an ephemeral result bundle; the second accepts a bundle identifier and requests validation/merge. `run_writable_workers` uses string/boolean-only arguments such as `task_1`, `scope_1`, optional `task_2`, `scope_2`, and an explicit independence acknowledgement. Scopes are newline- or `|`-delimited normalized paths, not nested JSON, preserving compatibility with the Qwen tool parser.

`merge_worker_patches` is available only to the parent context. It never appears in a worker schema. Separating collection from merge lets the parent inspect worker summaries and patches, decline a questionable result, or fall back to serial work. Automatically merging as soon as workers return was rejected because it would turn delegation into an unreviewable side effect.

Bundles live only in the current parent `ToolContext`, have an unpredictable identifier, and are single-use. They are neither written into conversation checkpoints nor accepted in another turn. This deliberately keeps durable resume out of scope and prevents an old patch from being replayed against a different checkout.

### 2. Admit work only from a clean, stable Git base

Before creating workers, the parent verifies all of the following:

- the workspace is a Git worktree with a valid `HEAD` commit;
- `git status --porcelain=v1 --untracked-files=all` is empty;
- there are one or two non-empty assignments;
- every scope is a normalized repository-relative exact path or directory prefix with no glob, `..`, symlink escape, `.git`, `.gitattributes`, `.gitignore`, or `.ai-shared` component;
- scopes are pairwise disjoint by equality and path containment;
- the caller explicitly states that assignments are independent.

The bundle records `HEAD`, the base tree object, and a manifest of scoped path blob/object identities, using an explicit absent sentinel for allowed new paths. Dirty or non-Git projects are rejected rather than copied into an ambiguous base. Supporting dirty state through stash, temporary commits, or partial index snapshots was rejected because it risks moving or losing user changes.

The harness can prove path independence but not semantic independence. Tasks that share an interface decision, generated file, migration order, or test fixture must remain serial even when their file paths differ.

### 3. Isolate workers in detached temporary worktrees

For each accepted assignment, the parent creates a unique directory under a ccb-owned temporary root and runs `git worktree add --detach <path> <base-commit>`. A worker `Workspace` is rooted at that worktree, always uses `workspace-write`, has no extra roots, and has network disabled. Each worker receives a fresh `MlxClient`, fresh messages, fresh event journal, its assignment, exact scope, and base identity; it does not inherit the mutable parent message chain or client.

The worker tool allowlist is fixed in code. It may contain scoped file reads/search, `write_file`, `edit_file`, safe `apply_patch`, read-only Git inspection, `run_tests`, and `todo`. It excludes `run_bash`, web/network tools, image tools, `ask_user`, `explore`, `run_writable_workers`, and `merge_worker_patches`. Every file-writing handler additionally checks the worker scope, so a guessed tool call or path cannot bypass schema filtering. Worker `search_text` is literal-only so a model-controlled catastrophic regular expression cannot hold the parent process GIL past `/stop`. On macOS, `run_tests` accepts only Python unittest/pytest and runs the canonical interpreter under a Seatbelt profile that denies network, fork/exec, checkout writes, Git control-file reads, environment secrets, and reads outside the detached checkout plus the minimum interpreter/OS runtime roots. Other platforms or missing `sandbox-exec` fail closed. Test pipes are continuously drained into a bounded head/tail capture. Its evidence is advisory; only a parent test after merge satisfies final verification.

Any path component named `.gitattributes` or `.gitignore` is parent-serial-only. The scope parser, worker workspace, canonical patch parser, and pre-status Git harness all reject changes to those files. This is an authority boundary rather than a convenience rule: `git status`, checkout, or diff may execute a newly selected clean/smudge/process filter, while changed ignore rules can hide worker-created untracked files. Existing tracked control files may remain in the base, but admission checks every tracked path (including the control files themselves) for an active filter before creating a detached worktree.

Temporary worktrees are removed in `finally` on success, failure, and stop. Cleanup targets only the exact ccb-created path recorded by the bundle and is followed by safe worktree pruning; it never uses an unresolved broad path.

### 4. Require a structured worker result and canonical patch

Every worker returns a bounded record with:

- worker and assignment identifiers;
- status (`ready`, `failed`, or `stopped`) and error;
- base commit, base tree, and scoped manifest hash;
- declared and actually changed paths;
- ordered tool/test evidence and compact metrics;
- a canonical UTF-8 unified diff plus its SHA-256.

The patch is generated by the harness from Git, not trusted from the model's prose. Generation disables external diff drivers and rename detection and rejects binary/mode metadata. A worker reporting success with no changed text, unfinished todos, out-of-scope paths, or failed completion evidence is marked failed and cannot enter a mergeable bundle. Patch and structured output sizes are bounded independently from normal tool-output clipping; overflow fails the worker instead of silently delivering an incomplete patch.

### 5. Validate in a shadow integration worktree, then merge once

Merge has two stages.

**Stage A — trust-boundary validation:** the parent rechecks that the main worktree is still clean, `HEAD` and tree match the bundle base, every scoped object/hash is unchanged, all worker statuses are ready, scopes remain disjoint, and each patch SHA matches. It parses every patch and rejects delete, rename, copy, binary data, symlink/submodule/mode change, absolute/traversal path, undeclared path, or duplicate target. It then applies all patches in deterministic worker order to a new detached integration worktree at the recorded base and confirms the resulting changed-path set is exactly within the declared union.

**Stage B — parent publication:** the parent generates one canonical combined patch from the validated integration worktree, runs a final `git apply --check` against the still-clean main worktree, and applies that combined patch once. If any check or application fails, no worker change is published and the bundle is invalidated. Only this parent operation emits main-worktree mutation evidence. Worker edit events never satisfy the parent completion contract.

Directly applying worker patches one at a time was rejected because a later failure could leave a partial merge. Merging worker branches was rejected because it creates commits/refs and makes rollback and dirty-state behavior harder to reason about.

### 6. Parent verification remains authoritative

After a successful merge, the ordinary parent loop continues with the merged main worktree. Existing completion ordering applies: a successful parent `run_tests` event after the merge mutation is required before a code-change task can complete, unless the user explicitly opted out under the existing policy. Worker tests are shown as diagnostics but cannot satisfy this obligation.

### 7. Use an active-client registry and a two-request gate

The Qwen backend owns a thread-safe registry containing the parent client and all fresh worker clients. Registration happens before a client request can start; deregistration happens in `finally`. `stop()` snapshots and closes every registered client, sets the shared stop event, joins bounded worker threads, and triggers worktree cleanup. A client created after stop observes the stop event and closes without issuing a request. Parent merge polls the same stop signal throughout stage A and immediately before the single main-worktree publication linearization point; a stopped bundle is consumed. Once main apply has begun, validation or rollback finishes instead of abandoning a partial state.

A process-wide semaphore limits worker model requests to two. The server manager also configures the supported MLX flavor's batching/request-concurrency limit to two and reports the effective value in status/activity data. If a server flavor cannot enforce safe concurrent requests, writable delegation fails closed or runs with an effective cap of one; it must never exceed two. This double gate protects both ccb-created and externally running local servers.

## Risks / Trade-offs

- [Disjoint paths can still be semantically dependent] → Require an explicit independence acknowledgement, document examples, and fall back to serial parent work whenever the split shares an interface or ordering decision.
- [Another process changes the repository while workers run] → Recheck commit, tree, status, and scoped object manifests immediately before integration and immediately before publication.
- [A malformed patch attempts to escape scope] → Parse canonical Git diff headers independently, validate every old/new path, and reject destructive/binary/mode metadata before any main-worktree application.
- [One worker succeeds and another fails] → Keep the main worktree untouched; return both structured outcomes and let the parent retry serially or launch a new clean bundle.
- [Cancellation races with client creation or cleanup] → Use one stop event plus locked client/worktree registries and idempotent `finally` cleanup.
- [Concurrent MLX requests increase memory pressure or are slower] → Hard-cap at two, expose timings, and make no linear-speedup claim.
- [Patch output is too large for the tool channel] → Enforce a patch-size ceiling and fail the bundle rather than clipping merge material.
- [Git control files execute filters or hide changes] → Keep `.gitattributes` and `.gitignore` parent-serial-only, validate them before the first status/diff, scrub inherited `GIT_*`, and reject ignored worker-created files instead of force-adding them.
- [Worker test code escapes or floods output] → Use a macOS Seatbelt Python-only runner, sanitized environment, process-group cancellation, and bounded pipe capture; fail closed where this OS sandbox is unavailable.
- [Worker tests pass separately but merged behavior fails] → Treat worker tests as advisory and require parent-side post-merge verification.

## Migration Plan

1. Add the worker result/bundle types, scope parser, Git/worktree adapter, and validators behind a `qwen_writable_workers` feature setting.
2. Add worker-only tool filtering, fresh-client orchestration, registry cancellation, and the two-request gate.
3. Add the parent launch/merge tools and completion evidence without enabling automatic task selection.
4. Verify with isolated temporary repositories, scripted Qwen clients, stop races, malformed patches, and a live two-worker benchmark.
5. Enable the tools for eligible coding turns after the focused and full suites pass. Rollback disables the feature setting; ordinary parent coding tools and read-only `explore` remain unchanged.

## Open Questions

- The implementation must verify the exact concurrency/batching controls supported by the installed `mlx_lm` and `mlx_vlm` server versions. The externally observable invariant remains no more than two in-flight worker requests; unsupported native controls must reduce capability rather than silently exceed the cap.
