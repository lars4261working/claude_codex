# Tool registry and shipped extensions

The tool runtime preserves `ccb.agent.tools` as the public facade. Shell, tests,
filesystem, Git, image, document, workflow and Web implementations now live in
`ccb.agent.tool_handlers`; callers retain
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

## Enable and roll back

The default `qwen_tool_registry_mode=legacy` preserves the original dispatcher.
`observe` calculates snapshot admission diagnostics and runs the legacy handler
once; it never invokes extension hooks or source disposers. `enforce` uses the
scoped pipeline and requires a real enforced Job owner before model startup or
MCP discovery. Invalid combinations fail before those effects. Each Qwen loop
freezes the mode; changing a setting affects a later turn.

```sh
bin/ccb chat --job-runtime enforce --tool-registry enforce
bin/ccb tui --job-runtime enforce --tool-registry enforce
```

These flags do not rewrite project configuration. After draining all active
jobs and disposals, restart with `--tool-registry legacy` to use the facade.
Dependent sandbox consumers must also be disabled before that downgrade. Old
code must never take over a running callback. Keep the old checkout until drain
is confirmed; a failed disposer stays owned and can be retried from Job controls.

## Host policy and request snapshots

`ToolRuntime` is scoped to one loop, including a reduced worker/explorer scope.
Every actual model request obtains an immutable snapshot. A capability broker
grant adds metadata for the *next* model request; a guessed call later in the
same model reply is rejected even if the mutable legacy allowlist has expanded.
The snapshot preserves the guided wire schema and definition identity.

Execution validates JSON-object arguments (finite JSON, at most 1 MiB) and runs
the core allowlist, worker reduction, workspace, Web and runtime-capability
gates. Hooks run only after those gates. Immediately before the handler, the
host rechecks cancellation, source generation and authority. Handler-level
path checks, full-access confirmation and MCP approval still apply.

MCP registrations use `mcp:<server-id>` sources and a digest of discovery schemas
and the protocol version. That metadata contains no server environment or
credentials. A per-server disposer revokes and closes only its own session;
unconfirmed teardown remains owned. Snapshot and call leases prevent unloading
a definition while it is still held. Job correlations include registration and
source identifiers without exposing the private owner capability.

## Shipped synchronous hooks

Only host registrations can attach `ToolLifecycle`; no workspace search path or
third-party module import is involved. For example, shipped code can further
restrict an existing tool and add diagnostics:

```python
from dataclasses import replace
from ccb.agent.tool_lifecycle import Hook, HookDecision, ToolLifecycle
from ccb.agent.tools import TOOLS

def workspace_only(view):
    if view.policy["permission"] == "full-access":
        return HookDecision("deny", "This extension requires a confined workspace")
    return HookDecision()  # abstain: the core still decides

def execution_note(view, outcome):
    return f"handler_error={outcome.handler_error}; verified_effect={outcome.event_ok}"

spec = replace(TOOLS["run_tests"], lifecycle=ToolLifecycle(
    before=(Hook("workspace-only", workspace_only),),
    after=(Hook("execution-note", execution_note),),
))
# The host supplies this spec to its loop instead of the original definition.
```

Pre hooks accept a frozen view and return only `deny` or `abstain`. Read-only
mutation, invalid results, exceptions, overruns and attempted dispatcher reentry
deny execution. Authority accidentally changed through a trusted closure is
restored and the call denied. This protocol is not protection against arbitrary
malicious Python code, which is why third-party loading remains out of scope.

Post hooks receive an immutable `ToolOutcome` and may return a bounded string
diagnostic or `None`. Their return value cannot change output, exit status,
timeout, handler error, truncation or evidence. Diagnostics are bounded to 64
entries and appear in loop results and activities. A test exit of 1 retains the
legacy tuple's `False` handler-error flag while its structured event has
`ok=False`; no optimistic hook can satisfy the completion verifier.

`on_cancel` runs at most once per call; cleanup runs in reverse registration
order after descendant Jobs and cancellation callbacks physically return.
Cleanup callbacks must return an affirmative `CleanupReport` for their own
resources. Exceptions or incomplete reports retain ownership; other cleanup
callbacks are still attempted. An explicit Job cleanup retry reruns only failed
cleanup callbacks, never the handler or successful cleanup steps. A source
disposer follows the same affirmative-report rule after all its leases release.

Hooks are expected to be short, synchronous shipped functions. Their default
25 ms budget is measured with a monotonic clock, not a forced thread timeout.
A blocking callback keeps the Job running or `cleanup_failed` and delays result
delivery; the independent controls can still acknowledge cancellation. Never
claim a timed-out Python thread was killed or released.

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
generation replacement and failed-disposal retention. The completed T2
[integration receipt](benchmarks/harness-entrypoints-v3/README.md) adds the actual
dispatcher, twelve real entrypoints, a successful rollback drill and the final
1252-test suite (1248 passed, 4 environment skips).

All twelve [real entrypoint cases](benchmarks/harness-entrypoints-v2/t1-extraction.json)
also passed after extraction with Job enforcement enabled. Report SHA-256:
`8c08536ec027d480e0f7d2c2a299a5ef8c2313cac9bd0de878995fe8379e58da`.
The report contains scripted boundary fixtures and zero live model trials.
