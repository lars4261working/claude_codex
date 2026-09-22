## ADDED Requirements

### Requirement: Search ranges only over what is already authorized
Tool search MUST draw its candidates only from the turn's already permission-filtered set, and MUST NOT surface, inject, or enable any capability outside it. The authorized execution set MUST remain frozen for the turn regardless of what the search returns.

#### Scenario: Search names a tool the permission level excludes
- **WHEN** a lower permission level has filtered a tool out of the turn
- **THEN** that tool is absent from the search results and remains unexecutable

#### Scenario: Model guesses a name it never saw
- **WHEN** the model calls a tool name that search never returned
- **THEN** execution is refused by the turn's allowlist exactly as it is today

### Requirement: Results are bounded summaries, not full schemas
Search results SHALL carry a bounded name, description, source, and schema summary per candidate, and the complete schema SHALL be supplied only after a candidate is selected. The number of results and the size of each entry MUST both be bounded.

#### Scenario: Many candidates match
- **WHEN** a query matches more tools than the result bound
- **THEN** a bounded set is returned and the omission is stated rather than silently truncated

#### Scenario: Candidate is selected
- **WHEN** the model selects a candidate from the results
- **THEN** that tool's complete schema becomes available to it while unselected candidates stay at summary level

#### Scenario: Nothing matches
- **WHEN** no candidate matches the query
- **THEN** an empty result is returned with the total number of authorized tools stated, so the model can fall back rather than assume it has no tools

### Requirement: Search is off by default until measured
Tool search MUST default to disabled, and the existing deterministic tool packs MUST remain the default selection path until a fixed benchmark shows search is not worse on tool-choice accuracy, completion, schema tokens, model rounds, and latency.

#### Scenario: Default configuration
- **WHEN** no search setting is configured
- **THEN** tool selection behaves exactly as the deterministic packs do today, byte for byte

#### Scenario: Explicit allowlist is configured
- **WHEN** the user has set an explicit tool allowlist
- **THEN** that allowlist is preserved exactly and search does not widen it
