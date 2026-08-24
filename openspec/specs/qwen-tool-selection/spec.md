# qwen-tool-selection Specification

## Purpose
TBD - created by archiving change add-qwen-coding-tool-packs. Update Purpose after archive.
## Requirements
### Requirement: Deterministic task-aware tool packs
The system SHALL select a minimal static tool subset for confidently identified ordinary chat, read-only project inspection, coding, and image turns without an additional model call.

#### Scenario: Coding request
- **WHEN** the user clearly asks to modify or test code
- **THEN** the model receives core inspection tools plus coding, Git, and test tools but not image generation

#### Scenario: Image edit request
- **WHEN** the user clearly requests image generation/editing or supplies an image with an edit instruction
- **THEN** the model receives image and minimal coordination tools but not coding mutation or shell tools

#### Scenario: Ordinary chat
- **WHEN** the request has no project, execution, or image intent
- **THEN** the model receives no unnecessary workspace tools

### Requirement: Conservative ambiguity and explicit override
The system MUST use the full permitted tool set when intent is ambiguous and MUST preserve a non-empty `qwen_tool_names` allowlist exactly, subject only to permission and runtime availability.

#### Scenario: Ambiguous project request
- **WHEN** deterministic classification cannot safely choose one pack
- **THEN** no permitted capability is silently removed

#### Scenario: User-configured allowlist
- **WHEN** `qwen_tool_names` contains explicit names
- **THEN** automatic pack selection does not remove or add names beyond the configured allowlist

### Requirement: Selected pack is observable
The system SHALL report the selected pack name and exact exposed tools through activity output and machine-readable completion metrics.

#### Scenario: Tool pack selected
- **WHEN** a Qwen turn starts with tools enabled
- **THEN** the user can see which pack and tools were exposed and benchmarks can read the pack name without parsing prose

