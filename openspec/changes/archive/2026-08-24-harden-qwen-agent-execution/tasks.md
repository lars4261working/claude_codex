## 1. Completion Contract

- [x] 1.1 Add pure completion-contract types, conservative intent inference, phase derivation, and test-command recognition.
- [x] 1.2 Add unit tests for mutation, test, image, analysis-only, negated-action, and command-order scenarios.

## 2. Structured Tool Evidence

- [x] 2.1 Add an ordered structured event journal to `ToolContext` without changing model-facing tool responses.
- [x] 2.2 Record successful file paths, command exit/timeout metadata, failed attempts, and existing image output artifacts.
- [x] 2.3 Add tool-layer regression tests proving failed or unrelated tools cannot satisfy required effects.

## 3. Harness State and Verification

- [x] 3.1 Infer the contract at turn start and force continuous Thinking off only for action-contract turns.
- [x] 3.2 Add phase and missing-effect guidance to the agent status bar.
- [x] 3.3 Gate finalization on ordered effects, allow one corrective tool turn, and return an honest unsuccessful result when still incomplete.
- [x] 3.4 Expose stable machine-readable completion metrics without parsing TUI text.
- [x] 3.5 Add scripted loop regressions for read-only false completion, failed tests, tests-before-edit, corrected completion, and unaffected chat/review turns.

## 4. TUI Reliability and Labels

- [x] 4.1 Guard `curses.curs_set(1)` against unsupported-terminal `curses.error` and add a regression test.
- [x] 4.2 Extract a testable stats-line formatter and distinguish conversation estimate, cumulative session usage, and prior-turn input.
- [x] 4.3 Add rendering assertions for the previously observed 248 versus 33.8k measurement case.

## 5. Verification and Roadmap

- [x] 5.1 Run the focused completion-contract, agent-loop, tool, controller, and TUI tests.
- [x] 5.2 Run the full zero-model test suite and check that no `.ai-shared` runtime file changed.
- [x] 5.3 Re-run the isolated inventory repair benchmark with global Thinking enabled and verify the action override still edits and tests successfully.
- [x] 5.4 Record browser/Computer Use, Office/PDF, MCP, asynchronous image editing, and writable multi-agent work as separate follow-up changes rather than expanding this implementation.
