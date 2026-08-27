## Context

Three budgets guard Qwen context. The turn budget triggers in-turn microcompaction, which clears older tool results after distilling them into a note. The history budget drops the oldest messages and states how many were dropped. Auto-compaction summarises the conversation and replaces the summarised messages with a `summary` role, keeping a full archive on disk.

The mechanisms are sound; the units are not comparable. Two are counted in characters with a fixed 1.6 characters-per-token assumption, and one is counted with the model's own tokenizer. The ratio is a poor constant for this workload: Traditional Chinese prose, English identifiers, and dense source code sit far apart, and the codebase already knows this — `tokens.py` carries a `calibrate()` function that improves the ratio from observed server usage, but only the estimate path uses it.

Tool output is the other half. `clip()` is deliberately visible: the model is told how much was dropped, because a silent truncation makes it believe it read everything. But the dropped middle is unrecoverable, so an audit that clips a large file and later needs the middle has to re-read it — if the model even realises it should.

## Goals / Non-Goals

**Goals:**

- One budget vocabulary: tokens when the tokenizer is available, characters as a labelled fallback, never two units silently mixed in one decision.
- Bounding tool output should cost retrieval, not information.
- Conversation summaries should keep what the unfinished work needs.
- The user can see which limit is nearest and how the number was obtained.

**Non-Goals:**

- Changing when compaction happens or how aggressive it is. This change makes the trigger honest, not different.
- Removing the character path. It stays as the fallback, because a missing tokenizer must never block a turn.
- Server-side context editing or API-level prefix removal.
- Cross-conversation retrieval of persisted tool output.

## Decisions

### Tool output is persisted, previewed, and retrievable

When a tool result exceeds its inline bound, the full text is written to a per-turn file under the conversation's working directory, and the model receives the existing head/tail preview with the omission marker plus the file path and a one-line instruction that the full content can be read from it.

The path is inside the workspace and readable with the ordinary file tool, so no new tool, permission, or schema is needed — which matters because the tool set is deliberately small and byte-stable. Files are pruned with their conversation.

This changes clipping from a lossy projection into an index, which is the same move the reference material's first compaction layer makes, and it composes with the in-turn note pass: the note remains the fast path, and the file is the escape hatch when the note turns out to have dropped the needed line.

### Budgets count tokens through one entry point

Turn and history budgets call the same counting entry point that the status and compaction paths already use. It returns a count plus provenance: exact or estimated, and at what scope. Callers branch on the value, never on how it was obtained, and the fallback ratio keeps being improved by `calibrate()` from observed usage.

Existing character-denominated configuration keys keep working and are reinterpreted as fallback bounds. New token-denominated keys, when set, take precedence. This avoids a config migration and keeps a machine with no tokenizer environment on exactly today's behaviour.

The claim that history summarisation is unnecessary becomes measurable rather than assumed: with token counts in hand, the history limit can be compared against the model's real window, and the decision revisited with numbers.

### Summarisation is told what the work is

`build_prompt()` in the conversation compaction path gains the current unfinished todo items and the active goal, from the same structures the status projection already maintains. The summariser is instructed to preserve what those items depend on.

This mirrors the in-turn note pass, which already passes the question being answered, and it costs nothing: the data is on hand and the prompt grows by a few lines. When there is no todo state, the prompt is unchanged from today.

### One budget report

`/context` reports the nearest limit of the three, its unit, and whether the count was exact. Today a user reading a percentage cannot tell which limit it refers to or how it was derived, which makes an early or late compaction impossible to diagnose.

## Risks / Trade-offs

- **Exact counting costs a helper round trip.** Already mitigated by the existing persistent helper and result cache; the fallback path stays available and labelled.
- **Persisted tool output uses disk** on audit-heavy turns. Bounded per turn and pruned with the conversation.
- **The model may ignore the retrieval hint** and answer from the preview. Acceptable: that is exactly today's behaviour, so the change cannot regress it.
- **Token counts may shift compaction timing** on existing conversations, most likely earlier for CJK-heavy histories that were being under-counted. That is the correction, but it should be announced in the activity line the first time it happens.

## Migration Plan

No data migration. Character keys keep working as fallbacks; token keys are optional. Persisted tool output appears from the next oversized result onward. A machine without the tokenizer environment behaves exactly as today, with counts labelled as estimates.

## Open Questions

- Should the history limit be expressed as a fraction of the model's real context window rather than an absolute number, now that the window is knowable? Likely yes, but it should follow one release of measurement.
- Should persisted tool output also be offered to the in-turn note pass as source material when a note is judged insufficient? Deferred until the retrieval path has real usage data.
