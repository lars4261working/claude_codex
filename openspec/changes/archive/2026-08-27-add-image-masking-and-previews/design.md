## Context

`ccb.imagegen` currently wraps synchronous mflux Qwen generate/edit CLIs, while `ccb.imagejobs` adds a process-local single-worker queue and publishes numeric progress to Qwen, TUI and Web consumers. The installed mflux 0.19 Qwen edit CLI does not expose a mask argument, but its MLX implementation exposes the source VAE latents, scheduler sigmas and denoising loop needed for the same per-step latent blending used by pipeline-side Qwen inpainting. A repo-owned runner can therefore reuse the configured Qwen Image Edit / Lightning weights without modifying site-packages or downloading another model.

The image manager is intentionally model-agnostic and its snapshots are shared across Python callbacks and JSON/SSE. Web image delivery is restricted to the conversation image store; arbitrary local runner paths must not be sent to browsers. Tests must remain deterministic and cannot download or execute the 30+ GB model.

## Goals / Non-Goals

**Goals:**

- Route source + binary mask + prompt through Qwen Image Edit with the mask applied inside every denoising step.
- Make generate, edit and fill jobs publish monotonic latest-preview metadata without weakening FIFO, cancellation or final artifact verification.
- Display previews in Qwen activity, TUI job output and Web job cards through safe served paths.
- Keep all runner and lifecycle behavior testable with fake subprocesses/files.

**Non-Goals:**

- Pretending a composited whole-image edit is native inpainting.
- Resumable denoising after process restart.
- Downloading, invoking or automatically selecting FLUX.1-Fill in this phase.
- Building a full browser paint-canvas editor in this first change; Web accepts/observes jobs, while masks enter through attached images or explicit TUI paths.

## Decisions

### Use a repo-owned Qwen masked-edit runner and retain the fill job mode

Keep `imagegen.fill()` and the persisted `fill` job mode as operation-level compatibility names, but replace `mflux-generate-fill` with a repo-owned runner executed by the configured image virtualenv. The runner subclasses/reuses mflux Qwen Image Edit, encodes the source once, and after every scheduler step blends generated latents in white cells with source latents noised to the next scheduler sigma in black cells. A fill request requires exactly one source image and one mask, validates readable regular files and matching raster dimensions, and normalizes the mask to a deterministic black/white PNG. White means regenerate and black means preserve. Working copies are padded only on the right/bottom to multiples of 16 and the final preservation composite is cropped back to the exact original dimensions; user pixels are never resized.

The masked path uses the same configured Qwen edit model, LoRA, steps and guidance as ordinary edits. It never invokes FLUX, and it fails with an actionable Qwen masked-runner error rather than falling back to text-to-image. Whole-image Qwen edit followed only by output compositing remains rejected because denoising would never receive the mask.

### Select attached masks by index at the Qwen tool boundary

Extend `generate_image` with optional `mask_image_index`, a one-based index into images attached to the current user message. When present, that image is the mask and the first other attached image is the source. This keeps the model from inventing arbitrary filesystem paths and works with the existing attachment extraction. The TUI adds an explicit `/inpaint <source> <mask> -- <prompt>` path-oriented command for local use.

Alternative considered: accept an unrestricted `mask_path` from model arguments. Rejected because attachment identity is clearer and avoids expanding the agent's filesystem authority.

### Keep progress callable compatibility and add a preview channel

Replace the manager's bare progress closure with a callable reporter object. Existing runners still call it as `(step, total, elapsed)`; image runners additionally receive `reporter.preview(path, step, total, elapsed)`. The manager validates that a preview is an existing regular PNG and monotonically advances `preview_step`/`preview_seq`. Preview callback failures are observer failures and cannot fail inference.

Alternative considered: add a third positional callback to every `ImageRunner`. Rejected because it needlessly breaks all existing runner closures and fixtures.

### Treat mflux step files as untrusted intermediate artifacts

When preview is enabled, each invocation gets a unique preview directory and receives `--stepwise-image-output-dir`. The runner polls only filenames matching mflux's `seed_<n>_step<n>of<n>.png`, accepts only complete PNG files, and publishes a new step once. Composite files are ignored. Preview discovery never substitutes for numeric stdout progress and never determines final success.

### Serve Web previews by opaque job identity

Internal snapshots may carry an absolute `preview_path` for TUI use, but `as_dict()` exposes only availability, step, total and monotonically increasing revision. Web retrieves the exact current artifact through `/api/image/jobs/<opaque-id>/preview?v=<revision>`; the server verifies job ownership and revision and accepts no path parameter. The response is fixed `image/png` with `no-store` and `nosniff`, so local paths never cross JSON/SSE and browser caches cannot show an older step.

### Make preview generation opt-in

`image_preview_enabled` is initially opt-in. mflux 0.19 performs a full-resolution VAE decode and rebuilds a growing composite at each step, so enabling it without a measured gate could severely regress 20–30 step work. The implementation and UI are complete behind the flag; an on/off real-model benchmark is required before changing the default.

## Risks / Trade-offs

- [mflux upgrades can change private Qwen loop internals] → keep the bridge small, pin its expected imports with zero-model tests, and fail capability preflight rather than selecting another model.
- [Stepwise decoding can materially increase runtime] → keep it opt-in until a real-model benchmark, retain FIFO/concurrency=1, and publish only the latest verified step.
- [A preview may be observed while still being written] → require the exact mflux filename and a complete PNG end marker before publication.
- [Preview paths could expose local files over Web] → expose only opaque owned job/revision URLs and remove the absolute field from JSON/SSE.
- [Masks with wrong dimensions edit the wrong area] → reject source/mask mismatch before starting the expensive runner; normalize color mode, pad working copies to mflux's 16-pixel boundary, and crop the result without resizing source pixels.
- [Terminal history can retain stale preview paths] → Web retains its bounded, stable preview copy alongside bounded job history; missing internal files are rendered as no preview.

## Migration Plan

1. Add masked-edit/preview settings with backwards-compatible defaults and stop advertising legacy FLUX-only settings.
2. Extend imagegen and imagejobs with zero-model unit tests before wiring consumers.
3. Wire Qwen/TUI/Web consumers and add API/DOM regressions.
4. Update usage/architecture documentation and run focused, full pytest, and strict OpenSpec validation.
5. Rollback is code/config-only: disable `image_preview_enabled` or revert the Qwen bridge; existing final outputs, `fill` job records and conversations remain valid.

## Open Questions

- A browser mask-painting canvas is a natural next step but is intentionally separated from the runner/lifecycle foundation in this change.
- Real-model latency, mask-boundary quality and Lightning compatibility are verified against the already cached Qwen Image Edit weights; automated regressions remain zero-model.
