## 1. Recoverable Tool Output

- [x] 1.1 Add a bounded per-turn output store under the conversation working area, with size caps, atomic writes, and pruning tied to the conversation.
- [x] 1.2 Persist oversized results at the `clip()` call sites in the tool layer and append the retrieval path to the existing omission marker.
- [x] 1.3 Keep the path inside the workspace boundary so the existing file tool can read it with no new tool, schema, or permission.
- [x] 1.4 Report a persistence failure as a tool diagnostic and still return the bounded preview, never a path that does not exist.
- [x] 1.5 Add tests for oversized persistence, retrieval of the omitted middle, inline-size no-op, persistence failure, and pruning.

## 2. One Budget Vocabulary

- [ ] 2.1 Route the turn budget and the history budget through the shared counting entry point, branching on the returned count rather than on how it was produced.
- [ ] 2.2 Reinterpret existing character keys as fallback bounds and add optional token-denominated keys that take precedence when set.
- [ ] 2.3 Keep the calibrated estimate path working with no tokenizer environment, and label every displayed estimate.
- [ ] 2.4 Report the nearest limit, its unit, and its exactness in the context command, and announce the first time a token-based decision differs from what the character estimate would have done.
- [ ] 2.5 Add tests for exact path, fallback path, precedence of token keys, and the nearest-limit report.

## 3. Task-Aware Summarisation

- [ ] 3.1 Pass the active goal and unfinished todo items into the conversation summarisation prompt, from the structures the status projection already maintains.
- [ ] 3.2 Leave the prompt task-neutral when no todo state exists, so existing behaviour is preserved.
- [ ] 3.3 Add tests asserting unfinished items reach the prompt, that the archive and `summary` role behaviour is unchanged, and that a summariser failure still leaves the conversation usable.

## 4. Measurement and Verification

- [ ] 4.1 Measure one CJK-heavy and one code-heavy conversation under both units, and record how far the 1.6 characters-per-token assumption was off, in `docs/benchmarks/`.
- [ ] 4.2 Revisit the "history summarisation is unnecessary" decision in `openspec/specs/qwen-agent-context.md` R-C6 with the measured numbers, and either confirm it with data or open a follow-up.
- [ ] 4.3 Add the new cases to `docs/測試清單.md`.
- [ ] 4.4 Run `openspec validate improve-context-budget-fidelity --strict`, the focused tests, and the complete zero-model regression suite; record counts, skips, duration, and commit.
