## Context

`qwen_server` chooses between two local inference backends. `mlx_lm` drops the vision tower at load time; `mlx_vlm` keeps it and accepts a local path in `image_url`. ccb finds image paths by scanning message text (Chinese sentences have no spaces, so tokenising fails), attaches at most four per message, re-attaches the most recent image when a follow-up carries none, and refuses to send images at all under `mlx_lm` while saying why.

That behaviour is correct and hard-won. What it does not do is bound the cost. Every attached image is the file the user pointed at, at whatever resolution the camera or screenshot produced, and the re-attachment rule means a three-message follow-up conversation pays that prefill three times. Vision prefill on a 27B model is the difference between an answer that feels immediate and one the user assumes has hung — the same perception problem the `/health` handshake bug produced, from a different cause.

The accounting halves also disagree. A request carrying images gets an exact image-aware preflight from `/v1/responses/input_tokens`, and the activity line reports it. The conversation-level number behind `/context` and auto-compaction is computed from stored text only, so it is systematically lower than what the request costs, with no marker saying so.

## Goals / Non-Goals

**Goals:**

- Bound what a single image costs before it reaches the vision tower, with a configurable ceiling and a visible statement of what was done.
- Stop paying full image prefill for follow-ups that only need what was already concluded, without blinding the model.
- Make the conversation budget agree with the request preflight, or say plainly that it cannot.
- Keep a deterministic path back to the original image whenever detail actually matters.

**Non-Goals:**

- Cropping, tiling, region-of-interest selection, or any content-aware preprocessing. Only a uniform maximum edge.
- Replacing the vision model's own patch/tiling logic; the backend still decides how a bounded image becomes tokens.
- Digests for video, or persistence of digests across conversations.
- Changing `mlx_lm` behaviour. It still refuses images and explains why.

## Decisions

### Downscale with `sips`, fall back to the Pillow subprocess, never to silence

The controller process keeps its no-third-party-dependency rule, so resizing shells out to the macOS built-in `sips -Z <max-edge>`, measured at 0.065s for 3000x2000 to 1536x1024. If `sips` is missing or fails, ccb reuses the Pillow subprocess pattern already used for masked editing. If both fail, the original is sent and the activity line says the image was sent at full size.

Images at or under the ceiling are passed through untouched, so the common case of a small screenshot costs nothing. Downscaled copies are content-addressed by source path, mtime, and target edge, and stored beside the conversation's images, so a repeated question about the same file reuses the copy.

The default ceiling is a long edge of 1536, and the cost it removes is arithmetic rather than guesswork. Qwen3.8-27B declares `patch_size=16`, `merge_size=2` and `max_pixels=16,777,216`, so a visual token covers a 32x32 block and the automatic cap almost never fires. Running the model's own `smart_resize` (transformers, no weights loaded) gives:

| source | original | visual tokens | at 1536 | saved |
|---|---|---|---|---|
| phone photo | 4032x3024 | 11,844 | 1,728 | 85.4% |
| retina full screen | 2880x1800 | 5,040 | 1,440 | 71.4% |
| ordinary screenshot | 1920x1080 | 2,040 | 1,296 | 36.5% |
| small screenshot | 1280x800 | 1,000 | 1,000 | 0% (passes through) |

A phone photo therefore costs about 11.8k tokens of vision prefill today, and every follow-up that re-attaches it pays that again. 1536 keeps UI text and document headings readable at typical screenshot densities while removing most of that cost, and small images are untouched. The user can raise it, lower it, or bypass it per message.

### A vision digest is written once and reused deliberately

The first time an image is examined in a conversation, ccb asks the same model, in the same turn, for a bounded structured digest: subject, any text visible in the image, layout, colours, and anything relevant to the question that was asked. That digest is stored with the image reference.

On a follow-up that carries no new image, ccb attaches the digest as text instead of re-attaching the image, and states in the activity line that it is working from the recorded description. The image is re-attached — not the digest — when the user references the image again explicitly, when the follow-up asks about a dimension the digest does not cover, or when the user forces it. This is the lossy-projection rule the status-bar work already learned: a projection is only safe while the question stays inside the dimensions it captured, so the escape hatch must stay open and visible.

Reusing a digest without saying so would be the worst outcome, because the user would not know why an answer became less specific. Every reuse is announced.

### Conversation budgeting reports images or admits it cannot

`conversation_messages()` currently drops non-text content on the floor. It will instead carry an image marker per attachment, `TokenCount.includes_images` will finally be assigned, and `/context` will show the image count alongside the text count.

For the number itself, the authority is the observed image-aware count: the last preflight or server usage for a request that carried those images. Auto-compaction uses that observed value plus text added since, rather than recomputing a text-only total that is known to be wrong. Before any image-aware observation exists, the count is labelled as text-only with the image count shown separately, following the existing honest-fallback rule.

## Risks / Trade-offs

- **Downscaling can lose detail the user needed.** Mitigated by a conservative default, per-message override, and an activity line that always states the resolution sent.
- **A digest can be wrong or incomplete**, and a follow-up answered from a bad digest is worse than a slow correct answer. Mitigated by announcing every reuse, keeping re-attachment triggers, and never using a digest for the turn that created it.
- **Extra storage** for downscaled copies and digests. Bounded per conversation and prunable with existing image cleanup.
- **The digest costs one extra generation** on the first image. It is paid once and repaid on the first follow-up.

## Migration Plan

No migration. Existing conversations have no digests and no cached copies; both are created on next use. Configuration defaults preserve current answers while reducing prefill. Turning both features off restores today's exact behaviour.

## Open Questions

- Should the ceiling differ for screenshots versus photographs? Deferred: a uniform ceiling is predictable, and detection would be guesswork.
- Should a digest be reused across conversations for the same file hash? Deferred: cross-conversation reuse needs an invalidation story the current image store does not have.
