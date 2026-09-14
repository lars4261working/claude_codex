## 1. Bounded Image Preprocessing

- [x] 1.1 Add a bounded resize helper: `sips -Z <edge>` first, the existing Pillow subprocess second, original-with-notice last; never mutate the source file.
- [x] 1.2 Add the configuration key for the maximum edge (default long edge 1536), validate its range, and document that it trades detail for prefill time.
- [x] 1.3 Content-address downscaled copies by source path, mtime, and target edge under the conversation image directory, and reuse them on repeat questions.
- [x] 1.4 Report the resolution actually sent in the activity line for every attached image, including the pass-through and fallback cases.
- [x] 1.5 Add a per-message override that sends originals, and surface it in the TUI command help.
- [x] 1.6 Add tests for oversized, at-ceiling, cache hit, resize-tool-missing, override, and unreadable-file paths, using generated fixtures rather than real photos.

## 2. Vision Digest

- [x] 2.1 Define the bounded digest record (subject, visible text, layout, colours, question-relevant detail) with a hard character cap and storage beside the image reference.
- [x] 2.2 Produce the digest during the first turn that examines an image, without letting that turn answer from the digest.
- [x] 2.3 On a follow-up with no new image, prefer the digest over re-attachment, and state in the activity line that the answer works from the recorded description.
- [x] 2.4 Re-attach the real image when the user references it explicitly, asks for a dimension the digest does not cover, or forces it; keep the existing re-attachment behaviour when no digest exists.
- [x] 2.5 Add a configuration toggle that disables digest reuse and restores today's re-attachment behaviour exactly.
- [x] 2.6 Add tests for digest creation, digest-served follow-up, explicit re-look, no-digest fallback, and the text-only backend path where neither applies.

## 3. Image-Aware Conversation Budgeting

- [x] 3.1 Carry an image marker through `conversation_messages()` instead of dropping non-text parts.
- [x] 3.2 Assign `TokenCount.includes_images` at every construction site and show the image count in `/context` and `/status`.
- [x] 3.3 Record the observed image-aware count from the request preflight or server usage on the conversation, and use it in `auto_compact_state()` with text added since.
- [x] 3.4 Label the count text-only, with the image count beside it, whenever no image-aware observation exists.
- [x] 3.5 Add tests for images-present labelling, observed-count reuse in the compaction decision, and the no-observation fallback label.

## 4. Capability Spec Promotion and Verification

- [x] 4.1 Reconcile `openspec/specs/qwen-vision.md` with the new capability spec: keep the Chinese reasoning and measurements, and cross-reference the requirement names so the two do not drift.
- [x] 4.2 Add the new cases to `docs/測試清單.md`, including a manual check that a real photo answers correctly at the default ceiling.
- [x] 4.3 Compute the token cost of the ceiling with the model's own `smart_resize` and `preprocessor_config.json` — no weights loaded. Result (2026-08-28): 4032x3024 costs 11,844 visual tokens and drops to 1,728 at a 1536 long edge (-85.4%); 2880x1800 drops 71.4%; 1920x1080 drops 36.5%; 1280x800 and smaller pass through untouched.
- [ ] 4.3b Record wall-clock time-to-first-token for one oversized image, ceiling off vs on, in `docs/benchmarks/` — **only worth doing while the server is already loaded for other work.** The token arithmetic above is the decision-grade evidence; this is confirmation, not a gate.
  未執行（2026-09-14）：本次沒有為了這條佐證載入 51 GB 權重。決策級證據是 4.3 的 token 算術，已完成。下次服務為了別的工作載入時再補。
- [x] 4.4 Check digest quality during ordinary use rather than as a separate benchmark: after the feature ships, the first few image follow-ups should be read for whether the recorded description actually carried the answer. Add it to the manual section of `docs/測試清單.md`. Loading 51 GB of weights purely to score a digest is not worth it — the failure mode is visible the first time a follow-up gets vaguer.
- [x] 4.5 Run `openspec validate bound-qwen-vision-cost --strict`, the focused tests, and the complete zero-model regression suite; record counts, skips, duration, and commit.
