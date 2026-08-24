## 1. Image Runner Foundation

- [x] 1.1 Add fill/preview configuration defaults, fill runner discovery, and exact FLUX.1-Fill command construction.
- [x] 1.2 Implement source/mask raster validation and non-destructive binary mask normalization.
- [x] 1.3 Add unique stepwise output directories, complete-PNG preview discovery, and preview callbacks to generate/edit/fill execution.
- [x] 1.4 Add focused zero-model imagegen tests for command arguments, validation, preview monotonicity, cancellation, and failure isolation.

## 2. Image Job Lifecycle

- [x] 2.1 Extend image jobs with `fill` mode and a callable progress reporter that exposes a compatible preview channel.
- [x] 2.2 Add immutable preview fields and monotonic validation without allowing previews to satisfy final success.
- [x] 2.3 Add manager regression tests for preview updates, malformed/late callbacks, FIFO fill execution, and terminal immutability.

## 3. Qwen Agent Integration

- [x] 3.1 Extend the `generate_image` schema and ToolContext bridge with one-based `mask_image_index` selection.
- [x] 3.2 Route valid masked attachment requests through fill jobs and keep unmasked attachment behavior on Qwen edit.
- [x] 3.3 Add agent-loop/tool evidence tests for masked success, invalid selection, preview-only failure, and schema availability.

## 4. TUI and Web Experience

- [x] 4.1 Add `/inpaint <source> <mask> -- <prompt>` parsing, fill submission, cancellation/finalization, and preview-aware `/jobs` output.
- [x] 4.2 Serve verified previews by owned opaque job/revision and strip absolute paths from API/SSE snapshots.
- [x] 4.3 Render cache-busted stepwise previews in Web job cards for generate/edit/fill and preserve existing safe DOM/origin behavior.
- [x] 4.4 Add controller, server API, and frontend DOM regressions for inpaint and previews.

## 5. Documentation and Verification

- [x] 5.1 Update architecture, usage, help/config text, and measured limitations for native fill and stepwise preview overhead.
- [x] 5.2 Run focused image suites, the full test suite, and `openspec validate add-image-masking-and-previews --strict`; resolve every failure.
- [x] 5.3 Review git diff/status, confirm no generated previews/models or unrelated user files are included, and commit the completed change locally.

## 6. Qwen-first Masked Editing Correction

- [x] 6.1 Revise proposal, design and delta specs so masked jobs use Qwen per-step latent blending and never require, download or invoke FLUX.1-Fill.
- [x] 6.2 Add a repo-owned Qwen masked-edit runner and route `imagegen.fill()` through the configured Qwen Edit model/Lightning settings with an exact black-pixel preservation fence.
- [x] 6.3 Update Qwen preflight, agent/TUI messaging and model evidence so mask requests are treated as supported edits and missing capability errors name the Qwen bridge rather than FLUX.
- [x] 6.4 Replace FLUX-specific unit/integration expectations with Qwen masked-runner, stepwise preview, cancellation and no-FLUX regressions.
- [x] 6.5 Run a real cached-weight masked edit, record its output/latency and visually verify that the requested region changes while the final black-mask region remains byte-for-byte preserved.
- [x] 6.6 Update public documentation/configuration, run focused and full tests plus strict OpenSpec validation, review the diff and commit the correction.
