## MODIFIED Requirements

### Requirement: Process-local persistence boundary
Image inference handles SHALL remain process-local, and shutdown SHALL cancel non-terminal jobs without claiming that denoising can resume after restart. A versioned unified Job journal SHALL retain only bounded diagnostic lifecycle metadata when enabled; retained records MUST NOT replay image inference, replace completion evidence, or imply that an unknown process has been cleaned up.

#### Scenario: Process shuts down
- **WHEN** queued or running jobs exist during clean shutdown
- **THEN** they are cancelled with bounded cleanup while already succeeded artifacts remain untouched

#### Scenario: Process restarts with diagnostic history
- **WHEN** the application opens diagnostic records from an earlier runtime with unfinished image work
- **THEN** it shows interrupted execution with unknown resource state and performs no inference until an explicit new submission

#### Scenario: Rollback to baseline
- **WHEN** the older application reads the same conversations after unified jobs are disabled
- **THEN** its process-local image manager and existing artifacts remain usable while the independent Job sidecar is ignored
