## Why

Long Qwen tasks lose their tool evidence and plan when the process is stopped or restarted, forcing the model to rediscover work and making partial completion hard to distinguish from success. Failed tests are returned as plain shell output without a durable repair state.

## What Changes

- Persist a compact, versioned checkpoint after each meaningful tool result.
- Restore the original completion contract, ordered evidence, and todos when the user explicitly continues an unfinished Qwen task.
- Add a `/continue` command and natural-language continuation detection without overloading conversation `/resume`.
- Keep an incomplete checkpoint on stop, timeout, or failed verification; clear it only after verified completion or explicit abandonment by a new action task.
- Treat code mutation as requiring a post-mutation native test when `run_tests` is available, and provide a bounded automatic repair opportunity after test failure.

## Capabilities

### New Capabilities
- `qwen-task-checkpoints`: Durable, safe checkpoint creation, restoration, lifecycle, and user-visible continuation controls.
- `qwen-test-repair`: Ordered test evidence and bounded repair behavior for failed post-mutation verification.

### Modified Capabilities

None.

## Impact

This affects the agent loop/configuration, completion contracts, Qwen backend adapter, conversation persistence, shared chat engine, slash commands, and tests. Checkpoints live inside the existing per-conversation JSON and do not persist raw tool output or secrets.
