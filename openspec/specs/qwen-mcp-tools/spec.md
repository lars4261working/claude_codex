# qwen-mcp-tools Specification

## Purpose
Define opt-in local MCP stdio discovery and execution with fixed user configuration,
bounded dynamic schemas, independent authorization, and safe observable cleanup.

## Requirements

### Requirement: Opt-in fixed MCP server configuration
The system SHALL keep MCP disabled by default and SHALL launch only enabled stdio server commands supplied by user-owned configuration, never a command or environment value proposed by the model.

#### Scenario: Default configuration
- **WHEN** no MCP opt-in is configured
- **THEN** no MCP process starts and no MCP tool schema is exposed

#### Scenario: Invalid server configuration
- **WHEN** an enabled server lacks a fixed argv array, has an invalid id/cwd/env, or exceeds configured limits
- **THEN** that server is rejected with an observable diagnostic before model invocation

### Requirement: Standards-aligned discovery lifecycle
The system SHALL initialize each stdio connection with JSON-RPC, negotiate a supported MCP protocol version, send `notifications/initialized`, follow bounded `tools/list` pagination, and close the child process deterministically.

#### Scenario: Paginated tool list
- **WHEN** a configured server returns `nextCursor`
- **THEN** the client continues listing until the cursor ends or a hard page/tool limit is reached

#### Scenario: Stop or timeout
- **WHEN** discovery or a tool call times out or the user stops the Qwen turn
- **THEN** ccb cancels its wait and terminates only the MCP process group it created

#### Scenario: Unsupported server request
- **WHEN** the server sends a JSON-RPC request for an unsupported client capability
- **THEN** ccb responds with method-not-found and continues processing valid responses

### Requirement: Validated namespaced dynamic schemas
The system MUST validate discovered tool names and object input schemas, cap their count and serialized size, adapt non-string arguments for Qwen parser compatibility, and expose collision-free names in the form `mcp__<server>__<tool>`.

#### Scenario: Valid discovered tool
- **WHEN** an allowlisted MCP tool has a valid bounded schema
- **THEN** the Qwen request receives a stable namespaced function schema and calls are converted back to the original MCP name and value types

#### Scenario: Invalid or colliding tool
- **WHEN** a tool has an invalid schema/name, exceeds a bound, or maps to an existing exposed name
- **THEN** that tool is omitted and the diagnostic identifies the server and reason

### Requirement: Independent execution authorization
The system MUST expose and execute an MCP tool only when it appears in the configured per-server tool allowlist and the exact per-turn execution allowlist, and MUST require first-use approval unless configuration explicitly disables confirmation.

#### Scenario: Guessed dynamic call
- **WHEN** model output names an MCP tool that was not exposed in the current turn
- **THEN** execution rejects it before contacting the server

#### Scenario: First-use confirmation
- **WHEN** a configured MCP tool is called under the default approval policy
- **THEN** ccb shows the server, original tool name, and bounded arguments to the user and invokes the server only after approval

#### Scenario: No interactive question channel
- **WHEN** approval is required but the active frontend cannot ask the user
- **THEN** the call fails safely unless the server configuration explicitly sets approval to `never`

### Requirement: Bounded MCP results and errors
The system SHALL bound MCP tool latency and result size, preserve text and bounded structured JSON, omit raw binary payloads, and distinguish protocol errors from tool-level `isError` results.

#### Scenario: Mixed tool result
- **WHEN** a tool returns text, structured content, and binary or media blocks
- **THEN** text and bounded JSON are returned to Qwen while media is summarized without embedding unbounded base64

#### Scenario: Tool-level failure
- **WHEN** the MCP result has `isError: true`
- **THEN** the failure content is returned as a failed tool result so the agent can correct its arguments

### Requirement: Connector observability
The system SHALL report configured server discovery status, exact exposed dynamic names, approval waits, calls, failures, and cleanup through user-visible activity output without exposing secret environment values.

#### Scenario: Server with authorized tools
- **WHEN** discovery succeeds
- **THEN** the activity stream identifies the server and count/names of exposed tools but never prints configured environment values
