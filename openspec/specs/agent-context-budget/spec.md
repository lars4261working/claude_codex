# agent-context-budget Specification

## Purpose
TBD - created by archiving change improve-context-budget-fidelity. Update Purpose after archive.
## Requirements
### Requirement: One budget vocabulary with stated provenance
Turn, history, and compaction budgets MUST be evaluated through one counting entry point that reports both the count and how it was obtained. When exact counting is unavailable the decision MAY use an estimate, but that estimate MUST be labelled wherever it is shown and MUST NOT be presented as an exact count.

#### Scenario: Tokenizer available
- **WHEN** the configured tokenizer environment can be used
- **THEN** turn, history, and compaction decisions all use exact token counts

#### Scenario: Tokenizer unavailable
- **WHEN** the tokenizer environment cannot be used
- **THEN** decisions fall back to the calibrated estimate, the turn still proceeds, and every displayed number is labelled as an estimate

#### Scenario: Nearest limit is reported
- **WHEN** the user asks for context usage
- **THEN** the report names which of the limits is nearest, in which unit, and whether the count was exact

#### Scenario: Existing character configuration
- **WHEN** only character-denominated limits are configured
- **THEN** they keep working as fallback bounds without a configuration migration

### Requirement: Bounding must not destroy retrievable material
A bounded projection of oversized material MUST retain a deterministic way to recover the omitted content within the same conversation, and MUST make that path visible to the model at the point of omission.

#### Scenario: Oversized material is bounded
- **WHEN** material is too large to be shown inline
- **THEN** the omission is stated, and the reference needed to retrieve the full content accompanies it

#### Scenario: Distilled note proves insufficient
- **WHEN** a distilled note omits a detail that is later required
- **THEN** the full material remains retrievable rather than requiring the work to be redone

#### Scenario: Retrieval path is unavailable
- **WHEN** persistence of the full material fails
- **THEN** the bounded projection is still returned with its omission marker, and the failure is reported rather than silently producing an unretrievable reference

### Requirement: Task-aware conversation summarisation
Conversation summarisation MUST be given the current goal and unfinished work, and MUST be instructed to preserve what that work depends on.

#### Scenario: Summarising with unfinished work
- **WHEN** a conversation is summarised while todo items remain unfinished
- **THEN** those items and the active goal are supplied to the summariser and preserved in the summary

#### Scenario: Summarising with no recorded work
- **WHEN** no todo state exists
- **THEN** the summarisation prompt is unchanged from its task-neutral form

#### Scenario: Summary replaces messages
- **WHEN** summarised messages are replaced
- **THEN** the summary remains a distinct labelled role, the original messages remain archived, and the replacement is recoverable

