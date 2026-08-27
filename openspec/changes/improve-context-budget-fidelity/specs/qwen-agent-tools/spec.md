## ADDED Requirements

### Requirement: Recoverable bounded tool output
When a tool result exceeds its inline bound, the system SHALL persist the full result inside the conversation's working area and return the existing visible-omission preview together with the path to the full content. The path MUST be readable with the existing file tool, MUST stay inside the workspace boundary, and MUST be pruned with its conversation.

#### Scenario: Oversized command or file output
- **WHEN** a tool result exceeds the inline limit
- **THEN** the model receives the head/tail preview, the omitted-size marker, and a workspace path from which the complete output can be read

#### Scenario: Retrieving the omitted middle
- **WHEN** the model reads the persisted path
- **THEN** it receives the complete output, subject to the ordinary read limits, without re-running the original tool

#### Scenario: Persistence fails
- **WHEN** the full result cannot be written
- **THEN** the preview is still returned with its omission marker and the failure is reported, so no unusable path is offered

#### Scenario: Result fits inline
- **WHEN** a tool result is within the inline limit
- **THEN** nothing is persisted and the result is returned unchanged
