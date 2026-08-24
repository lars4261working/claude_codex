## Why

Qwen can currently delegate only read-only exploration, so independent code changes still have to be performed serially in the parent agent's main worktree. A bounded writable-worker capability can let two genuinely independent changes proceed concurrently without allowing a worker to mutate the user's checkout directly or acquire broader tools than its assigned scope.

## What Changes

- Add a parent-only orchestration tool that may launch at most two writable workers for explicit, mutually exclusive file scopes in a clean Git repository.
- Run every worker with a fresh model client in a detached temporary Git worktree created from a recorded base commit and tree state.
- Restrict workers to scoped read/edit/patch/test-planning tools; exclude generic shell execution, network, image generation/editing, user questions, and recursive worker delegation.
- Require each worker to return a structured result containing its base identity, assigned scope, outcome, evidence, and a bounded textual patch.
- Add a parent-side two-stage acceptance path: validate base/hash, scope, patch form, and forbidden operations first, then atomically apply all accepted worker patches to the main worktree.
- Keep all main-worktree mutation and all post-merge testing in the parent agent.
- Track active worker clients so `/stop` cancels the parent and every worker, and cap MLX request concurrency/batching at two workers.

## Capabilities

### New Capabilities

- `qwen-writable-workers`: Bounded concurrent writable delegation through isolated Git worktrees, scoped structured patches, parent validation, atomic merge, cancellation, and concurrency limits.

### Modified Capabilities

None.

## Impact

This planning change will affect the Qwen agent loop, tool registry, completion evidence, MLX client/server coordination, backend stop handling, temporary Git worktree lifecycle, and worker-focused regression tests. It introduces no new runtime dependency and does not authorize network access, direct worker writes to the main worktree, or more than two concurrent writable workers.
