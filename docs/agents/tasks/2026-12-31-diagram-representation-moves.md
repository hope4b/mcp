# Diagram representation moves

## Task

Implement MCP criteria AC-06 through AC-10 from package
`ae315df7-853a-483d-a295-e762646aa74c` in the pinned MCP component. Core
owns permission, membership and atomic persistence. Conversational approval
and layout choices belong to the author and the agent.

## Context used

Read the native feature receiver, the applicable repository instructions,
including the project context, architecture map and test strategy, and the
verified component specification with observation recipe
`57f70d6f-e7fc-4c22-a3aa-7e794a9b0411`. The original and effective
baseline, attempt parent and assigned main are all
`ba58871205aa257e3618ee3f60a3631fd57f8ec5`.

## Changes

- `get_diagram` renders Core-provided width and height and each visible link's
  directed representation IDs. Individual representations and repeated links
  retain their identity and multiplicity.
- `move_diagram_representations` validates the closed input at MCP ingress.
  The wrapper uses the existing credentials and one batch POST. It reports
  Core's validated returned positions or a safe refusal with the Core code
  and index. It reports an unknown outcome if persistence is unconfirmed.
- Agent guidance requires a preview and conversational confirmation for
  supplied coordinates and computed layouts. The selected offline test
  source exercises the real FastMCP tool dispatch and records nine
  observations with synthetic OAuth and a stub at the final Core transport.

## Validation

- The seven selected tests passed locally and produced nine observations in a
  nonce-bound sidecar with mode 0600. See the selected test log and sidecar in
  the attempt's `workplace/tmp` directory.
- The broader targeted run passed 500 tests and failed five. The pinned
  baseline reproduced the same five failures with 493 passes. The cached
  PyJWT 2.15.1 rejects four malformed issuer fixtures before they exercise
  the handler, and the local environment lacks PyMongo. Full offline
  collection also reports the missing PyMongo dependency.
- Local asynchronous checks used a polling selector to work around tool-call
  timeouts reproduced with standalone FastMCP. This is local runner setup.
- The controller owns fresh selected execution, independent review and the
  approved deployed dialogue and integration checks.

## Commit description

Add atomic diagram representation moves and geometry guidance

## Handoff

Next owner is the independent MCP implementation reviewer. After review,
the controller runs the approved candidate observations and routes PREPROD
verification under the applicable approval.

## MCP-01 repair

The repair starts at pinned attempt parent
`0f209b5016598d1e3da3a2c4598be6b88ca0937e`. The original baseline,
effective baseline and assigned main remain
`ba58871205aa257e3618ee3f60a3631fd57f8ec5`.

The decoder in `onto_mcp/api_resources.py` now returns the existing
`outcome_unknown` response if JSON nesting exceeds the decoder's recursion
limit after the batch POST. The handler sends no second request.

The repair registers `tests/test_diagram_representation_moves.py` for
controller execution. Local validation is limited to Git diff checks.
The next owner is the independent MCP implementation reviewer.

Commit description (EN): Report unknown diagram moves when response decoding exceeds recursion limits
