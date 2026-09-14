## Why

The Harness owns two context slots the model is trained to trust without re-deriving them: the `<agent_status>` block and tool results. Both currently accept text that did not originate from the Harness.

A reproduction on 2026-08-27 confirmed the first hole. `loop.py` populates `current_subgoal` from model-authored activity text, `AgentStatus.render()` serializes it with `json.dumps()`, and JSON does not escape `<` or `/`. A subgoal containing `</agent_status>` therefore closes the status container early, and because `_replace_status` matches the block non-greedily, the stale block is never fully removed: three injections produced three copies of the injected fragment and four closing tags inside one message. Everything after the forged close reads as Harness-authored text that the model treats as authoritative, and it accumulates for the rest of the turn.

The second hole is that the untrusted-content boundary is attached to the fetching tool rather than to the data. `delimit_untrusted_content()` wraps a live `read_webpage`, search, or MCP response, but a file written by `download_file` and then read back with `read_file`, or a note returned by an Explore subagent that read a hostile page, re-enters context as plain text with no boundary.

Both are the "status bar poisoning" and "prompt injection" failure modes the reference material names as the core context-security threats, and both are cheap to close now.

## What Changes

- Make the agent status container unforgeable: escape the delimiter characters when rendering, verify the rendered block contains exactly one opening and one closing tag, and make injection idempotent so a message can never hold more than one status block.
- Treat every Harness-owned tagged container the same way: no field derived from model output, tool output, or file content may emit its delimiter.
- Attach the untrusted boundary to the data, not to the tool: content that entered the workspace from the network keeps a provenance marker, and a later read of that content is delimited as untrusted.
- Delimit Explore subagent notes as untrusted when that subagent consumed any network source in its own turn.
- Require a per-turn confirmation for the first shell execution while `full-access` is active, reusing the existing capability/approval broker rather than adding a new UI.
- Add regression tests that actually traverse the forged-delimiter and provenance branches, since the existing tests only ever pass clean strings.

## Capabilities

### New Capabilities

- `agent-context-integrity`: Harness-owned tagged containers are unforgeable and idempotent, and untrusted provenance travels with data across tools, subagents, and turns.

### Modified Capabilities

- `qwen-agent-tools`: A read of network-provenance content is delimited as untrusted; `full-access` shell execution requires a per-turn confirmation.
- `qwen-web-research`: A downloaded file carries its untrusted provenance to every later read instead of losing it at write time.

## Impact

- Code: `ccb/agent/status.py` (render/escape/inject), `ccb/agent/loop.py` (status construction, Explore note return path), `ccb/agent/tools.py` (`read_file`, `download_file`, shell confirmation), `ccb/agent/web.py` (`delimit_untrusted_content` reuse), `ccb/agent/sandbox.py` (`full-access` gate), `ccb/agent/capability.py` (approval reuse).
- Persistence: a small provenance sidecar for files written by network tools; absence of the sidecar is treated as "unknown, not trusted" only for files inside the download directory, so existing workspaces need no migration.
- Configuration: one new key for the `full-access` confirmation, defaulting to on. No new dependency; escaping and provenance are standard-library only.
- Sequencing: the status requirements modify behaviour introduced by `harden-qwen-agent-control-plane`; that change should be archived first so this delta applies to a settled baseline.
