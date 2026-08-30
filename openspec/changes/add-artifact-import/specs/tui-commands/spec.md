## ADDED Requirements

### Requirement: Artifact command
The TUI SHALL provide `/artifact` to list artifacts landed on this machine and to
import one into the current conversation. It MUST be registered as a single entry in
the command registry so help text, tab completion, and did-you-mean derive from it
without further edits, and it MUST NOT be dispatched by a name comparison in the
controller or the view.

#### Scenario: List landed artifacts
- **WHEN** the user invokes `/artifact` with no argument
- **THEN** the TUI lists the artifacts discovered on this machine, newest first, with
  title, artifact id, and age, or states that none were found and how to supply a path

#### Scenario: Import by URL, id, or list position
- **WHEN** the user invokes `/artifact` with an artifact URL, an artifact id, or a
  position from the last listing
- **THEN** the matching landed artifact is imported into the current conversation and
  the TUI confirms the title and imported size

#### Scenario: Import by path
- **WHEN** the user invokes `/artifact` with a filesystem path to an artifact HTML file
- **THEN** that file is imported without consulting discovery

#### Scenario: Argument matches nothing
- **WHEN** the argument matches no landed artifact and is not an existing path
- **THEN** the TUI says the artifact has not been landed locally and states the one
  action that fixes it, rather than reporting an internal lookup failure

### Requirement: Import runs as interruptible background work
Artifact import SHALL run through the controller's background execution path, sharing
the busy lock with message sending, so that it cannot overlap a reply in progress and
can be interrupted by `/stop`.

#### Scenario: Import while a reply is running
- **WHEN** `/artifact` is invoked while a backend reply is in flight
- **THEN** the TUI reports that work is already in progress instead of starting a
  concurrent import

#### Scenario: Import is interrupted
- **WHEN** the user invokes `/stop` during a large import
- **THEN** the import stops and no partial artifact message is left in the conversation
