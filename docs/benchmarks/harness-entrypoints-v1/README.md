# Harness entrypoint baseline v1

This is scripted product integration evidence, with **zero live model trials**.
The fixed source is `36871664388b3f57bbbe067ef42a4cbf0ddbed23`. The model HTTP
server, mflux executable and MCP server are fixtures; `bin/ccb`, HTTP/SSE,
tools, permissions, persistence and independent file readback are real.

The immutable [baseline.json](baseline.json) contains twelve cases: ten passed,
and two known gaps. MCP configuration is dropped between engine and backend;
`run_bash` continues its delayed side effect after a stop request. Candidate
code must fix these gaps; the baseline gate intentionally remains false.

SHA-256: `e43f90c22721e070a705c10aa23030692d120a604302cd00d2fea9a16199bb17`.
Each manifest also fixes the runtime source, fixture, oracle and recording
digests. Raw private runtime data is excluded. Unknown token usage is null;
the scripted model cost is zero. One sample per case does not support p95 or
model-quality rankings.

The external `harness-entrypoints-baseline-v1.json` was a fixture calibration
run: its fake model server lacked the legitimate `/unload` endpoint. It is
retained in the backup directory, but its image failure is not a product bug.
This checked-in report corresponds to the corrected external `baseline-v2`.

Later J2 validation found two additional limits in this v1 corpus: its repair
oracle checked the repaired file but did not require actual `run_tests`
execution, and its scripted server reused tool-call IDs across model rounds.
Consequently its default trajectory metric and repair pass are not evidence for
those contracts. The immutable report is retained for provenance. Corpus v2
uses unique call IDs and checks two real test exits plus independent execution
readback; new baseline and candidate results use that corrected corpus.

## E foundation validation, 2026-09-06

- Focused evaluation and real-entrypoint checks: 32 passed.
- Full suite: 1190 tests in 157.518 seconds; 1186 passed, 4 environment skips.
  Log SHA-256: `06592615feceb91e9575a5cfa517711a57a7ff13d6f8358d45c0738646686a2d`.
- Independently restored baseline clone reads a new conversation with image
  metadata and executes its original RunRecord evaluator successfully. The new
  report envelope is an explicit evaluator input, never a conversation file.
- All five harness change specifications pass strict validation. Global
  validation has one pre-existing failure in `add-artifact-import`: the
  "Discovery is best-effort and degrades to a path" requirement lacks a SHALL
  or MUST. That unrelated specification is unchanged.
- Baseline tag and both rollback bundles match the planning receipt hashes.

This checkpoint covers the E foundation and the MCP configuration forwarding
fix. Native sandbox evidence, J/T/S/M integration, external adapter protocol
checks and paired live evaluation remain tracked in OpenSpec. No model weights
were downloaded and no live inference endpoint was called.
