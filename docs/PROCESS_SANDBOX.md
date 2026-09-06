# Parent shell and test isolation

The common sandbox interface is implemented; **native `required` execution is
not released**. On the tested macOS 26.4.1 host, a concurrent hardlink replacement
can expose an external inode through a writable workspace path. The OS policy
does not close this race even with the sandbox's own `file-link` operation
denied. Read/write axes remain partial and required admission rejects the
command before spawn. A preflight scan is explicitly not considered a fix.

The default `qwen_process_sandbox=legacy` preserves the existing command/path
rules. This is a soft boundary. J process supervision and T tool permissions
remain useful independently of native file isolation.

## Modes and scope

```sh
bin/ccb chat --job-runtime enforce --tool-registry enforce --process-sandbox required
bin/ccb tui --job-runtime enforce --tool-registry enforce --process-sandbox required
```

These startup overrides do not rewrite project settings. `required` needs both
J and T enforcement. Missing dependencies fail before backend startup; missing
or incomplete native requirements fail before the user command. The current
Mac candidate and experimental Linux adapter cannot admit workspace commands.
Use `legacy` only as an explicit choice when the existing soft boundary is
appropriate. A wrapper error never triggers an unwrapped retry.

Only parent `run_bash` and `run_tests` use this interface. Workers retain their
original strict Python-only Seatbelt policy. MCP, image generation, MLX services
and native Claude/Codex CLIs keep their own existing authorities. A read-only
workspace still cannot execute commands. Explicit full-access uses the existing
confirmation flow and reports `bypassed`, with no claim of OS confinement.
Controlled Web permission does not grant shell network access.

## Plans and visible evidence

Host code creates immutable `SandboxRequest`, `SandboxPlan` and
`EnforcementReport` values. The model can supply its command, but cannot supply
profile text, mounts, environment policy, wrapper argv or a different owner.
Reports expose five independent axes:

| Axis | Initial required policy | Current Mac candidate |
|---|---|---|
| `fs_read` | Complete declared read boundary | partial: workspace alias race |
| `fs_write` | Complete workspace/scratch write boundary | partial: external hardlink injection |
| `network` | Required when shell networking is disabled | unavailable: complete socket gate pending |
| `process_visibility` | Reported, not required by default | partial: no PID namespace |
| `descendant_cleanup` | Reported, not required by default | partial: PGID cannot prove closed-pipe session escape cleanup |

`full` is reserved for the stated, natively verified scope; it would not mean a
general security audit. Each report includes provider/version, requirements,
policy digest, status and gaps. Enforced sandbox Jobs correlate the digest and
provider; the complete bounded reports travel in `assistant_done` SSE, and
failure reasons appear in tool results and persisted activities.

Known multi-link files, ambiguous roots, overlapping writable/runtime trees and
unparseable external Git metadata are refused. Existing protected aliases and
external git/common directories are resolved, not only matched by their spelling.
The bounded scan rejects unknown large workspaces rather than certifying them.
Execution rechecks root/executable identities. None of these checks upgrades the
known concurrent alias gap to full.

The proposed child environment allows locale values and fixed tool/cache
settings, excludes unrelated host variables, and uses a Job-owned temporary
home/cache/scratch. Non-stdio inherited descriptors are closed by the J
supervisor. Scratch is registered before allocation and kept until the process
scope confirms cleanup. It is never a change to the host's environment.
An owned startup marker distinguishes wrapper startup failure from a real
command's nonzero exit. Cleanup uncertainty stays owned; no result is delivered
as completed while descendants or cleanup callbacks remain.

## Native release gates

The Seatbelt executable is fixed to `/usr/bin/sandbox-exec`; the host builds the
policy. Its native executable smoke probe is cached by OS, policy and executable
identity. That probe establishes availability only. Generic npm runtime roots,
the full TCP/UDP/Unix socket scope, alias containment and complete process
escape cases remain release gates. The provider currently declares those gaps
and rejects required admission instead of overstating support.

The Linux adapter constructs a separate root using declared binds, PID/network
namespaces and a new session, with fixed `/usr/bin/bwrap` and an actual namespace
probe. It remains experimental/unavailable until the native Linux suite passes;
this Mac does not provide that host. The official
[bubblewrap documentation](https://github.com/containers/bubblewrap/blob/main/README.md)
also makes policy construction the caller's responsibility. No binary is
installed automatically, and neither Windows nor Landlock is a fallback.

An isolated execution copy with validated publication is a possible future
design for the alias problem. It has not been substituted into this change:
that changes command paths, Git behavior and publication semantics and needs its
own reviewed specification and gates.

## Validation and rollback

The [native/admission receipts](benchmarks/process-sandbox-v1/README.md) include
the reproduced hardlink race and a real CLI/HTTP/SSE test. Required refusal
leaves the command marker absent; after drain, the independently restored T
checkpoint reads the conversation and executes it once in explicit legacy mode.
This verifies safe refusal and compatibility, not successful native confinement.

The full suite ran 1262 tests: 1258 passed, 4 environment skips. A subsequent
canonical protected-alias guard and its native regression passed the 22 focused
sandbox/worker tests. OS-positive release tasks remain unchecked in OpenSpec.
Keep the previous checkpoint/bundle; drain all owned Jobs before changing code.
The initial default remains legacy, and no production conversation, model,
credential or native CLI session is migrated.
