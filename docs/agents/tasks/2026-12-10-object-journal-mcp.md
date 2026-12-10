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

Commit description (EN): Add object journal tools and import guidance
