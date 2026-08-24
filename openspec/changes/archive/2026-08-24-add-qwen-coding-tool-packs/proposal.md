## Why

Qwen currently reaches for a generic shell command for patching, Git inspection, and tests, so the harness cannot reliably validate intent, results, or safety. It also receives nearly every enabled tool on every turn, which dilutes tool choice for a local 27B model and wastes prompt/KV-cache budget.

## What Changes

- Add first-class `apply_patch`, `git_status`, `git_diff`, and `run_tests` tools with structured evidence.
- Detect common project test runners when `run_tests` is invoked without an explicit command.
- Select a conservative task-specific tool pack for chat, read-only, coding, and image turns.
- Preserve explicit `qwen_tool_names` as a user override and fall back to the full permitted set when intent is ambiguous.
- Teach completion verification to trust native patch and test evidence.

## Capabilities

### New Capabilities
- `qwen-coding-tools`: Safe native patch, Git inspection, and structured test execution tools.
- `qwen-tool-selection`: Deterministic task-aware tool pack selection with conservative fallback and explicit override behavior.

### Modified Capabilities

None.

## Impact

This affects `ccb/agent/tools.py`, completion evidence, Qwen backend tool selection, configuration, TUI tool reporting, and agent/backend regression tests. It adds no third-party runtime dependency and does not broaden workspace or network permissions.
