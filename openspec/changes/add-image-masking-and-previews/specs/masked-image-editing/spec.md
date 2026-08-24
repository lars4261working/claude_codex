## ADDED Requirements

### Requirement: Native mask-conditioned fill
The system SHALL execute a masked edit through a runner whose denoising inputs include the source image and binary mask, and MUST NOT label whole-image edit plus output compositing as masked inpainting.

#### Scenario: Valid masked edit
- **WHEN** one source image, one matching-dimension mask, and a non-empty prompt are submitted
- **THEN** the system invokes the FLUX.1-Fill runner with both inputs and records the job as mode `fill`

#### Scenario: Fill runner is unavailable
- **WHEN** a masked edit is requested but `mflux-generate-fill` is not installed
- **THEN** the request fails with an actionable missing-capability error and does not fall back to generate or whole-image Qwen edit

### Requirement: Deterministic mask validation
The system SHALL validate source and mask before starting inference, SHALL preserve their common pixel dimensions, and SHALL normalize the mask to binary semantics where white pixels are regenerated and black pixels are preserved.

#### Scenario: Mask dimensions differ
- **WHEN** the source and mask pixel dimensions do not match
- **THEN** the request fails before a subprocess starts and reports both dimensions

#### Scenario: Color mask is supplied
- **WHEN** a readable RGB or RGBA mask matches the source dimensions
- **THEN** the system converts it to a binary grayscale working mask without modifying the user's original file

#### Scenario: Mask has no selected pixels
- **WHEN** normalization produces an all-black mask
- **THEN** the system rejects the request because there is no area to regenerate

#### Scenario: Source dimensions are not multiples of 16
- **WHEN** a matching source and mask use dimensions that FLUX Fill would round down
- **THEN** the system pads working copies without resizing source pixels and crops the final preserved composite back to the exact original dimensions

### Requirement: Attached-image mask selection
The Qwen image tool SHALL select a mask only by an explicit one-based attachment index and SHALL use a different attached image as the fill source.

#### Scenario: Two attached images identify a mask
- **WHEN** `mask_image_index` identifies the second of two attached images
- **THEN** the second image is used as the mask and the first image is used as the source

#### Scenario: Invalid attachment selection
- **WHEN** the mask index is missing from the attachment list or leaves no distinct source image
- **THEN** the tool fails before job submission with a corrective message
