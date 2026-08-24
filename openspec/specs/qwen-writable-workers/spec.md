# qwen-writable-workers Specification

## Purpose
Define how ccb safely delegates at most two independent write tasks to isolated Qwen workers, validates their patches, publishes accepted changes atomically, coordinates cancellation and MLX concurrency, and reports observed performance without promising linear speedup.

## Requirements
### Requirement: Qualified writable delegation
The system SHALL launch writable workers only for one or two explicit assignments in a clean Git worktree with a valid base commit. Each assignment MUST declare a non-empty repository-relative scope, scopes MUST be mutually exclusive by path equality and containment, and the parent MUST receive an explicit assertion that the assignments are independent.

#### Scenario: Two independent scopes are accepted
- **WHEN** the repository is clean and the parent submits two independent assignments with disjoint normalized scopes
- **THEN** the system records one common base commit, base tree, and scoped manifest before launching either worker

#### Scenario: Dirty or non-Git workspace is rejected
- **WHEN** the workspace is not a Git worktree with a valid `HEAD` or Git status contains tracked, staged, or untracked changes
- **THEN** the system rejects writable delegation without creating a worker or changing the workspace

#### Scenario: Overlapping or dependent scopes are rejected
- **WHEN** two scopes are equal, one contains the other, a scope is ambiguous or unsafe, or the assignments are declared cross-dependent
- **THEN** the system rejects parallel delegation and instructs the parent to perform the work serially

#### Scenario: More than two workers are requested
- **WHEN** a delegation request describes more than two assignments
- **THEN** the system rejects the request rather than truncating or queueing hidden workers

#### Scenario: Scope contains a Git control file
- **WHEN** any explicit or nested target component is `.gitattributes` or `.gitignore`
- **THEN** the system rejects writable delegation or patch publication and instructs the parent to perform that work serially

### Requirement: Detached isolated worker execution
The system SHALL create a separate ccb-owned detached temporary Git worktree at the recorded base for each worker. Every worker MUST use a fresh model client, a workspace rooted at only its temporary worktree, no extra roots, and no direct reference that can mutate the main worktree.

#### Scenario: Worker edits a scoped file
- **WHEN** a worker successfully edits a file inside its assigned scope
- **THEN** the change exists only in that worker's temporary worktree until the parent explicitly accepts the bundle

#### Scenario: Worker attempts an out-of-scope write
- **WHEN** a worker requests a write, edit, or patch whose target is outside its normalized scope
- **THEN** the worker tool layer rejects the operation and records a failed structured event

#### Scenario: Worker lifecycle ends
- **WHEN** a worker succeeds, fails, times out, or is stopped
- **THEN** the system removes only that recorded temporary worktree and releases its registered client in an idempotent cleanup path

### Requirement: Reduced worker authority
The system MUST use a hard-coded worker tool allowlist. Workers MUST NOT receive `run_bash`, network/web tools, image tools, `ask_user`, `explore`, worker-launch, worker-merge, or any other recursive delegation capability. A worker MAY use recognized `run_tests` inside its isolated worktree, but that result MUST be advisory only.

#### Scenario: Worker schema is constructed
- **WHEN** the harness starts a writable worker
- **THEN** its advertised tools contain only scoped file read/search/write/patch, read-only Git inspection, recognized tests, and bounded planning tools

#### Scenario: Worker guesses a forbidden tool
- **WHEN** a worker emits a call for a forbidden or recursive tool even though it was not advertised
- **THEN** execution rejects the call and does not broaden the worker's authority

#### Scenario: Worker test passes
- **WHEN** a worker runs a recognized test successfully in its temporary worktree
- **THEN** the result is included in worker evidence but does not satisfy the parent task's post-merge test requirement

#### Scenario: Isolated process sandbox is unavailable
- **WHEN** a worker asks to run a non-Python runner, the platform is not macOS, or the Seatbelt runner is unavailable
- **THEN** advisory `run_tests` fails closed without executing repository code

#### Scenario: Worker emits an expensive regex or unbounded test output
- **WHEN** a worker searches with regex metacharacters or its Python test writes excessive stdout/stderr
- **THEN** search treats the pattern literally and test capture remains bounded while fully draining the child pipes

### Requirement: Structured worker result and canonical patch
Each worker SHALL return a bounded structured result containing its identity, assignment, status, base commit and tree, scoped manifest hash, declared and changed paths, ordered evidence, error state, metrics, canonical UTF-8 unified patch, and patch SHA-256. The harness MUST generate the patch from Git state rather than trusting model prose.

#### Scenario: Worker produces a valid change
- **WHEN** a worker completes with changed text files entirely inside scope
- **THEN** its status is ready and its result contains an independently hashable patch whose changed paths match the structured path list

