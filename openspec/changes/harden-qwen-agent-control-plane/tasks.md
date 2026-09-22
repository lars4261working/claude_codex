## 1. Baseline and Change Isolation

- [x] 1.1 Record the current branch, dirty paths, active OpenSpec changes, and baseline test results without modifying or staging unrelated user work.
- [x] 1.2 Add feature flags and validated defaults for trajectory shadowing/enforcement, status v2, capability escalation, conflict protection, trace retention, and export policy.
- [x] 1.3 Add redacted copies of the kernel-path and stopped-iswitch conversations as immutable regression fixtures with expected first-error labels.
- [x] 1.4 Define module ownership for implementation so shared loop/trajectory/completion/context files are edited sequentially and any parallel work uses isolated worktrees with non-overlapping paths.

## 2. Trajectory Data Model and Persistence

- [x] 2.1 Add typed, versioned trajectory event/span/outcome/evidence models with strict parsing, bounded fields, and stable serialization.
- [x] 2.2 Implement a single-writer append-only JSONL journal with per-turn sequence allocation, causal identifiers, key-boundary flushing, and tolerant handling of a truncated final record.
- [x] 2.3 Implement atomic content-addressed blob storage with SHA-256 verification, restrictive local permissions, size limits, and configurable retention metadata.
- [x] 2.4 Implement deterministic diagnostic redaction for secret fields, credential patterns, private paths, and oversized payload previews.
- [x] 2.5 Add unit tests for round-trip serialization, monotonic sequence, duplicate identifiers, crash-truncated journals, blob digest mismatch, and redaction.

## 3. Model-Trajectory Integrity and Safe Points

- [x] 3.1 Implement product and strict evaluation modes in `TrajectoryValidator`, including one-result-per-tool-call, parent/child, terminal-descendant, and evidence-state invariants.
- [x] 3.2 Persist model tool-call output before handler execution and persist real settlement before the next model request in `ccb/agent/loop.py`.
- [x] 3.3 Add explicit pending, cancelled, failed, and unknown-after-restart model-facing placeholder results that never count as completion evidence.
- [x] 3.4 Add safe-point processing for stop, timeout, queued follow-up, late result, and descendant settlement with idempotent cancellation.
- [x] 3.5 Add deterministic race tests for stop-before-start, stop-during-tool, stop-during-Explore, late tool result, duplicate stop, and process restart with an in-flight call.

## 4. Authoritative Status and Context Reconstruction

- [x] 4.1 Add an `AgentStatus` projection containing goal/scope, phase/outcome, counters/fingerprints, evidence state, pending work, budgets, workspace state, missing effects, and queued events.
- [x] 4.2 Inject initial status into a copied current request and later status into the latest tool result without adding a persistent fake user message or changing Qwen3 tool-role behavior.
- [x] 4.3 Replace status values currently derived from local loop variables with journal/control-plane projections while keeping the existing bounded UI activity strings.
- [x] 4.4 Update context compaction to retain task-aware summaries, unresolved call states, evidence/trace references, and explicit omission metadata while storing raw payloads outside the prompt.
- [x] 4.5 Add source-labelled, self-contained handoff builders for Explore, workers, and reviewers that separate user instructions, parent scope, tool results, and evidence.
- [x] 4.6 Add regression tests proving that a stopped activity-only legacy turn remains explicitly unverified and that a new stopped traced turn is accurately visible to the next Qwen request.

## 5. Outcomes, Evidence, and Verification

- [x] 5.1 Add the semantic outcome state machine and compatibility mapping so transport `ok` cannot be mistaken for `complete`.
- [x] 5.2 Extend tool handlers to issue Harness-owned evidence records for reads, mutations, tests, images, Web reads/downloads, and worker publication with source-event links.
- [x] 5.3 Add a structured audit-report submission contract whose claims reference issued evidence IDs but do not self-verify.
- [x] 5.4 Implement deterministic result verification and process verification for effects, trajectory structure, permission/order rules, stale reads, and prohibited shortcuts.
- [x] 5.5 Implement the quality-verifier interface with uncertainty, evidence citation, reviewer-context isolation, and a default-off optional LLM adapter.
- [x] 5.6 Add bounded audit contracts for large trees, including target identity, selected scope, coverage, exclusions, budgets, and honest `partial`/`complete` semantics.
- [x] 5.7 Add failure classification, retryability mapping, independent retry counters, identical-call fingerprints, stream/helper idle watchdogs, and a non-recursive recovery fuse.
- [x] 5.8 Add boundary and retention tests for unsupported claims, false success, process veto, normal no-tool chat, bounded audit completion, and useful partial/stopped reports.

## 6. Path Preflight and Capability Escalation

- [x] 6.1 Implement explicit-path extraction and filesystem preflight that distinguishes file/directory, not-found, out-of-scope, permission-denied, and invalid paths before Qwen loads.
- [x] 6.2 Make existing authorized paths override a generic-chat classification and select at least the local read/audit pack.
- [x] 6.3 Add `request_capability` with safe-boundary schema refresh and filtering by `qwen_tool_names`, permission, network policy, and runtime availability.
- [x] 6.4 Return structured actionable denials for unavailable escalation and propagate them through status, checkpoint, and terminal outcome.
- [x] 6.5 Add schema-lint tests requiring use guidance, boundaries, failure semantics, and argument examples for every exposed tool.
- [x] 6.6 Add routing/escalation tests for in-workspace paths, `/scope` candidates, missing paths, read-to-write escalation, disabled Web, and explicit allowlists.

