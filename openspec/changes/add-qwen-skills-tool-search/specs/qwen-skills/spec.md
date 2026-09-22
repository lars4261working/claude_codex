## ADDED Requirements

### Requirement: Skills are discovered from validated roots
Skill discovery MUST read only from configured user and project roots, and MUST validate each candidate's path, symlink target, size, and frontmatter before it becomes available. A candidate that fails validation MUST be skipped with a recorded reason rather than partially loaded.

#### Scenario: Valid skill in a project root
- **WHEN** a directory under the project skill root contains a `SKILL.md` with a name and description
- **THEN** it is listed as an available skill with its source root recorded

#### Scenario: Symlink escaping the root
- **WHEN** a candidate resolves outside its declared root
- **THEN** it is skipped and the reason is recorded, and discovery continues with the remaining candidates

#### Scenario: Oversized or malformed entry
- **WHEN** a `SKILL.md` exceeds the size bound or has no usable frontmatter
- **THEN** it is skipped with a reason and never partially injected

#### Scenario: No roots configured or none exist
- **WHEN** skill discovery runs with no readable root
- **THEN** it reports an empty list rather than failing the turn

### Requirement: A skill changes instructions, never authority
Skill content MUST reach only prompt assembly, and MUST NOT influence the workspace boundary, permission level, network policy, confirmation requirements, executable paths, or argv. Selecting a skill MUST NOT change which tools are authorized to execute in that turn.

#### Scenario: Skill text asks for more access
- **WHEN** a skill's instructions tell the model it may write outside the workspace or run network commands
- **THEN** the existing boundaries still apply unchanged and the attempt is refused exactly as without the skill

#### Scenario: Skill is selected
- **WHEN** a skill is selected for a turn
- **THEN** the turn's authorized tool set is identical to what it would have been without that skill

### Requirement: Instructions load fully, references load on demand
A selected skill's own instructions SHALL be read in full, while reference files SHALL be read only when the instructions explicitly reference them. Every load MUST stay within the bounds recorded for that skill.

#### Scenario: Selected skill with references
- **WHEN** a skill is selected and its instructions name a reference file
- **THEN** the instructions are supplied in full and that reference is read, while unnamed files in the same directory are not

#### Scenario: Reference is missing or unreadable
- **WHEN** a named reference cannot be read
- **THEN** the skill still applies with its instructions and the missing reference is reported rather than silently dropped

### Requirement: Skills are off by default and attributable when on
Skill loading MUST default to disabled, and when enabled every listed skill MUST show its name, source root, and whether it is currently usable. The interface MUST NOT present another backend's skills as executable by the local model.

#### Scenario: Default configuration
- **WHEN** no skill setting is configured
- **THEN** no skill is discovered or injected and behaviour is unchanged

#### Scenario: Listing skills
- **WHEN** the user asks what skills the local model has
- **THEN** each entry names its source root, and skills belonging to other backends are not listed as the local model's
