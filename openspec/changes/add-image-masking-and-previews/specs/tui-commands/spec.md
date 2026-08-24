## ADDED Requirements

### Requirement: Masked inpainting command
The TUI SHALL provide `/inpaint <source> <mask> -- <prompt>` to submit a Qwen per-step mask-constrained edit (persisted as mode `fill`) and SHALL validate the two local paths before accepting expensive work.

#### Scenario: Valid inpaint command
- **WHEN** the user supplies an existing source, matching mask, separator, and prompt
- **THEN** the controller queues a mode `fill` job and reports its id through the existing job controls

#### Scenario: Invalid inpaint syntax
- **WHEN** a path, separator, or prompt is missing
- **THEN** the TUI reports the exact usage without submitting a job

### Requirement: Preview-aware job listing
The TUI job display SHALL include the latest preview step and path when a preview is available.

#### Scenario: List a job with preview
- **WHEN** `/jobs` lists a running or recent job whose snapshot has a preview
- **THEN** the output shows the preview step and a usable local path in addition to numeric progress
