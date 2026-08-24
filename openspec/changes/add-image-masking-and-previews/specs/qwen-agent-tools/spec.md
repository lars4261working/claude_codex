## ADDED Requirements

### Requirement: Mask-directed image artifact evidence
The `generate_image` tool SHALL advertise an optional attached-image mask selector, route a valid selector through a fill job, and satisfy the image effect only from that fill job's verified final artifact.

#### Scenario: Masked tool call succeeds
- **WHEN** Qwen calls `generate_image` with a valid `mask_image_index` and the fill job succeeds with an existing file
- **THEN** the tool emits that final image, records artifact evidence, and identifies the operation as masked editing

#### Scenario: Preview exists but fill fails
- **WHEN** a fill job publishes one or more previews and later fails or is cancelled
- **THEN** previews remain observational only and the image completion effect is unmet

#### Scenario: No mask selector is provided
- **WHEN** an image tool call has attached images but no `mask_image_index`
- **THEN** existing Qwen whole-image edit selection remains unchanged
