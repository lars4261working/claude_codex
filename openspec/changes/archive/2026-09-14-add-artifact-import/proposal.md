## Why

`ccb tui` cannot read a Claude Artifact through any of its three backends, and the
reason is structural rather than a missing feature switch.

Measured on this machine on 2026-08-30:

- The Claude backend is spawned as `claude -p --output-format stream-json --verbose`
  (`ccb/chat/backends.py:215`). The `Artifact` tool does not exist in print mode:
  asked to read an artifact URL, that process answers "no such tool" and enumerates
  only the finance MCP tools it does have.
- `--tools "Artifact"` does not recover it. The flag selects "from the built-in set",
  and `Artifact` is not a member of that set, so naming it produces the same result.
- `WebFetch` is not a workaround. A private artifact requires an authenticated
  claude.ai session; an unauthenticated fetch returns nothing usable.
- Codex and local Qwen have no claude.ai account channel at all.

The tempting fix — have ccb read the user's Claude credentials and call the artifact
endpoint directly — is rejected, not deferred. It would bind a standard-library-only
local tool to an undocumented remote API and to a credential store the user never
handed us, and it would fail silently the moment either changes. This project's stated
posture is hard path boundaries plus honest documentation, not capability smuggling.

What makes the feature possible anyway: when an interactive Claude Code session reads
an artifact, it writes the complete HTML to a local file. The content is already on
this machine. ccb does not need network capability or credentials; it needs the ability
to turn that landed file into conversation context that all three backends can see.

## What Changes

- Add an `/artifact` command that lists artifacts already landed on this machine and
  imports one into the current conversation.
- Add artifact discovery over the local Claude Code project directory, treated
  explicitly as best-effort: the layout it reads is an internal detail of another
  program, so a discovery miss degrades to "give me a path" rather than to an error.
- Add a standard-library HTML-to-text reduction sized for artifact pages, which are
  dominated by an embedded runtime script that must never reach model context.
- Represent an imported artifact as a visible `role="artifact"` message in the
  conversation, rendered as an import in all four presentation layers, so no reader
  mistakes fetched external prose for something the user wrote.
- Wrap imported content in an untrusted-content boundary at the conversation layer.
  An artifact may have been authored by someone other than the user, and it reaches
  Claude, Codex and Qwen alike, so the boundary cannot live in the Qwen tool layer.
- Bound the imported text against the per-turn context budget, with visible truncation.

## Capabilities

### New Capabilities

- `artifact-import`: A Claude Artifact that already exists as a local file can be
  turned into bounded, visibly-marked, untrusted conversation context available to
  every backend, without network access or credentials.

### Modified Capabilities

- `tui-commands`: `/artifact` joins the command registry as a listing-and-import
  command whose failure messages are actionable.

## Impact

- Code: new `ccb/chat/artifacts.py` (discovery, HTML reduction, import record);
  `ccb/chat/commands.py` (one `Command` entry, per R-U1); `ccb/chat/controller.py`
  (background execution per R-U9, view requests per R-U3);
  `ccb/chat/conversation.py` (`role="artifact"` in `_as_message_content`,
  `_format_gap`, `build_messages`); `ccb/chat/tuiview.py` (collapsed rendering per
  R-U20b); `ccb/chat/server.py` (web rendering); `ccb/markers.py` (shared untrusted
  delimiter helper).
- Persistence: imported text is stored inside the conversation JSON like any other
  message. No new store, no migration; conversations written before this change stay
  loadable because an unknown role is never produced retroactively.
- Configuration: one optional key for additional artifact search roots, defaulting to
  the standard Claude Code project directory. No new dependency.
- Sequencing: independent of `harden-context-trust-boundary`. That change hardens the
  boundary inside the Qwen agent layer; this one introduces the same discipline at the
  conversation layer. If it archives first, the delimiter helper introduced here is the
  natural place for both to converge; this change does not modify `ccb/agent/web.py`.