## 7. Checkpoint and Restart Reconciliation

- [x] 7.1 Introduce the next checkpoint schema version derived from trajectory/evidence projections while retaining tolerant version-1 restore.
- [x] 7.2 Extend checkpoints to resumable bounded read-only audits and preserve coverage, evidence IDs, pending/cancelled calls, terminal cause, and missing work without raw payloads.
- [x] 7.3 Reconcile unmatched in-flight calls as unknown-after-restart and require re-observation or re-execution before effects can be satisfied.
- [x] 7.4 Make repeated continue, settlement, and late-result reconciliation idempotent and add atomic persistence failure tests.
- [x] 7.5 Update `/continue`, status, TUI, and Web messaging to display restored scope/outcome/pending state without replaying generic shell commands or model reasoning.

## 8. Concurrent Work and Stale-Write Protection

- [x] 8.1 Add atomic per-task path ownership leases with visible conflict identity, bounded expiry, and safe stale-owner recovery.
- [x] 8.2 Add a `ReadVersionLedger` populated by file observation and enforce digest/existence/type comparison immediately before parent mutation.
- [x] 8.3 Apply read-version and ownership checks to `write_file`, `edit_file`, `apply_patch`, document edits, and worker publication without weakening existing workspace boundaries.
- [x] 8.4 Cascade parent cancellation through all registered worker clients/worktrees and reject late or partially stopped bundle publication idempotently.
- [x] 8.5 Add post-publication semantic validation hooks and tests for same-file conflicts, absent-then-created files, parent changes during worker execution, disjoint edits, and cross-file invariant failures.

## 9. TUI, Web, and Markdown Audit Export

- [x] 9.1 Extend engine events and conversation persistence with trace/turn IDs, semantic outcome, durable progress summaries, evidence counts, and pending-work metadata.
- [x] 9.2 Update TUI/Web views and `/status` to render journal-backed progress and distinguish `complete`, `partial`, `stopped`, `blocked`, and `failed`.
- [x] 9.3 Preserve legacy `/export [path]` behavior and add explicit concise, diagnostic-redacted, and warned full-local export modes with atomic restrictive writes.
- [x] 9.4 Include causal spans, evidence provenance, available backend-emitted thinking, omissions, prompt/version references, and legacy/unverified labels appropriate to each export mode.
- [x] 9.5 Refactor trace rendering so collapsed previews are bounded before display-width calculation and expanded records use windowed wrapping/navigation.
- [x] 9.6 Add TUI/Web/export tests for huge payloads, CJK/zero-width content, non-string legacy values, missing reasoning, secret redaction, restart persistence, and clickable expansion.

## 10. Evaluation, Rollout, and Documentation

- [x] 10.1 Build strict trajectory-prefix replay with acceptable next-action sets and first-error attribution for routing, trajectory repair, completion, and interruption fixtures.
- [x] 10.2 Add independently loaded feature flags and paired one-variable ablation runner with fixed model/config/task inputs and seeds where supported.
- [x] 10.3 Emit stable metrics for routing, trajectory validity, evidence, vetoes, retries, path efficiency, TTFT/p95, tokens, Pass@1, and `Pass^k`.
- [x] 10.4 Add deterministic rendered prompt/tool-schema snapshots and make their changes trigger mapped boundary and retention regressions.
- [x] 10.5 Run focused unit/integration suites after each stage, then the full existing test suite, dirty-worktree preservation check, and observed-conversation replays.
- [ ] 10.6 Run the final old/new Harness by Qwen/strong-model matrix only after component ablations, and document sample count, environment, latency/cost, veto failures, and unresolved uncertainty.
  **工程部分完成、真模型未執行（2026-09-22）。** runner 在 `tests/harness_matrix.py`：
  7 個 paired ablation → 2×2 矩陣 → plan，`--mode scripted` 零模型端到端已驗到綠
  （17 項測試），`evaluate_qwen_control_plane.py matrix` 彙整通過。`old Harness`
  用 flag 全關表示，不需要 checkout 舊版本。**還差 `live_record()` 把 completion
  metrics 映射成 `RunRecord`**；目前它明確拒絕而不是回傳假資料。
  跑真模型約 66 次呼叫（42 ablation ＋ 24 矩陣），約一半走強模型。
  
  發現一件會改變結論解讀的事：矩陣的 `guardrail_pass` 是「**每一格**都可部署」，
  old 那兩格也算在內；而 design.md:198 要的是「new 相對 old **no regression**」。
  old 本來就有缺陷（那正是做這個 change 的理由），兩者會給出相反的答案。
  沒有改 `evaluation.py` 的語意（已歸檔 spec 定義、有測試鎖著），改成由 runner
  另外算出 `no_regression` 並列在報告裡。細節與可重跑指令見
  [控制面矩陣](../../../docs/benchmarks/control-plane-matrix-v1/README.md)。
- [x] 10.7 Update architecture, usage, configuration, privacy/retention, export, recovery, and evaluation documentation with migration and rollback instructions.
- [x] 10.8 Enable journal shadowing first, canary enforcement only after guardrails pass, and retain an independent rollback flag that leaves audit sidecars readable.
  Journal shadowing is enabled by default; enforcement remains disabled pending 10.6, while the independent rollback path preserves readable audit sidecars.
