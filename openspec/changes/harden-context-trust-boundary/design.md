## Context

ccb builds Qwen requests itself, so every byte the model sees is placed there by the Harness. Two of those placements are privileged. The `<agent_status>` block is a code-maintained projection the model is told to trust instead of recounting, and tool results are the model's only view of the world. Everything else in the request is explicitly labelled: other AIs' replies carry `【Claude·opus】`, web content is wrapped by `delimit_untrusted_content()`, and compaction notes are announced.

The privileged placements were designed assuming their inputs are Harness-controlled. `status.py` states this in its module docstring. In practice `loop.py:507` fills `current_subgoal` from `result.activities[-1]`, which is model prose, and `loop.py:518` fills `unresolved_questions` from model-surfaced blockers. Neither is escaped, and the container is delimited by literal tags in a JSON payload that does not escape `<` or `/`.

The provenance gap has the same shape. `download_file` is careful at write time (it never opens, extracts, or executes what it fetched), but the file then sits in the workspace like any other file, and `read_file` has no way to know where it came from. An Explore subagent has the same problem one level up: it may read hostile pages, and its note returns to the parent as an ordinary tool result.

## Goals / Non-Goals

**Goals:**

- A Harness-owned tagged container cannot be closed, reopened, or forged by any string that flows into it, regardless of where that string came from.
- Status injection is idempotent: one message holds at most one status block, at any point in a turn, after any number of injections.
- Untrusted provenance is a property of data, so it survives a write/read round trip and a subagent boundary.
- The `full-access` permission stops being a single irreversible toggle for a whole conversation.
- Every new boundary has a test that actually traverses the hostile branch.

**Non-Goals:**

- Sanitising or rewriting untrusted content. The boundary marks provenance; it does not filter text.
- A real OS sandbox. R-T6 already states honestly that command interception is a soft boundary, and that stays true.
- Signing or authenticating status blocks cryptographically. The container only needs to be unambiguous, not unforgeable by a party that already controls the process.
- Provenance for files the user created or that were already in the repository. Only content that entered from the network is tracked.

## Decisions

### Escape the delimiter at render time, not at every call site

`AgentStatus.render()` will escape `<` to its `\u003c` JSON escape across the whole serialized JSON body. The structural JSON produced by `json.dumps()` never contains `<`, so a global replacement touches only string values, stays valid JSON, and remains readable to the model (`\u003c/agent_status>` is unambiguous to a reader and inert as a delimiter).

The alternative — sanitising each field in `__post_init__` — was rejected because it needs a new rule for every field added later, and `AgentStatus` already grew from 8 to 20 fields in one change. Escaping at the single serialization boundary cannot be forgotten by a future field.

`render()` then asserts the rendered text contains exactly one `STATUS_START` and one `STATUS_END`, and raises `TrajectoryError` otherwise. That assertion is the actual invariant; the escaping is just how it is met.

### Make injection idempotent by construction

`_replace_status()` currently deletes the old block with a non-greedy match, which is what lets a forged close strand a tail. With the delimiter escaped, that specific attack disappears, but the removal is still fragile against any historical message written before this change. The removal will therefore strip every `STATUS_START`-to-end-of-text region rather than a matched pair, and `inject_status()` will verify after writing that the target message contains exactly one block. This makes existing poisoned transcripts self-healing on the next round instead of requiring a migration.

### Provenance travels in a sidecar, not in the file

A downloaded file records its origin in a per-workspace `.ccb/provenance.json` mapping relative path to `{url, fetched_at, tool}`. `read_file` consults it and, on a hit, wraps the returned content with `delimit_untrusted_content()` and prefixes the source URL.

Storing provenance inside the file was rejected: the file is often binary, the model may be asked to use it verbatim, and mutating fetched bytes would break checksums. An extended attribute was rejected for portability. A sidecar is inspectable by the user, survives restarts, and can be deleted to clear a false positive.

Scope is deliberately narrow. Only files written by network tools are recorded. A missing entry means "not known to be from the network", not "trusted", and no other tool changes behaviour because of it.

### Explore notes inherit the subagent's worst source

The Explore subloop already tracks its own tool calls. If any of them was a network read, the note returned to the parent is wrapped as untrusted and names the sources. If the subagent only read local files, the note is returned as today. This keeps the common case (code exploration) unchanged and only pays the boundary where a hostile source could have reached the note.

### `full-access` gets a per-turn confirmation, reusing the capability broker

`sandbox.py` keeps the same three permission levels. What changes is that under `full-access`, the first `run_bash` of each turn requests approval through the existing capability broker, showing the exact command. Approval lasts for that turn only. Under `workspace-write` nothing changes, since the path boundary is already hard there.

This reuses the MCP first-use approval pattern (`mcp.py:982`) rather than introducing a second confirmation mechanism, and it does not require the hook system from TODO M5.

## Risks / Trade-offs

- **Escaping changes the rendered prompt bytes.** Prompt snapshots in `qwen-agent-evaluation` will diff on the first run. That is the intended signal, and the snapshots are regenerated as part of the change.
- **A per-turn confirmation adds friction to `full-access`.** Mitigated by scoping it to the first shell call per turn and by leaving `workspace-write` — the default — untouched.
- **Provenance can be stale** if the user moves or renames a downloaded file. A miss degrades to today's behaviour, which is why the sidecar is an addition rather than a gate.
- **Wrapping Explore notes costs a few tokens** on network-backed explorations, and slightly weakens the note's authority for the parent. That is the correct trade: the parent currently treats a possibly-hostile note as Harness-level fact.

## Migration Plan

No data migration. Poisoned transcripts heal on the next status injection because the removal no longer depends on a matched pair. The provenance sidecar is created on first download; its absence is a normal state. The confirmation key defaults to on, and users already running `full-access` will see one extra prompt per turn.

## Open Questions

- Should a `read_file` on a network-provenance file also require confirmation under `full-access`, or is delimiting enough? Current answer: delimiting only, to avoid confirmation fatigue.
- Should provenance propagate transitively when the model copies a downloaded file with `run_bash`? Not in this change; the shell is already a soft boundary and tracking copies there would be theatre.
