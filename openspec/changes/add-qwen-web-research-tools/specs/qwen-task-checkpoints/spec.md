## ADDED Requirements

### Requirement: Minimized Web task checkpoints
The checkpoint SHALL preserve Web source/download contract flags while excluding raw source URLs, search queries, retrieved bodies, response headers, and temporary download paths.

#### Scenario: Interrupted research task
- **WHEN** a Web research turn is interrupted after reading a page but before verified completion
- **THEN** the checkpoint retains the Web source obligation but omits the source event so continuation re-reads a source

#### Scenario: Interrupted completed download
- **WHEN** an atomically downloaded workspace file exists at interruption
- **THEN** checkpoint evidence may retain the local artifact path, byte count, digest, and success state without its origin URL

#### Scenario: Older checkpoint
- **WHEN** a version-1 checkpoint has no Web contract fields
- **THEN** it restores with Web source and download requirements disabled and preserves prior behavior
