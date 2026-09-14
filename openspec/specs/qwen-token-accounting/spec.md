# qwen-token-accounting Specification

## Purpose
Define exact Qwen request accounting with the configured tokenizer, image-aware
preflight where available, honest fallback, and safe cache invalidation.
## Requirements
### Requirement: Configured Qwen tokenizer counting
The system SHALL count text messages, role framing, generation framing, chat-template options, and exposed tool schemas with the tokenizer and chat template stored with the configured Qwen model.

#### Scenario: Text conversation count
- **WHEN** a valid local Qwen model and tokenizer Python are configured
- **THEN** context reporting uses the tokenizer's `input_ids` length and labels the count as exact for its stated conversation or request scope

#### Scenario: Tool schema count
- **WHEN** a Qwen request exposes static or discovered tools
- **THEN** exact request accounting includes the exact serialized tool definitions passed through the model chat template

#### Scenario: Tokenizer helper reuse
- **WHEN** multiple counts use the same Python executable and model path
- **THEN** the tokenizer remains in one bounded helper process rather than being loaded for each UI refresh

### Requirement: Vision-aware request accounting
The system SHALL use the local MLX-VLM input-token endpoint for a complete request containing images so image preprocessing tokens are included.

#### Scenario: Request with a local image
- **WHEN** the active MLX-VLM endpoint supports input-token counting and the request includes an image
- **THEN** ccb reports the endpoint's token count as an exact image-aware complete-request count

#### Scenario: Completed inference
- **WHEN** MLX returns prompt-token usage for generation
- **THEN** ccb records that observed server usage as authoritative and distinguishes it from a preflight or stored-conversation count

### Requirement: Honest fallback and failure isolation
The system MUST NOT label an estimate as exact and MUST NOT fail an otherwise valid chat turn solely because token preflight is unavailable.

#### Scenario: Missing tokenizer environment
- **WHEN** the configured tokenizer executable or model files cannot be used
- **THEN** context reporting shows a labelled estimate and a concise availability reason

#### Scenario: Unsupported input-token endpoint
- **WHEN** the local inference server does not provide image-aware counting
- **THEN** ccb reports image tokens as unavailable or uses later observed server usage, without presenting a text-only count as image-aware

### Requirement: Count cache invalidation
The system SHALL cache exact conversation counts by tokenizer identity and normalized message content and SHALL invalidate them when either changes.

#### Scenario: Conversation changes
- **WHEN** a message is added, removed, compacted, or edited
- **THEN** the next context report obtains a new exact count

#### Scenario: Model changes
- **WHEN** `qwen_model_path` or tokenizer Python changes
- **THEN** no count from the previous tokenizer identity is reused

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

