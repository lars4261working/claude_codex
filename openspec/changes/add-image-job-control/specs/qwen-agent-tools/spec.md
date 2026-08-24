## ADDED Requirements

### Requirement: Job-backed image artifact evidence
Image tool evidence SHALL distinguish queued, running, failed, cancelled, and succeeded jobs, and only a succeeded job with an existing artifact SHALL satisfy the image effect.

#### Scenario: Pending job
- **WHEN** an image job is queued or running
- **THEN** no successful image event is recorded

#### Scenario: Cancelled or failed job
- **WHEN** an image job ends cancelled or failed
- **THEN** the tool journal records failure/stop context without an image artifact effect

#### Scenario: Succeeded artifact disappears
- **WHEN** a job reports succeeded but the output path no longer exists at verification
- **THEN** the image completion effect remains unmet
