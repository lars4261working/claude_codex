## ADDED Requirements

### Requirement: Image-aware conversation budgeting
Stored-conversation accounting MUST account for attached images rather than silently dropping them, and compaction decisions MUST NOT be driven by a total that is known to exclude image cost. When no image-aware observation is available, the reported count MUST be labelled text-only and the image count shown separately.

#### Scenario: Conversation with attached images
- **WHEN** context usage is reported for a conversation whose messages carry images
- **THEN** the result marks that images are included or excluded and shows how many images are involved

#### Scenario: Auto-compaction threshold with images present
- **WHEN** an image-aware request count or server usage has been observed for the current conversation
- **THEN** the compaction decision uses that observed value plus subsequently added text, instead of recomputing a text-only total

#### Scenario: No image-aware observation yet
- **WHEN** images are attached but no image-aware count has been observed
- **THEN** the reported number is explicitly labelled as text-only with the image count beside it, and is not presented as a complete request count
