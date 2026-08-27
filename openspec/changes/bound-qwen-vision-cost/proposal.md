## Why

Local vision works — `mlx_vlm` loads the vision tower, path-passing beats base64, and a request that carries images gets an exact image-aware token preflight. What is missing is cost control, and on a 27B model running on one Mac, cost is latency the user watches.

Three gaps compound. First, images are sent at their original resolution: nothing in the tree resizes or caps them, so a 4032×3024 phone photo or a Retina screenshot pays full vision-tower prefill on every request that carries it. Second, a follow-up message re-attaches the most recent image (deliberately, so a "continue" does not blind the model), which means the same expensive prefill is paid again for every follow-up, even when the follow-up only needs what the model already concluded. Third, the conversation-level budget cannot see images at all: `/context` and auto-compaction count text only, so the number the user reads and the number the request actually costs disagree, and `TokenCount.includes_images` has never been assigned.

The reference material's second motivation for compression applies exactly here: turn something that must be recomputed every round into something that can be retrieved.

## What Changes

- Downscale images to a configured maximum edge before sending, cache the downscaled copy, and say so in the activity line; keep an explicit way to send the original when detail matters.
- Record a bounded, structured vision digest the first time an image is examined, and prefer that digest over re-attaching the image on follow-ups, while keeping a deterministic path back to the real image.
- Make the conversation budget image-aware: assign `includes_images`, show images in `/context`, and let auto-compaction use the observed image-aware count instead of a text-only recount.
- Promote the existing Chinese vision design notes into a first-class capability spec so the behaviour is testable rather than only documented.

## Capabilities

### New Capabilities

- `qwen-vision`: Local multimodal request construction — image discovery, bounded preprocessing, follow-up image continuity, vision digests, and honest reporting when the active inference backend cannot see images.

### Modified Capabilities

- `qwen-token-accounting`: Add image-aware conversation budgeting so stored-conversation counts and auto-compaction agree with the image-aware request preflight.

## Impact

- Code: `ccb/chat/backends.py` (`find_message_images`, request assembly, preflight reporting), a new bounded preprocessing helper, `ccb/chat/tokens.py` (`conversation_messages`, `count_conversation`, `TokenCount`), `ccb/chat/compact.py` (`auto_compact_state`), and the activity/status surfaces that explain what was sent.
- Storage: downscaled copies and vision digests live beside the conversation's image directory and are bounded and prunable; originals are never modified.
- Configuration: maximum image edge, digest reuse toggle, and an explicit override to send an original. Defaults preserve today's answers while cutting prefill.
- Dependencies: none added. Resizing uses the macOS built-in `sips` (measured: 3000x2000 to 1536x1024 in 0.065s), falls back to the Pillow subprocess already used for masked editing, and finally sends the original unchanged with an explicit activity line.
