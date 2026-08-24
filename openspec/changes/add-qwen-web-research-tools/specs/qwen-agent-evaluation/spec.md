## ADDED Requirements

### Requirement: Web research evaluation evidence
The regression evaluator SHALL expose required/satisfied Web source and download effects, number of successfully read sources, and number of persisted downloads using stable machine-readable metrics.

#### Scenario: Source-backed result
- **WHEN** a scripted scenario searches, reads one page, and answers
- **THEN** completion is true, `web_source` is satisfied, and the read-source count is one

#### Scenario: False current-information answer
- **WHEN** a scripted model claims to have checked current information without reading a page
- **THEN** false-success detection is recorded and task completion remains false

#### Scenario: Offline deterministic regression
- **WHEN** the normal automated suite exercises Web research behavior
- **THEN** all HTTP and DNS behavior comes from fake transports or fixtures and no real network request occurs
