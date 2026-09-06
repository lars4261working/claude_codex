# Job runtime

The J2 implementation connects turns, shell commands, test commands and the
existing image FIFO to a common resource completion contract. Qwen request,
writable worker and MCP session/call adapters remain the next implementation
stage; a turn record alone does not establish coverage of those resources.

## Start and inspect

```sh
python3 bin/ccb chat --job-runtime enforce
python3 bin/ccb tui --job-runtime enforce
```

The startup option does not edit project configuration. Without it,
`job_runtime_mode` defaults to `legacy`. `observe` uses the same producer
execution once and records its lifecycle; `enforce` additionally requires a
durable admission record before execution. The authority snapshot stays fixed
until this frontend exits. Shell/test/image process cleanup improvements also
apply in legacy mode, without adding Job sidecars or a second executor.

TUI commands are `/jobs`, `/job <id>`, `/cancel <id|latest>` and `/stop`.
`latest` means the newest cancellable job in the current conversation. `/stop`
targets the current turn and its descendants. A cleanup retry acts on existing
resource handles; it does not submit the command again.

Web exposes the following loopback routes under the existing Host/Origin checks:

| Route | Result |
|---|---|
| `GET /api/jobs` | Version 1 owner-scoped snapshot, cursor and historical diagnostics |
| `GET /api/jobs?cursor=<JSON>` | Bounded delta, or an explicit reset-required snapshot |
| `GET /api/jobs/<id>` | One current owner's immutable snapshot |
| `POST /api/jobs/<id>/cancel` | Immediate cancellation acknowledgement |
| `POST /api/jobs/<id>/retry-cleanup` | Retry release of still-owned handles |

The host derives ownership from workspace, runtime, conversation and turn.
Request bodies cannot choose an owner. Existing `/api/image/jobs` routes retain
their image IDs, preview revisions and delivery behavior, and route cancellation
to the same common job when enabled.

## Completion and shutdown

| Job state | Meaning |
|---|---|
| `queued` | Registered, producer has not started |
| `running` | Producer is executing |
| `stopping` | Cancellation accepted; resource release is pending |
| `cleanup_failed` | Release could not yet be confirmed; capacity remains held |
| `succeeded`, `failed`, `cancelled` | Acquired resources and children are confirmed released |
| `interrupted` | Previous runtime ended without confirmation; resource state is unknown |

Resource state is independent: `unacquired`, `held`, `releasing`, `released` or
`unknown`. Job settlement does not replace the existing completion verifier,
test exit code, image delivery check or worker publication checks.

The supervisor captures bounded head/tail bytes while draining both pipes. It
records the process group at acquisition, handles a root that exits before its
descendants, escalates TERM to KILL and checks root reap and pipe-reader exit.
POSIX process groups do **not** confine `setsid`/daemon escapes. Reports identify
that gap; a remaining inherited pipe keeps cleanup unconfirmed. The OS sandbox
change owns stronger platform-specific restrictions.

When a job remains unclean, inspect `/job` or the Web job card and retry cleanup
when appropriate. A non-cooperative Python thread cannot be forcibly killed by
the runtime. Image FIFO capacity stays occupied until its producer and children
release resources. No result is delivered merely because a join timed out.

Quitting closes admission and requests cancellation. TUI remains available to
inspect/retry cleanup; Web continues serving control routes during shutdown.
The coordinator stays alive until cleanup is confirmed. Only then restart with
`--job-runtime legacy` or return to the saved baseline version.

## Events and diagnostics

SSE uses versioned `job_event`, `job_snapshot` and `job_heartbeat` messages.
Cursors contain runtime, owner scope and sequence. Each delivered event gets its
own sequence in `Last-Event-ID`, so disconnecting partway through a batch cannot
skip later events. An expired/foreign cursor resets to the current owner's
snapshot. UI merges by job revision and never rolls a terminal state backwards.
Controller heartbeat and producer progress timestamps are separate; a missing
step remains unknown. Status updates preserve unsent input.

The runtime automatically maintains `.ai-shared/jobs-v1/<runtime>.json`.
Snapshots contain lifecycle facts and correlation IDs, not raw commands, prompts,
credentials or tool output. A single background writer commits bounded atomic
snapshots outside the state lock. Before-effect persistence failure rejects
enforced admission; after-effect failure still cleans resources and exposes a
diagnostics error. It never automatically retries the effect.

Recovery treats unfinished historical jobs as interrupted/unknown and ignores
unfinished temporary files. Corrupt or future-major snapshots are rejected.
It never kills a PID or removes a worktree based on old diagnostics. Production
conversations and trajectory formats remain unchanged; the baseline does not
load the new sidecar as conversation data.

## Verification

```sh
python3 -B -m unittest tests.test_job_processes tests.test_job_runtime tests.test_job_adapters
python3 -B scripts/evaluate_qwen_control_plane.py entrypoints --job-mode enforce --output /tmp/new-job-report.json
```

The report path must be new. Entrypoint corpus v2 verifies actual test execution
before and after repair, independent filesystem effects, final backend wire
parameters, owner-scoped Job receipts and HTTP/SSE behavior. Scripted endpoints
and a tiny image fixture replace expensive model boundaries; these are zero live
model trials. Source, fixture and oracle digests accompany each report.
