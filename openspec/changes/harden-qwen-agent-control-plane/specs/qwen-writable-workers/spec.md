## ADDED Requirements

### Requirement: Cross-turn task ownership
Before a parent or worker mutates a path, the control plane SHALL acquire an atomic task ownership claim for that exact path or return a visible conflict. A live conflicting owner MUST NOT be silently replaced.

#### Scenario: Two CCB turns target the same module
- **WHEN** one live task owns `ccb/agent/loop.py` and another task attempts to claim it
- **THEN** the second mutation is blocked with the owner/task identity and can continue only after coordination or isolation

#### Scenario: Independent paths are edited
- **WHEN** concurrent tasks claim non-overlapping paths with no semantic dependency declared
- **THEN** ownership permits both while preserving separate trace identities

### Requirement: Optimistic read-version validation
Successful file observation SHALL record existence, type, and digest in a per-task read-version ledger. Immediately before mutation or publication, the system MUST compare current state with the observed version and fail closed on mismatch.

#### Scenario: External editor changes a read file
- **WHEN** a task reads a file, another process modifies it, and the task later tries to write
- **THEN** the write is rejected as stale and the task must re-read before proposing a new mutation

#### Scenario: New file appears before creation
- **WHEN** a task observed a target as absent but another process creates it before `write_file`
- **THEN** creation is rejected instead of overwriting the new file

### Requirement: Isolated writable work and controlled publication
Writable worker edits SHALL continue in isolated worktrees with disjoint declared scopes. Publication MUST validate base identity, scoped object manifests, changed-path union, current parent read versions, and post-merge project checks before changing the parent-visible workspace.

#### Scenario: Parent worktree changed during worker execution
- **WHEN** the parent or another process changes a scoped target after workers start
- **THEN** bundle publication fails before applying the patch and retains the worker result for diagnosis

#### Scenario: Worker patches are disjoint but semantically coupled
- **WHEN** changed paths do not overlap but configured global validation detects a broken cross-file invariant
- **THEN** publication is rejected or rolled back and the semantic conflict is reported

### Requirement: Cascading cancellation and idempotent settlement
Stopping a parent turn SHALL cancel all registered worker clients and temporary worktrees within bounded time. Worker and bundle settlement MUST be safe to call repeatedly and MUST NOT publish a partially stopped bundle.

#### Scenario: Stop during two-worker execution
- **WHEN** one worker has finished and another is still running when the parent is stopped
- **THEN** the running worker is cancelled, the completed patch is not partially published, and both terminal states remain auditable

#### Scenario: Late worker callback
- **WHEN** a worker callback arrives after parent cancellation has settled
- **THEN** it is recorded as late and cannot revive or merge the cancelled bundle

### Requirement: Sequential ownership of shared control-plane modules
Implementation orchestration SHALL treat event-loop, trajectory, routing, completion, checkpoint, and conversation-persistence modules as one shared ownership domain unless a dependency analysis proves disjoint edits. Parallel agents MUST NOT concurrently modify that domain in the same worktree.

#### Scenario: Change implementation is delegated
- **WHEN** multiple coding workers are considered for this change
- **THEN** shared control-plane edits remain sequential, while isolated fixtures or renderer-only tests may run in parallel after interfaces are fixed

