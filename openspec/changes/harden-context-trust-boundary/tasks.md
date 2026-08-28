## 1. Status Container Integrity

- [x] 1.1 Escape `<` to its `\u003c` JSON escape in `AgentStatus.render()` after serialization, and assert the rendered text holds exactly one `STATUS_START` and one `STATUS_END` before returning.
- [x] 1.2 Raise `TrajectoryError` when the single-pair invariant cannot be met, and confirm the loop treats it as a Harness fault that stops the request instead of sending an ambiguous container.
- [x] 1.3 Audit every `AgentStatus` field for its actual source and record in the module docstring which ones are model-authored (`current_subgoal`, `unresolved_questions`, `queued_followups`), replacing the current "Harness-controlled inputs" claim with the accurate one.
- [x] 1.5 Apply the same invariant to the delegation container in `handoff.py`: neutralise the four container literals in section content, restrict `label`/`task_id` to a fixed character set, flag a section whose content carried a delimiter with `forged_delimiters="true"`, append a Harness `delimiter-warning` section, and assert the rendered section count matches the sections actually supplied.
- [x] 1.4 Add unit tests that render each model-authored field containing `</agent_status>`, `<agent_status version="2">`, and a nested pair, asserting one delimiter pair and that the payload survives as readable escaped text.

## 2. Idempotent Injection and Self-Healing

- [x] 2.1 Replace the non-greedy block removal in `_replace_status()` with a removal that strips any `STATUS_START` occurrence through the end of the remaining status region, so unmatched fragments cannot strand a tail.
- [x] 2.2 Verify after writing in `inject_status()` that the target message holds exactly one block, for both string content and parts-list content.
- [x] 2.3 Add a regression test that injects five times into one message with a hostile subgoal and asserts a constant block count and non-growing length.
- [x] 2.4 Add a test that starts from a message already containing a stranded pre-change fragment and asserts the next injection heals it.

## 3. Provenance-Aware Reads

- [x] 3.1 Define the bounded `.ccb/provenance.json` record (workspace-relative path, source URL, fetch time, tool) with size and entry caps, atomic rewrite, and tolerant reads of a corrupt file.
- [x] 3.2 Record provenance on successful atomic publication in `_do_download_file()`, and never on a failed, cancelled, or hash-mismatched download.
- [x] 3.3 Consult provenance in `read_file` and wrap hits with `delimit_untrusted_content()` plus the recorded source, leaving bytes and existing truncation markers unchanged.
- [x] 3.4 Treat any file inside the download destination with no entry as unknown-therefore-untrusted, and treat provenance-store failure as a single reported diagnostic rather than a read failure.
- [x] 3.5 Add tests for downloaded-then-read, ordinary project file, missing entry inside the download destination, and corrupt provenance store.

## 4. Delegated Note Boundary

- [x] 4.1 Track in the Explore subloop whether any network source or network-provenance file was consumed.
- [x] 4.2 Wrap the returned note in the untrusted boundary with its source list when that flag is set, and leave the local-only path byte-identical to today.
- [x] 4.3 Add tests for a network-backed exploration and a local-only exploration, asserting the boundary appears only in the first.

## 5. Full-Access Shell Confirmation

- [x] 5.1 Add the per-turn confirmation gate for the first command execution under `full-access`, reusing the capability/approval broker and showing the exact command.
- [x] 5.2 Scope approval to the current turn, leave `workspace-write` unchanged, and return an actionable tool error on denial without terminating the turn.
- [x] 5.3 Add the configuration key with an on-by-default value and document that it does not turn command interception into a sandbox.
- [x] 5.4 Add tests for first call, later calls in the same turn, denial, `workspace-write` unaffected, and turn boundary resetting the approval.

## 6. Documentation, Snapshots, and Verification

- [x] 6.1 Add the new rules to the Chinese design specs: a status-integrity rule in `openspec/specs/qwen-agent-context.md`, and provenance plus full-access confirmation rules in `openspec/specs/qwen-agent-tools.md`, each with its reason and the reproduction that motivated it.
- [x] 6.2 Add the new cases to `docs/測試清單.md` under the existing Qwen backend and tools rows.
- [x] 6.3 Confirmed no snapshot regeneration is needed: the stored snapshot holds the system prompt, not the status render, and the full suite passes unchanged. Left alone rather than touched for its own sake.
- [x] 6.4 Run `openspec validate harden-context-trust-boundary --strict`, the focused new tests, and the complete zero-model regression suite; record counts, skips, duration, and commit.
- [x] 6.5 Re-run the original reproduction from `docs/教材對照-AI-Agent精讀課.md` §4.1 and record the corrected output in the verification report.
