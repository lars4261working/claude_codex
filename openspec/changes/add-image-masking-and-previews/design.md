## Context

`ccb.imagegen` currently wraps synchronous mflux Qwen generate/edit CLIs, while `ccb.imagejobs` adds a process-local single-worker queue and publishes numeric progress to Qwen, TUI and Web consumers. The installed mflux 0.19 exposes `--stepwise-image-output-dir` on all relevant CLIs, and includes a separate `mflux-generate-fill` backed by FLUX.1-Fill-dev. The Qwen edit CLI does not accept a mask, so whole-image Qwen edit plus post-compositing would not be true mask-conditioned inpainting.

The image manager is intentionally model-agnostic and its snapshots are shared across Python callbacks and JSON/SSE. Web image delivery is restricted to the conversation image store; arbitrary local runner paths must not be sent to browsers. Tests must remain deterministic and cannot download or execute the 30+ GB model.

## Goals / Non-Goals

**Goals:**

- Route source + binary mask + prompt through the native FLUX.1-Fill conditioning path.
- Make generate, edit and fill jobs publish monotonic latest-preview metadata without weakening FIFO, cancellation or final artifact verification.
- Display previews in Qwen activity, TUI job output and Web job cards through safe served paths.
- Keep all runner and lifecycle behavior testable with fake subprocesses/files.

**Non-Goals:**

- Adding mask conditioning to the current mflux Qwen-Image-Edit implementation.
- Pretending a composited whole-image edit is native inpainting.
- Resumable denoising after process restart.
- Shipping or automatically pre-downloading FLUX.1-Fill-dev weights.
- Building a full browser paint-canvas editor in this first change; Web accepts/observes jobs, while masks enter through attached images or explicit TUI paths.

## Decisions

### Use a dedicated fill runner and explicit fill mode

Add `imagegen.fill()` and `build_fill_command()` around `mflux-generate-fill`. A fill request requires exactly one source image and one mask, validates readable regular files and matching raster dimensions, and normalizes the mask to a deterministic black/white PNG. White means regenerate and black means preserve. Because mflux rounds dimensions down to multiples of 16, working copies are padded only on the right/bottom and the preservation composite is cropped back to the exact original dimensions; user pixels are never resized. The image job mode becomes `fill`; it never falls back to Qwen edit or generate when the runner/model is unavailable.

Alternative considered: run Qwen-Image-Edit on the whole source and composite only the masked pixels. Rejected because denoising never receives the mask and boundary/context behavior is materially different from true inpainting.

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

- [FLUX.1-Fill-dev requires a large first-use download and gated model access] → detect the runner up front, fail with an actionable model/download message, and never fall back to fake masking.
- [Stepwise decoding can materially increase runtime] → keep it opt-in until a real-model benchmark, retain FIFO/concurrency=1, and publish only the latest verified step.
- [A preview may be observed while still being written] → require the exact mflux filename and a complete PNG end marker before publication.
- [Preview paths could expose local files over Web] → expose only opaque owned job/revision URLs and remove the absolute field from JSON/SSE.
- [Masks with wrong dimensions edit the wrong area] → reject source/mask mismatch before starting the expensive runner; normalize color mode, pad working copies to mflux's 16-pixel boundary, and crop the result without resizing source pixels.
- [Terminal history can retain stale preview paths] → Web retains its bounded, stable preview copy alongside bounded job history; missing internal files are rendered as no preview.

## Migration Plan

1. Add fill/preview settings with backwards-compatible defaults.
2. Extend imagegen and imagejobs with zero-model unit tests before wiring consumers.
3. Wire Qwen/TUI/Web consumers and add API/DOM regressions.
4. Update usage/architecture documentation and run focused, full pytest, and strict OpenSpec validation.
5. Rollback is code/config-only: disable `image_preview_enabled` or revert the change; existing final outputs and conversations remain valid.

## Open Questions

- A browser mask-painting canvas is a natural next step but is intentionally separated from the runner/lifecycle foundation in this change.
- Real-model latency and quality baselines for FLUX Fill will be recorded after the model is present locally; automated correctness does not depend on that download.
