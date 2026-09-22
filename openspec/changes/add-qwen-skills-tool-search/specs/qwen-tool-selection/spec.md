## ADDED Requirements

### Requirement: Additional capability sources do not widen the turn
Skills, tool search, and any later capability source MUST leave the turn's authorized execution set determined solely by permission level, explicit allowlist, and runtime availability. Adding a source MAY change what the model reads or sees, and MUST NOT change what it may execute.

#### Scenario: Skills and search both enabled
- **WHEN** both skill loading and tool search are enabled for a turn
- **THEN** the set of executable tools is identical to the same turn with both disabled

#### Scenario: A source becomes unavailable mid-turn
- **WHEN** a capability source is revoked or fails after the turn started
- **THEN** the turn continues with the tools it already froze and reports the loss rather than re-deriving authority
