# Shared object journal MCP implementation

## Task

Implement MEM-04, MEM-06, MEM-07 and MEM-08 for MCP on
`30d59c9f2d77e2fb0805a45077451671f8f0b434`. The approved package is
`dd1bd81c-425f-438f-8ace-00e228df476f`. The assignment is anchored to
`43765f5d-d1bf-454a-9613-34af575a46e2`.

## Context used

Read the pinned native receiver, repository AGENTS, roles, project context,
architecture map, test strategy and assigned component specification.

## Changes

- Expose one paged journal reader and three scoped writes using the Core
  endpoints. Return full records and pagination metadata. Keep ordering,
  authorship and lifecycle decisions with Core.
- Retire generic record search and lookup from the public catalogue and guidance.
- Explain chat, journal and document writes, their input and readback routes,
  and the permissions needed for each.
- Keep the original public-tool golden and compare every preserved tool.
  Add journal wrapper tests and the assigned FastMCP catalogue and guidance
  observations in `tests/test_qa_memory_tools_and_guidance.py`.

## Validation

- Compilation and whitespace checks passed.
- A direct guidance check exercised the four approved questions and checked the
  resulting projections. It did not perform MCP transport or discover tools.
- Pytest stopped while importing the shared conftest because FastMCP is missing.
  The isolated pip installation could not resolve `fastmcp==4.0.10`.
- Live Core exchange and lifecycle checks belong to the controller's QA plan.

## Handoff

The independent implementation reviewer owns the next review. The controller
runs the registered selected test and evaluates candidate and PREPROD QA under
their assigned gates.

## Review repair

- Applied MEM-08 findings MCP-01 and MCP-02 from review artifact
  `dea87c85-b696-4f89-bf48-c364b131adc8` on attempt parent
  `1f73f3e61cb944967ce996bc8853e0c7f66b22ed`.
- Preserved explicit realm targets in draft guidance. Valid arrays take
  precedence over scalar and object binding. Explicit invalid arrays require
  clarification. The planner still checks owner confirmation and safety mode
  before drafting and checks lifecycle intent separately.
- Added regressions in `tests/test_agent_contract.py` and
  `tests/test_qa_memory_tools_and_guidance.py`. The four approved questions,
  synthetic caller and raw replies remain the basis of the selected observation.
- Direct builder and extractor checks, compilation and whitespace checks
  passed. Pytest collection still requires FastMCP in the registered executor.
- Next owner remains the independent implementation reviewer. The controller
  runs the registered checks and evaluates the selected observations.

Commit description (EN): Preserve draft targets and detect conflicting memory guidance

## Second review repair

### Task and context

- Addressed MCP-02, MCP-03 and MCP-04 from review
  `648bb66d-58f9-414e-9b34-79e4d66d3547` against attempt parent
  `fa74096850b91da551711381ffc01cad52c1bc4e`.
- Read the pinned native receiver, repository instructions, project context,
  architecture map, test strategy and component assignment.

### Changes

- Updated the guide marker and inventory assertions to 72 tools. Kept the
  catalogue, registration, governance, clone and provenance assertions.
- Shared the public kind/mode rules between draft validation and guidance.
  Guidance asks for compatible metadata when a draft request contains an
  unsupported kind or an incompatible mode.
- Extended observation extraction for competing writes, required fields and
  unconditional acceptance across reply sections. The four approved requests
  and original reply evidence remain in the selected test. The extractor now
  recognizes the concrete journal create examples available in the pinned MCP
  snapshot. The complete Core create domains are still needed.

### Validation

- Direct checks passed for the catalogue marker, three planner regressions,
  two extractor regressions and the four guidance replies. These checks used
  the guidance builder directly.
- Compilation and Git whitespace checks passed.
- The two registered pytest sources stopped during collection in
  `tests/conftest.py` because the local interpreter cannot import FastMCP.
  An offline installation could not resolve the pinned FastMCP version.

### Handoff

- The component contract owner needs to supply the exact pinned Core
  `AgentMemoryValidation` create domains, including `createStatuses`, in the
  MCP assignment to finish the journal observation repair.
- The independent implementation reviewer owns the next review. The controller
  runs both registered technical test sources and the assigned functional QA.

Commit description (EN): Align the tool catalogue and validate draft guidance
