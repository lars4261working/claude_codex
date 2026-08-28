# Verification Report

Date: 2026-08-27 (Asia/Taipei)

## Environment

- Branch: `main`
- Commit at verification: `f3f59fc271a4b05fe58ae9b4bbdbbfd9155b0ca5`
- Platform: macOS 26.4.1 (25E253)
- Python: 3.14.6
- Evaluation workspace: `/Users/lars/Desktop/ttest`

## Passing evidence

- Full suite: `python3 -B -m unittest discover -s tests -p 'test_*.py'`
  ran 1030 tests and finished `OK (skipped=4)` in 140.787 seconds.
- Evaluation framework: `python3 -B -m unittest tests.test_evaluation`
  completed with 16 tests passing.
- Observed and synthetic trajectory-prefix replay: 4 of 4 cases accepted.
  The cases cover existing-path routing, stopped-turn reconstruction,
  unsettled-call repair, and unsupported completion claims.
- Rendered prompt/tool-schema snapshot matched exactly. Both expected and actual
  SHA-256 digests were
  `91c4da79489c79da3091744f49b9128dce0ef3f1a74ba847fe80b12853ccfeb5`.
- `git diff --check` completed without whitespace errors.
- `openspec validate harden-qwen-agent-control-plane --strict` passed.
- The Web client JavaScript passed `node --check`.

The full suite emitted the existing connection-reset traceback from a fake
server robustness case. The runner still exited successfully; this is the same
class of expected test noise recorded in the implementation baseline.

## Dirty-worktree preservation

Implementation began from the dirty state recorded in
`implementation-baseline.md`. The pre-existing product/document edits,
OpenSpec archive movement, and untracked implementation files remain present.
Changes were patched on top of overlapping files. No reset, restore, checkout,
or staging operation was performed, and the Git index is empty.

## Rollout state

Trajectory journaling is enabled in shadow mode by default. Semantic
enforcement remains default-off. Deterministic cohort selection and an
independent rollback flag are implemented; rollback disables enforcement,
status injection, escalation, conflict protection, and the optional quality
reviewer without deleting or making existing audit sidecars unreadable.

No canary enforcement was activated because the final live-model guardrail in
task 10.6 has not run.

## Deliberately unresolved validation

The old/new Harness by Qwen/strong-model matrix was **not run**. Consequently,
there is no honest live sample count, model latency/cost comparison, or
cross-model quality conclusion to report. Unit tests of the matrix runner and
deterministic fixture replays are not substitutes for that experiment.

The matrix CLI fails closed until single-variable component-ablation records
and explicit model adapters or recorded run plans are supplied. Task 10.6
therefore remains unchecked, and enforcement remains off. This avoids loading
the local 54 GB model or incurring an external strong-model cost without an
explicit evaluation setup.
