## 1. Worker Contracts and Admission

- [ ] 1.1 Add bounded worker assignment, result, bundle, scope-manifest, and metrics data types with string/boolean-only parent tool schemas.
- [ ] 1.2 Add configuration and hard limits for feature enablement, maximum two workers, patch/result size, worker timeout, and effective request concurrency.
- [ ] 1.3 Implement normalized exact-path/directory-prefix scope parsing and reject globs, traversal, protected paths, empty scopes, overlap, containment, and missing independence acknowledgement.
- [ ] 1.4 Implement clean-Git admission checks and capture `HEAD`, base tree, scoped object identities, and absent-path sentinels without modifying the index or worktree.

## 2. Detached Worktree Isolation

- [ ] 2.1 Add a fixed-argv Git adapter that creates one ccb-owned detached temporary worktree per assignment at the captured base.
- [ ] 2.2 Add worker workspace scope enforcement to every file-writing path so guessed calls cannot escape the assigned scope.
- [ ] 2.3 Implement idempotent success/failure/stop cleanup for only the recorded temporary worktrees and safe Git worktree pruning.
- [ ] 2.4 Add regression coverage proving worker edits never appear in the main worktree before parent merge.

## 3. Writable Worker Execution

- [ ] 3.1 Add the parent-only `run_writable_workers` entry point with one or two explicit assignments and an ephemeral single-turn bundle registry.
- [ ] 3.2 Start each worker with a fresh `MlxClient`, fresh messages/events, its detached workspace, and a hard-coded reduced tool allowlist.
- [ ] 3.3 Exclude and defensively reject `run_bash`, network/web, image, `ask_user`, `explore`, launch, merge, and all recursive worker capabilities.
- [ ] 3.4 Permit only recognized isolated `run_tests` evidence and mark it advisory so it cannot satisfy parent verification.
- [ ] 3.5 Generate canonical Git patches and structured worker results in the harness, verify changed paths and completion state, hash the patch, and fail rather than clip oversized results.

## 4. Parent Validation and Atomic Merge

- [ ] 4.1 Add independent patch parsing that rejects deletion, rename, copy, binary data, symlink/submodule/mode changes, unsafe paths, undeclared paths, and duplicate targets.
- [ ] 4.2 Implement stage-A revalidation of main-worktree cleanliness/base, scoped manifests, worker status, patch hashes, and disjoint changed paths.
- [ ] 4.3 Apply accepted patches in deterministic order to a detached integration worktree and verify the integrated changed-path union.
- [ ] 4.4 Add the parent-only `merge_worker_patches` operation that builds one combined patch, performs final main-worktree preflight, applies once, and invalidates the bundle on every outcome.
- [ ] 4.5 Extend structured completion evidence so only the parent merge event counts as mutation and only a later parent `run_tests` event counts as verification.

## 5. Cancellation and MLX Concurrency

- [ ] 5.1 Replace the single active Qwen client slot with a thread-safe parent/worker client registry and shared stop signal.
- [ ] 5.2 Make `/stop` close all registered clients, handle client-creation races, join workers within a bound, and trigger worktree cleanup.
- [ ] 5.3 Add a global worker request semaphore capped at two and clamp all configuration paths to the same maximum.
- [ ] 5.4 Verify and configure flavor-specific `mlx_lm`/`mlx_vlm` batching or request-concurrency controls, reporting the effective cap and failing closed or reducing to one when unsupported.

## 6. Verification and Documentation

- [ ] 6.1 Add temporary-repository unit tests for non-Git/dirty admission, scope normalization, overlap, base/hash drift, and protected paths.
- [ ] 6.2 Add worker-tool and scripted-client tests for fresh clients, forbidden tools, advisory tests, structured results, patch bounds, one-worker success, two-worker success, and partial worker failure.
- [ ] 6.3 Add adversarial merge tests for stale bundles, replay, malformed/unsafe patches, integration conflicts, and byte-for-byte atomic failure behavior.
- [ ] 6.4 Add stop-race and concurrency instrumentation tests proving all clients close and no more than two worker requests are in flight.
- [ ] 6.5 Run the focused worker suites, full offline suite, strict OpenSpec validation, and an isolated live two-worker MLX benchmark that reports observed timing without asserting linear speedup.
- [ ] 6.6 Document eligibility, serial fallback cases, worker restrictions, ephemeral bundles, parent-only merge/tests, cancellation, and the no-speedup-guarantee limitation.
