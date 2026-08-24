## Context

Qwen uses a stateless local HTTP backend. Conversation messages persist, but in-turn tool messages, completion evidence, and todos exist only in memory. A stop, timeout, server restart, or process crash therefore loses the state needed to continue safely. The recently added completion contract and ordered `ToolEvent` journal provide a compact foundation for recovery.

## Goals / Non-Goals

**Goals:**

- Atomically persist enough trusted state to continue an unfinished action task.
- Restore the original completion obligation and ordered effects rather than inferring a new contract from the word “continue.”
- Keep failed test state visible and provide bounded automatic correction before claiming completion.
- Offer an unambiguous `/continue` control while also accepting narrow natural-language continuation phrases.

**Non-Goals:**

- Serializing raw model KV cache, reasoning, full tool output, or live subprocesses.
- Resuming a half-written file operation or a running image subprocess after process death.
- Implementing parallel writable subagents in this change; the single local MLX generation service serializes model work and needs a separate scheduler design.
- Replaying arbitrary shell commands from a checkpoint.

## Decisions

1. **Store one versioned checkpoint per conversation.** `Conversation` gains an optional `qwen_checkpoint` top-level field. Atomic conversation save already supplies crash-safe persistence. The checkpoint contains the original question, completion contract, sanitized ordered events, todos, phase/missing effects, timestamps, and repair count.

2. **Persist summaries, not raw outputs.** Paths, success flags, changed flags, return codes, timeouts, image artifacts, and recognized test commands are retained. Generic shell command text and stdout/stderr are excluded, reducing secret exposure and payload size.

3. **Checkpoint at task start and after every tool result.** The chat engine provides an in-process callback to the Qwen backend/loop. Callback failure is reported as activity but does not corrupt the active model turn. Verified completion clears the checkpoint; incomplete action outcomes preserve the latest state.

4. **Resume only on explicit intent.** `/continue` switches to Qwen and submits an explicit resume option. Narrow phrases such as “繼續上次未完成的任務” also resume. Other chat leaves the checkpoint intact; a new action task replaces it when its own initial checkpoint is written.

5. **Restore evidence and contract, then inform the model.** The loop validates checkpoint version/data, restores sanitized events/todos and the original contract, and appends a trusted checkpoint summary to the system prompt. It does not blindly replay tool calls.

6. **Require verification for code mutations when native tests exist.** Mutation intent implies a test effect unless the user explicitly says not to run tests. If a post-mutation test fails and the model tries to finish, the harness grants at most two corrective tool turns, persists the repair count, and still returns an honest incomplete result if verification never passes.

## Risks / Trade-offs

- [Checkpoint writes increase disk activity] → Write only at task start and tool boundaries using the existing atomic JSON replacement.
- [Stale evidence could satisfy a changed task] → Restore only for explicit continuation and replace the checkpoint when a distinct action task starts.
- [A file changed outside ccb after checkpoint] → Prior mutation evidence is historical, but tests must still occur after the latest restored mutation; resume guidance tells the model to inspect relevant files before further edits.
- [Natural-language resume false positive] → Match only a small anchored phrase set; `/continue` is the canonical control.
- [Automatic repair loops] → Count and cap correction turns across checkpoint restore.

## Migration Plan

Old conversation JSON files load with `qwen_checkpoint=None`. The field is optional and ignored by handoff/prompt formatting. Rollback leaves an unknown top-level key that older versions safely ignore.

## Open Questions

Parallel worker scheduling, per-worker writable worktrees, and merge validation remain a separate P2 change after resumable single-agent execution is stable.
