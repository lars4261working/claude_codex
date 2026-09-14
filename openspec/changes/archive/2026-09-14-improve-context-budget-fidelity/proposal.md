## Why

ccb bounds context in three places with three different units and one lossy step that cannot be undone.

The turn-level budget (`qwen_context_chars`, 80,000 characters) and the history budget (`qwen_history_chars`, 240,000 characters) are counted in characters, while auto-compaction triggers on a token fraction computed with the real tokenizer. Characters were a deliberate conservative choice made before the tokenizer helper existed; now that exact counting is available and self-calibrating, the conservative estimate is the only thing standing between the user and a budget they can reason about. Worse, the decision not to summarise conversation history rests on "262K context is never the bottleneck", and that conclusion is only as good as the character estimate behind it.

The lossy step is tool output. `limits.clip()` keeps the first two thirds and the last third and states how much was dropped, which is honest but final: the omitted middle is gone, and neither the model nor the user can retrieve it. The reference material's production layering puts a different mechanism first — write large tool output to disk and give the model a preview — precisely so that bounding does not have to mean losing.

Finally, conversation summarisation is task-blind. The in-turn note pass already does the right thing by passing the question being answered into the compaction prompt; the conversation-level `/compact` does not, even though the todo list already records what the work is.

## What Changes

- Persist oversized tool output and return a preview plus a retrievable reference, so bounding stops being destructive.
- Count turn and history budgets in tokens with the existing tokenizer helper, keeping the character estimate as a labelled fallback so a missing tokenizer never blocks a turn.
- Feed the current unfinished work into conversation summarisation so the summary keeps what the next step needs.
- Report one coherent budget picture: which unit was used, whether it was exact, and which limit is closest.

## Capabilities

### New Capabilities

- `agent-context-budget`: One coherent, honestly-labelled context budget across turn, history, and compaction decisions, with task-aware summarisation.

### Modified Capabilities

- `qwen-agent-tools`: Oversized tool output is persisted and retrievable instead of irrecoverably clipped.

## Impact

- Code: `ccb/agent/limits.py` (`clip` call sites), `ccb/agent/tools.py` (output persistence and retrieval), `ccb/agent/loop.py` (turn budget), `ccb/chat/conversation.py` (history trimming), `ccb/chat/compact.py` (summarisation prompt and budget state), `ccb/chat/tokens.py` (shared counting entry point).
- Storage: bounded per-turn tool-output files under the conversation's working directory, pruned with the conversation.
- Configuration: existing character keys keep working and are reinterpreted as fallbacks; new token-denominated keys take precedence when the tokenizer is available.
- Risk surface: no new dependency, no change to what the model is allowed to do, and no change to the permission or path boundaries.
