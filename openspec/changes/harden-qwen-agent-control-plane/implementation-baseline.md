# Implementation baseline

Captured before product-code changes for this OpenSpec apply run.

## Repository state

- Captured: 2026-08-27 (Asia/Taipei)
- Branch: `main`
- Upstream display: `main...origin/main`
- Active OpenSpec changes reported by `openspec list --json`: `harden-qwen-agent-control-plane` only
- Baseline test command: `python3 -m unittest discover -s tests -p 'test_*.py'`
- Baseline result: **930 passed, 4 skipped**, 138.209 seconds
- Test output included one expected server-side connection-reset traceback from a robustness case; the suite exit status was zero.

## Pre-existing dirty paths

These paths were already modified, deleted, or untracked before this change began. They belong to the user/other completed work and MUST NOT be reverted or wholesale-replaced.

Modified product and documentation paths:

```text
README.md
ccb/agent/client.py
ccb/agent/completion.py
ccb/agent/limits.py
ccb/agent/loop.py
ccb/agent/prompt.py
ccb/agent/tools.py
ccb/chat/backends.py
ccb/chat/commands.py
ccb/chat/compact.py
ccb/chat/controller.py
ccb/chat/conversation.py
ccb/chat/engine.py
ccb/chat/server.py
ccb/chat/static/index.html
ccb/chat/tokens.py
ccb/chat/tui.py
ccb/chat/tuiview.py
ccb/config.py
docs/ARCHITECTURE.md
docs/QWEN38_CCB_FEATURES.md
docs/USAGE.md
docs/測試清單.md
tests/test_agent_loop.py
tests/test_agent_tools.py
tests/test_conversation.py
tests/test_prompts.py
tests/test_qwen_backend.py
tests/test_tui_completion.py
tests/test_tuiview.py
```

Pre-existing OpenSpec archive/spec movement:

```text
openspec/changes/add-image-masking-and-previews/** (deleted from active location)
openspec/changes/archive/2026-08-27-add-exact-tokens-office-mcp/** (untracked)
openspec/changes/archive/2026-08-27-add-image-masking-and-previews/** (untracked)
openspec/specs/image-job-control/spec.md
openspec/specs/qwen-agent-evaluation/spec.md
openspec/specs/qwen-agent-tools/spec.md
openspec/specs/qwen-tool-selection/spec.md
openspec/specs/tui-commands/spec.md
openspec/specs/masked-image-editing/** (untracked)
openspec/specs/qwen-mcp-tools/** (untracked)
openspec/specs/qwen-structured-documents/** (untracked)
openspec/specs/qwen-token-accounting/** (untracked)
```

Pre-existing untracked implementation paths:

```text
ccb/agent/documents.py
ccb/agent/mcp.py
ccb/chat/token_worker.py
docs/QWEN_AGENT_PLATFORM_TODO.md
docs/QWEN_TOKENS_DOCUMENTS_MCP.md
tests/test_documents.py
tests/test_mcp.py
tests/test_tokens.py
```

The new `openspec/changes/harden-qwen-agent-control-plane/` directory is the only path created by the proposal/apply work before product implementation.

## Implementation ownership

The following shared control-plane domain is sequential-only for this change:

```text
ccb/config.py
ccb/agent/loop.py
ccb/agent/trajectory.py
ccb/agent/completion.py
ccb/agent/checkpoint.py
ccb/agent/prompt.py
ccb/agent/tools.py
ccb/chat/backends.py
ccb/chat/engine.py
ccb/chat/conversation.py
ccb/chat/controller.py
```

No two agents or worktrees may concurrently edit that domain. After its interfaces stabilize, independent work may be isolated by exact non-overlapping ownership:

- trajectory/evaluation fixtures and their dedicated tests;
- TUI renderer-only tests after the persisted event schema is fixed;
- documentation after runtime configuration and commands are fixed.

Every edit must be applied on top of the current dirty file, reviewed as a focused diff, and tested before its task checkbox is marked complete. No pre-existing path may be reset, restored, or staged as part of this change.

