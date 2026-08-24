## 1. Structured Native Tool Evidence

- [x] 1.1 Extend `ToolEvent` and `ToolContext` with native test metadata and selected tool-pack observability.
- [x] 1.2 Update completion inference/effect checks and metrics for `apply_patch` and `run_tests`.

## 2. Native Coding Tools

- [x] 2.1 Implement transactional, workspace-confined unified-diff `apply_patch` with deletion/rename rejection.
- [x] 2.2 Implement fixed-argv, bounded `git_status` and `git_diff` tools usable in read-only mode.
- [x] 2.3 Implement recognized-command validation, runner auto-detection, bounded execution, and result parsing for `run_tests`.
- [x] 2.4 Register string/boolean-only tool schemas and update tool-layer reporting/documentation.

## 3. Task-Aware Tool Packs

- [x] 3.1 Implement a pure conservative selector for chat, read, coding, image, and full fallback packs.
- [x] 3.2 Wire selection into the Qwen backend after image discovery, preserving explicit allowlists and runtime availability.
- [x] 3.3 Add the `qwen_dynamic_tools` default/config plumbing and expose pack name in completion metrics.

## 4. Verification

- [x] 4.1 Add native tool security, transaction, Git, test parser, permission, and evidence unit tests.
- [x] 4.2 Add selector/backend regressions for each pack, ambiguity, images, disabled selection, and explicit allowlists.
- [x] 4.3 Run focused and full suites plus strict OpenSpec validation.
