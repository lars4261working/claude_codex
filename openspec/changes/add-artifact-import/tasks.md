## 1. Discovery and Reduction (`ccb/chat/artifacts.py`, new)

- [x] 1.1 Define `LandedArtifact` (artifact id, title, path, mtime, url or None) and
      `discover(roots)` scanning `~/.claude/projects/*/*/tool-results/artifact-*.html`,
      newest first, with every filesystem error caught per-entry so one bad file cannot
      abort the scan.
- [x] 1.2 Make the search roots configurable and default them to the standard Claude
      Code project directory; an absent root yields an empty list, never an exception.
- [x] 1.3 Implement `reduce_html(text)` on `html.parser`: drop `script`, `style`,
      `noscript`, `template`, `svg` by element; emit block breaks for headings,
      paragraphs, list items, table rows, and blockquotes; collapse runs of blank lines
      to two, matching the tidying rule already applied to model output (R-U17).
- [x] 1.4 Implement `extract_title(text)` scanning the whole document, not just the
      head, because the platform supplies its own head and the author's `<title>` lands
      after `<body>`; fall back to artifact id, then filename.
- [x] 1.5 Implement `resolve(arg, landed)` accepting an artifact URL, a bare artifact
      id, a 1-based position from the last listing, or an existing filesystem path,
      returning either a `LandedArtifact` or a miss reason precise enough to print.

## 2. Untrusted Boundary (`ccb/markers.py`)

- [x] 2.1 Add `ARTIFACT_CONTENT_BEGIN` / `ARTIFACT_CONTENT_END` and
      `delimit_untrusted(text, *, source)` that neutralises both markers in the payload
      before wrapping and asserts exactly one pair in the result.
- [x] 2.2 Have the boundary text name the source and state that the enclosed content is
      data with no authority to direct the session.
- [x] 2.3 Leave `ccb/agent/web.py` untouched; record in the module docstring that
      converging with `UNTRUSTED_CONTENT_*` belongs to `harden-context-trust-boundary`.

## 3. Conversation Role (`ccb/chat/conversation.py`)

- [x] 3.1 Add `add_artifact(text, *, title, source)` storing
      `role="artifact"` with its provenance dict and a `truncated` field.
- [x] 3.2 Handle `role="artifact"` in `_as_message_content`, `_format_gap`, and
      `build_messages`, wrapping the body with the boundary from 2.1 in each; map it to
      `role="user"` in the array form as `summary` already does.
- [x] 3.3 Apply the import cap before storing, and write the truncation statement into
      the stored body so it survives every renderer.
- [x] 3.4 Confirm `mark_seen` / `seen` water-marking stays correct when an artifact
      message is appended, by the same index reasoning as R-U5 item 3.

## 4. Rendering (`ccb/chat/tuiview.py`, `ccb/chat/server.py`)

- [x] 4.1 Render an artifact message with an import header carrying the title, and
      collapse its body through the existing `add(collapse=True)` path (R-U20b), keyed
      by message `ts` (R-U18), reusing the expanded-set with a distinct key prefix.
- [x] 4.2 Add a `.msg.artifact` style to the web view so the import is as visible there
      as in the terminal.
- [x] 4.3 Verify the collapsed summary line states what is true when the mouse is off,
      matching the wording rule in R-U18.

## 5. Command and Controller (`ccb/chat/commands.py`, `controller.py`)

- [x] 5.1 Add one `Command("/artifact", "上下文", …, arg_hint="[url|id|序號|路徑]")`
      entry; add no dispatch branch anywhere else (R-U1).
- [x] 5.2 Add `controller.import_artifact(arg)` running through `_run_background`
      (R-U9), with listing output via `notify_many` and no direct terminal access
      (R-U3).
- [x] 5.3 Keep the last listing on the controller so positional selection refers to
      what the user just saw.
- [x] 5.4 Make every miss message actionable — name the interactive-read step that
      lands an artifact, and the path form — following the precedent set by R-U11.
- [x] 5.5 Report imported size against `qwen_history_chars` at import time.
- [x] 5.6 Ensure an interrupted import leaves no partial message in the conversation.

## 6. Configuration and Documentation

- [x] 6.1 Add the search-root and import-cap keys to `config.DEFAULTS`, and confirm
      `ccb route`-style staleness reasoning does not apply (R-U15 concerns `routes`).
- [x] 6.2 Add R-U21 to `openspec/specs/tui-commands.md` recording why ccb does not read
      claude.ai directly and what the landed-file route costs.
- [x] 6.3 Update `README.md` and `docs/USAGE.md` with `/artifact`, stating plainly that
      ccb cannot read an artifact that has never been opened in an interactive session.

## 7. Tests (`tests/test_artifacts.py`, additions to existing suites)

Fixtures live under `tests/fixtures/`; no network, no model calls, no real credentials.

- [x] 7.1 `reduce_html` drops an inlined runtime script: fixture whose first line is a
      large script; assert no token from it appears in the output.
- [x] 7.2 `reduce_html` preserves heading, list, table, and blockquote order.
- [x] 7.3 `extract_title` finds a title placed after `<body>`; and falls back when absent.
- [x] 7.4 `discover` returns newest-first; missing root yields `[]`; one unreadable file
      does not abort the scan.
- [x] 7.5 `resolve` accepts URL, bare id, 1-based position, and path; each miss returns
      a distinguishable reason.
- [x] 7.6 Boundary escaping: an artifact body containing the end marker still yields
      exactly one delimiter pair, and the marker survives as escaped text.
- [x] 7.7 Import cap: an oversized artifact stores a truncation statement in the body,
      and that statement appears in the TUI view, the web payload, `_format_gap`, and
      `build_messages`.
- [x] 7.8 Round trip: a conversation containing an artifact message saves and reloads
      with provenance intact.
- [x] 7.9 `build_prompt` gap replay presents the artifact as an import, not as user text.
- [x] 7.10 `build_messages` maps the artifact to `role="user"` with framing intact.
- [x] 7.11 Command registration: `/artifact` appears in help and completion with no
      controller-side name comparison anywhere in the tree.
- [x] 7.12 `/artifact` during busy state reports work in progress and imports nothing.
- [x] 7.13 Interrupted import leaves the conversation unchanged.
- [x] 7.14 `tests/run_all.py` passes; record before/after test counts in the change.

## 8. Result

- Full suite: `python3 tests/run_all.py` → **1160 tests, OK (skipped=1)**, up from 1130
  before this change (30 added in `tests/test_artifacts.py`).
- End-to-end verified against the one artifact actually landed on this machine
  (`c00b1a4e`, 31,207 bytes of HTML → 3,241 characters of text): listing, import by
  URL, provenance, untrusted boundary in both `build_messages` and `_format_gap`, and
  no runtime-script leakage.
