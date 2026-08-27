## 1. Bounded Image Preprocessing

- [ ] 1.1 Add a bounded resize helper: `sips -Z <edge>` first, the existing Pillow subprocess second, original-with-notice last; never mutate the source file.
- [ ] 1.2 Add the configuration key for the maximum edge (default long edge 1536), validate its range, and document that it trades detail for prefill time.
- [ ] 1.3 Content-address downscaled copies by source path, mtime, and target edge under the conversation image directory, and reuse them on repeat questions.
- [ ] 1.4 Report the resolution actually sent in the activity line for every attached image, including the pass-through and fallback cases.
- [ ] 1.5 Add a per-message override that sends originals, and surface it in the TUI command help.
- [ ] 1.6 Add tests for oversized, at-ceiling, cache hit, resize-tool-missing, override, and unreadable-file paths, using generated fixtures rather than real photos.

## 2. Vision Digest

- [ ] 2.1 Define the bounded digest record (subject, visible text, layout, colours, question-relevant detail) with a hard character cap and storage beside the image reference.
- [ ] 2.2 Produce the digest during the first turn that examines an image, without letting that turn answer from the digest.
- [ ] 2.3 On a follow-up with no new image, prefer the digest over re-attachment, and state in the activity line that the answer works from the recorded description.
- [ ] 2.4 Re-attach the real image when the user references it explicitly, asks for a dimension the digest does not cover, or forces it; keep the existing re-attachment behaviour when no digest exists.
- [ ] 2.5 Add a configuration toggle that disables digest reuse and restores today's re-attachment behaviour exactly.
- [ ] 2.6 Add tests for digest creation, digest-served follow-up, explicit re-look, no-digest fallback, and the text-only backend path where neither applies.

## 3. Image-Aware Conversation Budgeting

- [ ] 3.1 Carry an image marker through `conversation_messages()` instead of dropping non-text parts.
- [ ] 3.2 Assign `TokenCount.includes_images` at every construction site and show the image count in `/context` and `/status`.
- [ ] 3.3 Record the observed image-aware count from the request preflight or server usage on the conversation, and use it in `auto_compact_state()` with text added since.
- [ ] 3.4 Label the count text-only, with the image count beside it, whenever no image-aware observation exists.
- [ ] 3.5 Add tests for images-present labelling, observed-count reuse in the compaction decision, and the no-observation fallback label.

## 4. Capability Spec Promotion and Verification

- [ ] 4.1 Reconcile `openspec/specs/qwen-vision.md` with the new capability spec: keep the Chinese reasoning and measurements, and cross-reference the requirement names so the two do not drift.
- [ ] 4.2 Add the new cases to `docs/測試清單.md`, including a manual check that a real photo answers correctly at the default ceiling.
- [ ] 4.3 Measure prompt tokens and time-to-first-token for one real oversized image with the ceiling off and on, and record both in `docs/benchmarks/`.
- [ ] 4.4 Measure a three-message follow-up conversation with digest reuse off and on, recording tokens, latency, and whether answer quality changed.
- [ ] 4.5 Run `openspec validate bound-qwen-vision-cost --strict`, the focused tests, and the complete zero-model regression suite; record counts, skips, duration, and commit.