#### Scenario: Worker claims success without a change
- **WHEN** a worker claims completion but produces no changed text or leaves required worker effects incomplete
- **THEN** its status is failed and its result is not mergeable

#### Scenario: Patch exceeds its bound
- **WHEN** the canonical worker patch exceeds the configured hard size limit
- **THEN** the system fails the worker result rather than clipping merge material

### Requirement: Two-stage parent validation
Only the parent SHALL validate and publish worker changes. Before publication it MUST revalidate the main repository base and cleanliness, scoped manifest hashes, worker status, patch hashes, disjoint changed paths, scope containment, and patch structure. Delete, rename, copy, binary, symlink, submodule, mode-change, absolute-path, traversal, and undeclared-path changes MUST be rejected.

#### Scenario: Base changes while workers run
- **WHEN** the main `HEAD`, tree, status, or any scoped object identity differs from the bundle's recorded base
- **THEN** validation rejects the entire bundle and leaves the main worktree unchanged

#### Scenario: Worker patch contains a forbidden change
- **WHEN** any patch contains a deletion, rename, binary payload, mode change, unsafe path, or target outside its assignment
- **THEN** validation rejects the entire bundle before applying any worker change to the main worktree

#### Scenario: All worker patches pass stage A
- **WHEN** every result and patch passes trust-boundary checks
- **THEN** the parent applies the patches in deterministic order to a detached integration worktree and verifies the integrated changed-path set remains inside the declared scope union

### Requirement: Atomic parent merge
After successful integration validation, the parent SHALL generate one combined patch, recheck it against the still-clean main worktree, and apply it as one atomic parent operation. Failure at any point MUST publish none of the worker changes, and a worker bundle MUST be single-use.

#### Scenario: Combined patch is accepted
- **WHEN** the integration result and final main-worktree preflight both succeed
- **THEN** one parent merge event changes the main worktree and invalidates the bundle identifier

#### Scenario: One patch cannot integrate
- **WHEN** either worker patch fails integration or the combined patch fails final preflight
- **THEN** the main worktree remains byte-for-byte unchanged and no parent mutation evidence is recorded

#### Scenario: Bundle is replayed
- **WHEN** the parent attempts to merge a consumed, failed, foreign-turn, or unknown bundle identifier
- **THEN** the system rejects it without reading or applying stale patch data

#### Scenario: Stop arrives during shadow integration
- **WHEN** the shared stop signal is set after bundle consumption but before the main publication linearization point
- **THEN** integration stops, the bundle remains consumed, and the main worktree remains byte-for-byte unchanged

### Requirement: Parent-only post-merge verification
Worker mutations MUST NOT satisfy the parent completion contract. After a successful merge, only a parent `run_tests` result produced against the merged main worktree MAY satisfy required code verification, subject to the existing explicit test opt-out policy.

#### Scenario: Workers report passing tests
- **WHEN** all workers report passing isolated tests but the parent has not tested after merge
- **THEN** the parent task remains in the verification phase

#### Scenario: Parent tests merged result
- **WHEN** the parent merge event is followed by a successful recognized parent test result
- **THEN** the merged mutation and test effects may satisfy the parent completion contract

### Requirement: Coordinated stop and concurrency bound
The backend SHALL maintain a thread-safe registry of the parent and active worker clients plus a shared stop signal. `/stop` MUST close every registered client and stop all workers. The worker scheduler and MLX server configuration MUST enforce an effective maximum of two simultaneous worker requests.

#### Scenario: User stops two active workers
- **WHEN** `/stop` is issued while two workers have active model streams
- **THEN** both fresh clients and the parent client are closed, worker execution terminates within bounded time, and temporary worktrees are cleaned

#### Scenario: Client creation races with stop
- **WHEN** a worker client is created after the shared stop signal is set
- **THEN** it is closed before issuing a model request and is removed from the registry

#### Scenario: Concurrency exceeds supported capacity
- **WHEN** more than two worker requests could become runnable or the installed MLX server cannot safely honor a cap of two
- **THEN** the scheduler never permits more than two in-flight requests and reduces the effective capability to one or fails closed when required

### Requirement: Ephemeral and performance-honest operation
Writable worker bundles SHALL exist only for the active parent turn and SHALL NOT be serialized into durable task checkpoints. User-visible metrics MUST report worker count and timing without claiming linear speedup.

#### Scenario: Process restarts before merge
- **WHEN** ccb exits or restarts after workers finish but before the parent merges their bundle
- **THEN** the old bundle cannot be resumed or merged and the work must be delegated again from a fresh clean base

#### Scenario: Two workers are slower than expected
- **WHEN** batching or memory-bandwidth contention prevents parallel workers from scaling linearly
- **THEN** the system reports observed timing and completion status without presenting a guaranteed speedup
