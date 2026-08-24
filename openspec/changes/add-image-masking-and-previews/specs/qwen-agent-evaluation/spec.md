## ADDED Requirements

### Requirement: Deterministic masked-edit and preview regressions
The project SHALL test Qwen masked-edit command construction, mask validation, preview discovery/publication, safe Web rendering, cancellation, no-FLUX routing, and completion evidence without downloading or executing a real image model.

#### Scenario: Offline Qwen masked-edit fixture
- **WHEN** automated tests exercise a masked edit
- **THEN** temporary raster fixtures and a fake subprocess prove exact Qwen model/LoRA/source/mask arguments, validation failures, no FLUX command, and final artifact gating

#### Scenario: Offline preview fixture
- **WHEN** fake step files appear during a scripted image job
- **THEN** tests prove only complete monotonic previews are published and that preview presence cannot turn a failed job into success

#### Scenario: Frontend preview fixture
- **WHEN** API and DOM tests receive preview snapshots
- **THEN** tests prove absolute paths are removed, served paths are cache-busted, and generate/edit/fill cards update without unsafe HTML
