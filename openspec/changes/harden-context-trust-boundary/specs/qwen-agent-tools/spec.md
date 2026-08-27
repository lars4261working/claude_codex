## ADDED Requirements

### Requirement: Untrusted delimitation on network-provenance reads
A file-reading tool MUST consult workspace provenance before returning content and MUST delimit content of network origin as untrusted, naming its recorded source. Delimitation MUST NOT alter, filter, or truncate the bytes beyond the existing visible-truncation rules.

#### Scenario: Reading a downloaded document
- **WHEN** the model reads a file recorded as fetched by a network tool
- **THEN** the tool result carries the untrusted boundary and the source URL, and the content itself is unchanged

#### Scenario: Reading ordinary project code
- **WHEN** the model reads a file with no network provenance
- **THEN** the result is returned without a boundary and existing behaviour is preserved

#### Scenario: Provenance lookup fails
- **WHEN** the provenance record is unreadable or corrupt
- **THEN** the read still succeeds, files inside the download destination are treated as untrusted, and the failure is reported once as a tool diagnostic rather than an exception

### Requirement: Confirmed full-access shell execution
While the `full-access` permission is active, the first command execution of each turn MUST obtain explicit user approval showing the exact command, and approval MUST NOT persist beyond that turn. Lower permission levels keep their current behaviour, and a denied approval MUST return a tool error the model can act on rather than terminating the turn.

#### Scenario: First shell call under full access
- **WHEN** the model calls the command tool for the first time in a turn while `full-access` is active
- **THEN** the exact command is shown for approval and runs only after the user approves

#### Scenario: Later shell calls in the same turn
- **WHEN** the model calls the command tool again in the same approved turn
- **THEN** no further confirmation is requested

#### Scenario: Workspace-write permission
- **WHEN** the active permission is `workspace-write`
- **THEN** command execution proceeds without the new confirmation, because the path boundary already applies

#### Scenario: Approval denied
- **WHEN** the user declines the confirmation
- **THEN** the tool returns an actionable error, the command does not run, and the turn continues
