## ADDED Requirements

### Requirement: Mask-directed image artifact evidence
The `generate_image` tool SHALL advertise an optional attached-image mask selector, route a valid selector through a Qwen masked-edit job recorded as mode `fill`, and satisfy the image effect only from that job's verified final artifact.

#### Scenario: Masked tool call succeeds
- **WHEN** Qwen calls `generate_image` with a valid `mask_image_index` and the Qwen masked-edit job succeeds with an existing file
- **THEN** the tool emits that final image, records artifact evidence, and identifies the operation as masked editing

#### Scenario: Preview exists but masked edit fails
- **WHEN** a masked-edit job publishes one or more previews and later fails or is cancelled
- **THEN** previews remain observational only and the image completion effect is unmet

#### Scenario: No mask selector is provided
- **WHEN** an image tool call has attached images but no `mask_image_index`
- **THEN** existing Qwen whole-image edit selection remains unchanged

#### Scenario: Pure image task can proceed without capability confirmation
- **WHEN** the image-only tool pack is selected and Qwen has enough prompt and attachment information to generate or edit
- **THEN** the pack omits `ask_user`, describes Qwen edit and masked edit as available capabilities, and directs the model to execute instead of claiming it can only redraw
