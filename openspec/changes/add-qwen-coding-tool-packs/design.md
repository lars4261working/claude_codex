## Context

The Qwen harness currently exposes static `ToolSpec` objects and records ordered `ToolEvent` evidence, but Git inspection, patch application, and tests all flow through `run_bash`. That makes a small model compose shell unnecessarily and leaves the harness parsing command text to decide whether verification happened. The existing Qwen tool parser is most reliable with string/boolean schema fields, so new tool schemas must keep that constraint.

## Goals / Non-Goals

**Goals:**

- Give coding turns narrow, first-class tools whose outcomes are machine-readable.
- Apply multi-hunk patches without shell interpolation or writes outside the workspace.
- Return concise Git/test summaries while retaining bounded diagnostic output.
- Reduce the tool schema for confidently classified turns while preserving capability for ambiguous turns and explicit user overrides.

**Non-Goals:**

- Replacing the workspace permission model or making `run_bash` a hard OS sandbox.
- Supporting file deletion or rename through the first `apply_patch` implementation.
- Adding network, browser, Office, PDF, or MCP tools in this change.
- Using an LLM call to classify tools.

## Decisions

1. **Use static tools and deterministic packs.** `TOOL_SPECS` remains byte-stable. A pure selector filters permitted specs into `chat`, `read`, `coding`, or `image` packs from explicit keywords, attachment state, and completion intent. Ambiguity returns the full permitted set. An explicit non-empty `qwen_tool_names` bypasses automatic selection.

2. **Use standard unified diffs with a check/apply transaction.** `apply_patch` accepts a string patch, validates every `---`/`+++` target through `Workspace.resolve(for_write=True)`, rejects deletion/rename and malformed headers, then runs `git apply --check` followed by `git apply` using argv and stdin rather than a shell. It records mutation evidence only after content actually changes. Non-Git projects receive an actionable fallback to `edit_file`/`write_file`.

3. **Keep Git reads shell-free.** `git_status` and `git_diff` invoke Git with fixed argv, optional validated paths, short timeouts, and bounded output. They require only read permission and never modify the index or worktree.

4. **Make test execution explicit and parseable.** `run_tests` accepts an optional command string. Explicit commands must be recognized test commands and still pass the workspace command safety policy. With no command, a deterministic detector chooses a common runner from project files. The result records runner, return code, timeout, and parsed passed/failed/skipped counts in `ToolEvent`.

5. **Completion trusts native evidence.** A successful changed `apply_patch` event satisfies mutation. A successful, post-mutation `run_tests` event satisfies tests without reparsing UI text; recognized `run_bash` tests remain compatible.

## Risks / Trade-offs

- [Keyword selection could omit a needed tool] → Use narrow packs only for confident image, coding, read-only, or ordinary-chat intent; otherwise return every permitted tool. Keep manual `qwen_tool_names` authoritative.
- [A valid patch dialect may be rejected] → Document standard unified diff input and return a precise error with `edit_file` as fallback.
- [Test count parsers vary by framework] → Counts are optional observability fields; exit code remains authoritative.
- [More static tools increase the global registry] → Dynamic packs keep each model request smaller than the current all-tools schema.

## Migration Plan

Enable task-aware selection by default with a `qwen_dynamic_tools` escape hatch. Existing `qwen_tool_names` configurations retain their exact allowlist behavior. Rollback consists of disabling dynamic selection; legacy file tools and `run_bash` remain available.

## Open Questions

Browser/network/Office/MCP tools require separate trust and dependency designs. Patch deletion can be added later behind an explicit destructive-operation contract.
