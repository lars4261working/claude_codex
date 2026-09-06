# Sandbox foundation and open native gates

These receipts intentionally record a blocked native release. A passing
admission test means the unsafe command was refused; it does not mean the
candidate filesystem policy is complete.

- `native-spike.json`: a disposable adaptation of the worker profile permits
  writes through an existing hardlink, denies direct/symlink outside writes,
  denies the tested IPv4 TCP/UDP and Unix binds, and permits setsid. Its generic
  Python subprocess attempt still fails at an interpreter alias; it is not a
  runtime compatibility certification.
- `hardlink-race.json`: even after observing a single-link workspace file, an
  external same-UID process replaces it with a hardlink while the sandbox is
  active. The command changes the external inode. The policy denies its own
  `file-link`, which does not prevent this race.
- `admission-rollback.json`: actual `bin/ccb` startup flags, HTTP and SSE expose
  the refusal, five axes and Job correlation. No command marker is written.
  After clean shutdown, restored T commit `67c0539` reads the same conversation;
  an explicit legacy turn then writes exactly one marker.

The product policy itself is covered by native regression tests for hardlink
replacement and a protected `.git` symlink; protected content stays unchanged
in the latter case. The incomplete policy is never admitted for required
workspace execution. Generic npm, full network/process isolation and Linux
native tests remain unexecuted release gates.

Validation: the full suite ran 1262 tests in 181.180 seconds (1258 passed,
4 skips). After the canonical protected-alias guard, 22 focused sandbox/worker
tests passed in 4.538 seconds. The immutable logs and original probe outputs
are retained in the sibling `claude_codex-backups` directory.

See [process sandbox operation](../../PROCESS_SANDBOX.md) for the actual scope,
mode dependencies, limitations and rollback behavior. All model peers were
scripted; no live model inference or model-quality trial was performed.
