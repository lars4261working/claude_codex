# Tool registry and shipped extensions

The T1 foundation preserves `ccb.agent.tools` as the public facade. Shell and
test implementations now live in `ccb.agent.tool_handlers`; callers retain
`ToolSpec`, `ToolContext`, `TOOLS`, `TOOL_SPECS`, `available_tools`,
`openai_schema` and `execute`. Permissions and evidence issuance stay in the
facade and existing handlers. Qwen's string/boolean parameters, guided schemas,
ordering, parser behavior and test-exit semantics are unchanged.

`tool_registry.py` supplies immutable captured definitions, registration identity,
source/version/generation metadata, request snapshots and call leases. Discovery,
shown schemas and executable names are separate. Revocation rejects new
admissions immediately and is checked again at dispatch. A source's old
definition stays available to existing holders until their snapshot/call leases
release. Duplicate names are rejected atomically; another scope has its own
namespace. Replacing a source requires its previous generation to finish
disposal. A failed disposer remains pending for explicit cleanup retry.

There is no workspace plugin loader. Python files, SKILL.md content and MCP
descriptions cannot install a callback. Only code explicitly shipped and
registered by the host can participate in this interface. Python callbacks are
trusted code, not a security sandbox for arbitrary extensions.

The foundation's registry is not yet the production dispatcher. T2 will connect
the fixed policy pipeline, bounded pre/post diagnostics, Job resource ownership
and source disposal. Until that integration gate passes, the existing facade
continues to execute each real tool exactly once.

## Compatibility receipt

`tests/fixtures/tool-registry-v1.json` captures the J checkpoint
`3423b9d` before module extraction. It includes all 22 guided tool definitions,
13 permission/worker schema projections and the XML/native JSON-string parser
examples. File SHA-256:
`138b9ea9b724da0112802305852ffec803ca608d55bf4a6e6ae9352f99a7cbe2`.
The complete ordered catalog wire digest is
`4bd5952082a86061e4f6a81add09757994d70b1f76080cd4706be55cb370a4ea`.
The snapshot registry reproduces those bytes without updating the fixture.

Validation for the extraction: 237 existing tool/worker/parser tests passed;
six registry/schema tests passed, including mutation, guessed names, revocation,
generation replacement and failed-disposal retention. Later receipts add the
live dispatcher integration and the complete suite before T is marked complete.

All twelve [real entrypoint cases](benchmarks/harness-entrypoints-v2/t1-extraction.json)
also passed after extraction with Job enforcement enabled. Report SHA-256:
`8c08536ec027d480e0f7d2c2a299a5ef8c2313cac9bd0de878995fe8379e58da`.
The report contains scripted boundary fixtures and zero live model trials.
