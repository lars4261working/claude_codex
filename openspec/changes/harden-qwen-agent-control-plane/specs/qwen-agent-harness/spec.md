## ADDED Requirements

### Requirement: Explicit semantic turn outcomes
The Harness SHALL maintain `running`, `complete`, `partial`, `stopped`, `blocked`, and `failed` semantic outcomes independently from transport success and model prose. Only the control plane MAY assign a terminal outcome.

#### Scenario: Useful audit is stopped
- **WHEN** the user stops a read-only audit after verified findings were recorded but before its declared scope is covered
- **THEN** the turn settles as `stopped`, preserves the findings, and does not report either `complete` or "nothing was done"

#### Scenario: Model claims success without evidence
- **WHEN** model prose claims completion while required result or process checks are unmet
- **THEN** the control plane rejects the claim and settles as `partial`, `blocked`, or `failed` according to the verified state

#### Scenario: Transport succeeds but task is incomplete
- **WHEN** every API and tool call returns normally but a required effect remains missing
- **THEN** transport health remains distinguishable from a non-complete semantic outcome

### Requirement: Layered external verification
Before assigning `complete`, the Harness MUST run result verification against environment facts and process verification against trajectory, permission, ordering, and ownership rules. Quality verification SHALL evaluate only claims not decided by deterministic checks and MUST NOT override a lower-layer failure.

#### Scenario: Tests pass after prohibited overwrite
- **WHEN** result checks pass but the process verifier detects a stale-read overwrite or prohibited action
- **THEN** completion is vetoed despite the successful final environment result

#### Scenario: Optional reviewer is unavailable
- **WHEN** deterministic result and process requirements pass but an optional LLM quality reviewer is unavailable
- **THEN** the system records quality review as unavailable rather than fabricating approval or failing deterministic evidence

#### Scenario: Reviewer examines a report
- **WHEN** an optional reviewer is used
- **THEN** it receives original evidence plus the proposed report, does not receive hidden proposer reasoning, and cannot approve unsupported evidence identifiers

### Requirement: Bounded audit contract
For broad read-only investigation, the Harness SHALL establish and expose a bounded target, selected scope, coverage counters, budgets, and completion meaning before claiming that an audit is complete. It MUST distinguish completing the declared pass from proving that an entire codebase has no bugs.

#### Scenario: Entire kernel requested
- **WHEN** a user asks generally to find bugs in a kernel-sized source tree
- **THEN** the Harness records a bounded first-pass scope or requests a material scope choice and reports uncovered areas explicitly

#### Scenario: Bounded audit pass finishes
- **WHEN** every selected module and verification step in the declared audit contract is covered
- **THEN** the turn may be `complete` for that declared pass while still stating its coverage limits

### Requirement: Harness-owned structured report submission
When a task requires an evidence-backed audit report, the Harness SHALL accept claims, severity, scope, and evidence references as a structured proposal and SHALL validate every reference before rendering user-facing prose. Submission MUST NOT itself create evidence or completion.

#### Scenario: Valid candidate finding
- **WHEN** a submitted finding references issued file and code-location evidence and passes configured checks
- **THEN** the report can label it verified or candidate according to verifier results

#### Scenario: Unsupported material claim
- **WHEN** a submitted material finding has no valid evidence reference
- **THEN** the quality verifier vetoes the finding and the final report identifies it as unsupported or omits it

### Requirement: Classified and bounded failure recovery
The Harness SHALL classify API, tool, context, and control-flow failures and SHALL retry only failures marked retryable. It MUST fingerprint identical tool/argument calls, maintain independent recovery counters, and use an idle watchdog for model streams and long-lived helpers.

#### Scenario: Permission denial repeats
- **WHEN** a tool returns a non-retryable permission denial
- **THEN** the Harness does not repeat the same call unchanged and exposes the required permission or scope action

#### Scenario: Stream becomes silent
- **WHEN** a model or helper stream produces no liveness signal beyond its configured idle limit
- **THEN** the Harness records a watchdog failure, cancels the operation, and applies the bounded retry or terminal policy

#### Scenario: Recovery logic fails
- **WHEN** an error occurs while generating a recovery response
- **THEN** recovery does not recursively start unbounded model calls and the turn settles with the original classified failure

