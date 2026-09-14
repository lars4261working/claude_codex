# qwen-vision Specification

## Purpose
TBD - created by archiving change bound-qwen-vision-cost. Update Purpose after archive.
## Requirements
### Requirement: Backend-honest image handling
The system MUST send images only to an inference backend that loads the vision tower, and MUST state plainly when the active backend cannot see images instead of sending a request the model can only answer from filenames.

#### Scenario: Vision-capable backend
- **WHEN** the configured backend loads the vision tower and a message carries images
- **THEN** the images are attached to the request as local paths and the turn proceeds

#### Scenario: Text-only backend
- **WHEN** the configured backend does not load the vision tower and a message carries images
- **THEN** no image is sent and the activity line names the backend, the limitation, and the setting that fixes it

#### Scenario: Backend health is checked by contract
- **WHEN** the system waits for a local inference backend to become ready
- **THEN** readiness is decided by the parsed status field of the health response, accepting every documented ready value rather than one backend's literal string

### Requirement: Image discovery in unspaced text
The system SHALL find image references by scanning for paths that end in an image extension and stop at whitespace, quotes, or CJK punctuation, MUST require an existing file, and MUST bound how many images one message may carry.

#### Scenario: Path inside a Chinese sentence
- **WHEN** a message embeds an absolute image path with no surrounding spaces
- **THEN** the path is recognised without trailing punctuation and without tokenising the sentence

#### Scenario: Non-existent or bare filename
- **WHEN** the text mentions a filename with no directory separator, or a path that does not exist
- **THEN** it is not treated as an image to send

#### Scenario: System-printed image reference
- **WHEN** the user pastes back a reference the system itself printed for a generated image
- **THEN** it resolves against the conversation's image directory rather than being searched for as an ordinary path

### Requirement: Bounded image preprocessing
Before an image is sent, the system SHALL bound its longest edge to a configured maximum, MUST state in the activity line what was actually sent, and MUST NOT modify the user's original file. Preprocessing failure MUST degrade to sending the original with an explicit notice rather than failing the turn.

#### Scenario: Oversized image
- **WHEN** an attached image exceeds the configured maximum edge
- **THEN** a downscaled copy is sent, the original file is untouched, and the activity line reports the resolution sent

#### Scenario: Image already within the ceiling
- **WHEN** an attached image is at or below the maximum edge
- **THEN** it is sent unchanged with no preprocessing cost

#### Scenario: Repeated question about the same file
- **WHEN** the same source file and ceiling are used again
- **THEN** the cached downscaled copy is reused instead of resizing again

#### Scenario: No resizing tool available
- **WHEN** every configured resizing path fails
- **THEN** the original is sent and the activity line states that it was sent at full size

#### Scenario: User needs full detail
- **WHEN** the user explicitly asks for the original resolution
- **THEN** the original is sent for that message regardless of the ceiling

### Requirement: Follow-up image continuity
A follow-up that carries no new image MUST NOT silently lose the subject of the conversation. The system SHALL either re-attach the most recent image or supply its recorded description, and MUST say which one it did.

#### Scenario: Follow-up with no image and no digest
- **WHEN** the user follows up on an image-bearing turn and no description was recorded
- **THEN** the most recent image is re-attached and the activity line says the image is still in play

#### Scenario: Follow-up carries its own image
- **WHEN** the follow-up message contains image paths of its own
- **THEN** nothing is re-attached, because the user changed the subject

#### Scenario: Text-only backend follow-up
- **WHEN** the active backend cannot see images
- **THEN** nothing is re-attached, since it could only waste the request

### Requirement: Recorded vision digest
The system SHALL record a bounded structured description the first time an image is examined and MAY substitute it for re-attachment on later turns, but MUST announce every substitution and MUST retain a deterministic way to send the real image again.

#### Scenario: Digest is recorded
- **WHEN** an image is examined for the first time in a conversation
- **THEN** a bounded description covering subject, visible text, layout, and question-relevant detail is stored with the image reference

#### Scenario: Follow-up served from the digest
- **WHEN** a later turn needs the earlier image and a digest exists
- **THEN** the digest is supplied as text and the activity line states that the answer works from the recorded description

#### Scenario: Question exceeds what the digest covers
- **WHEN** the user asks about a detail the digest does not contain, or explicitly asks to look at the image again
- **THEN** the real image is re-attached for that turn

#### Scenario: Digest never replaces its own source turn
- **WHEN** the digest is produced during a turn that already carries the image
- **THEN** that turn still answers from the image itself

