# Harness entrypoints, corpus v2

These immutable reports contain scripted product integration evidence, with
zero live model trials. The runner launches the real `bin/ccb` and verifies
HTTP/SSE, persisted results, tool effects and independently read files. Model,
image executable and MCP peers are local fixtures. Corpus v2 requires two real
test executions (failure before repair, success after repair), checks that the
test itself was not modified, and uses unique tool-call IDs across rounds.

| Report | Source and mode | Result | SHA-256 |
|---|---|---|---|
| [baseline.json](baseline.json) | Restored `36871664388b3f57bbbe067ef42a4cbf0ddbed23`, legacy | 10 passed, 2 known gaps | `9287df2fdb196f33b6e1502138f605717be09b90fad4f485d7f3667447a5326e` |
| [j2-enforce.json](j2-enforce.json) | J2 working tree based on `a12b838`, enforce | 12 passed | `75dd17a50950f8e93e8819780375c2be8c1c339799edc47588103948e158f3e8` |

The manifests fix matching fixture and oracle digests and record the exact
runtime source digest, including the candidate's uncommitted state. The baseline
gaps are dropped MCP configuration and a delayed shell side effect after stop.
The candidate also requires owner-scoped terminal Job receipts with confirmed
release. Passing this MCP fixture does not establish the pending J3 session
resource ownership contract.

J2's full suite ran 1222 tests in 163.697 seconds: 1218 passed and 4 environment
skips. Log SHA-256:
`aa6b20f48e0423122c7843a7986b5af17b4b48596e44b04e9108d5e2955d367e`.
The focused shutdown/control checks include a live resource surviving backend
return, retained cancellation controls, unsent input preservation and delayed
assistant persistence until release.

One sample per case cannot support p95 or model-quality comparisons. Unknown
timings and token usage remain null. Policy differs deliberately between the
legacy baseline and enforced candidate; these are migration checks, not paired
model-quality trials. Later stages append new reports rather than replacing
these receipts. See [Job runtime](../../JOB_RUNTIME.md) for operation and limits.
