# Design notes — artifact import

## Measured facts this design rests on

All measured on 2026-08-30 on this machine. Do not overturn these without re-measuring.

1. **`claude -p` has no `Artifact` tool.** Prompted to read an artifact URL with the
   `Artifact` tool, it replies "no such tool" and lists only the finance MCP tools
   available in that project. Adding `--tools "Artifact"` changes nothing: `--tools`
   selects from the built-in set and `Artifact` is not in it. Note the flag is
   variadic, so the prompt must arrive on stdin or it is swallowed as a tool name.

2. **An artifact read by an interactive session lands as a local HTML file** under
   `~/.claude/projects/<project-slug>/<session-id>/tool-results/artifact-<id8>-<ver>-<hash>.html`.
   Exactly one such file existed on this machine when the design was written, which is
   a single sample of a naming convention owned by another program. This is why
   discovery is specified as best-effort with a path fallback, and why the fallback is
   part of the requirement rather than an error branch.

3. **The first line of that file is the platform runtime, not content.** The artifact
   HTML is wrapped at publish time in a `<head>` carrying a multi-kilobyte inlined
   frame-runtime script. In the sampled 35.3 KB file, the runtime occupies line 1 and
   the authored content begins on line 2. A naive tag strip would spend most of the
   import budget on minified JavaScript, so script and style elements must be dropped
   by element, not by regex over the whole document.

4. **`<title>` sits in the body, not the head.** Because the platform supplies its own
   head, the author's `<title>` element appears after `<body>`. Title extraction must
   scan the document, not only the head, and must tolerate its absence.

## Rejected: reading claude.ai directly

Two variants were considered and both are rejected.

- *Use the user's Claude credentials to call the artifact endpoint.* This binds ccb to
  an undocumented remote API and to a credential store it was never given, for a
  feature that is fully achievable from local files. It is also the kind of capability
  that fails silently rather than loudly when the far side changes.
- *Drive an interactive `claude` session under a pty so the `Artifact` tool exists.*
  This trades a small feature for a large, fragile subsystem — terminal emulation,
  prompt-state detection, permission prompts — and it would still only work for the
  Claude backend.

The import path costs one file read and works identically for Claude, Codex and Qwen.

## Why a new role rather than a user message

`role="artifact"` is added alongside the existing `user` / `assistant` / `summary`
roles rather than folding imported text into a user message.

Folding it in would make an imported page indistinguishable from something the user
typed, at four separate layers, and the conversation is the exact place where that
distinction has to survive: the text is later replayed into `build_prompt()` for
Claude and Codex and `build_messages()` for Qwen, and it is synced into `HANDOFF.md`.
This mirrors the reasoning already settled for `role="summary"` in R-U5 — a
transformation of the conversation must be visible in every layer that renders it.

The message carries its provenance (URL when known, title, source path, artifact id)
so the boundary text can name where the content came from.

## Why the untrusted boundary lives in the conversation layer

`delimit_untrusted_content()` exists in `ccb/agent/web.py`, but its marker text names
web content and its call sites are Qwen tool results. An imported artifact reaches all
three backends through the conversation, so the boundary has to be applied where the
message is rendered, not where a tool returns.

The shared helper therefore goes in `ccb/markers.py`, which already exists as the
single home for context marker strings. `ccb/agent/web.py` is deliberately left
untouched: `harden-context-trust-boundary` is in flight over that file, and converging
the two markers is that change's business, not this one's. The duplication is known and
bounded to one constant pair.

The escaping requirement is not decorative. An artifact is HTML authored by whoever
published it, possibly not the user, and a page that prints the end marker as literal
text would otherwise appear to close its own boundary — the same forged-delimiter
failure `harden-context-trust-boundary` documents for the status container.

## Budget and truncation

Imported text competes with conversation history for the per-turn budget
(`qwen_history_chars`, default 240000, consumed by `build_messages`). An unbounded
import can evict the conversation it was meant to inform.

The import is therefore capped, and truncation is stated inside the imported message
where every renderer already shows it, rather than only as a transient notification.
A silently shortened import is worse than a refused one: the model answers confidently
from a document whose second half it never saw.

## Rendering

Artifact text is long by nature, so it uses the collapse mechanism established by
R-U20b: one summary line by default, click to expand, full text retained in the
message. The hit key is derived from the message `ts`, not its list index, for the
reason given in R-U18 — `/compact` and `/rewind` shift indices.
