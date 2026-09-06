# Harness entrypoints, corpus v3

Corpus v3 adds explicit registry/sandbox/model-capability modes to the existing
runner and checks registration/source identity on actual enforced tool Jobs.
It also exercises the registry CLI startup override while leaving the fixture
project's registry setting at legacy. The model/image/MCP peers remain local
fixtures; there are zero live model trials. Earlier v2 reports remain immutable;
their fixture/oracle digests differ and must not be treated as paired samples.

[t2-enforce.json](t2-enforce.json) passes all twelve real CLI, PTY, HTTP/SSE,
readback and process-cleanup scenarios with Job and tool registry enforcement.
SHA-256: `f570cbcd133c957dd41062b52c39cc0e3ff21a54dc146e86472760c2b1f9c087`.
The report records the candidate's runtime tree digest and dirty state on top
of the T1 checkpoint; it is not a claim that the T1 commit contains T2 code.

[t2-rollback.json](t2-rollback.json) records an enforced MCP call through the real
frontend, followed by source/process drain and restart from the independently
restored T1 checkpoint `7a98036f5b338d3f035ff5a93bee76d4d2122ff3`.
The old facade reads the exact persisted conversation, preserves all previous
Job sidecar hashes and exits with code 0.
SHA-256: `91f1e0c5736ff0f435d2aff36fe307d1ce6aa78cfbf7f41560af6771633ef240`.

The final T suite ran 1252 tests in 174.488 seconds: 1248 passed, 4 environment
skips. Log SHA-256:
`c603c397f301adfa3d7bdfe68e26444857bdf022e7d790b44574455a24b91eb2`.
An earlier run had one missing exception-name import in a newly added MCP test;
the final run includes that correction. Production behavior had no failing case.
Focused tests cover frozen arguments, authority mutation, hook reentry,
nonzero-test evidence, explicit cleanup retries, physical callback return,
per-source disposal, independent owners and the real capability-broker loop.

The exact 22-tool catalog and all thirteen permission/schema projections remain
byte-identical to `tests/fixtures/tool-registry-v1.json`. See
[Tool extensions](../../TOOL_EXTENSIONS.md) for activation and rollback.
