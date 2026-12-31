# Decisions Log

## 2026-08-24 - Keep public MCP free of delivery workflows

- Status: accepted by owner; supersedes the active implementation direction of
  `MCP-DELIVERY-002`.
- Decision: remove all experimental delivery callers from public `mcp`; use
  the existing private `Manual MCP Build & Deploy` workflow for exactly two
  operator commands.
- Reason: internal delivery implementation does not belong in the public
  source repository, and the simpler existing workflow is sufficient now.
- Consequence: PREPROD builds the exact requested PR head and PROD rebuilds
  `main`; there is no same-artifact promotion, INTERNAL or `org/deforg` update
  in this selected operation set.

## 2026-08-24 - Public MCP does not own private promotion authority

- Status: accepted under `MCP-DELIVERY-002`.
- Decision: public `mcp` owns PR build, immutable publication and PREPROD only;
  post-merge promotion is explicitly dispatched from private `mcp-server`.
- Reason: a public repository must not store write authority for private
  organization state.
- Consequence: `.github/workflows/mcp-main-delivery.yml` is removed; no
  automatic public-to-private trigger or fallback remains.

## 2026-08-19 - Keep MCP Source Public And Organization Delivery Private
- Status: Accepted by owner
- Decision: keep application source and minimal event callers in public
  `hope4b/mcp`, central reusable delivery logic in `hope4b/onto-delivery`, and
  organization release state in private `hope4b/mcp-server:org/deforg`.
- Reason: organization branches may contain private deployment configuration
  and cannot inherit from a branch in the public source repository.
- Consequences:
  - public `mcp` has no `org/deforg` branch;
  - the post-merge workflow records only source identity and immutable image
    digest in the private baseline;
  - no MCP source code is copied into `mcp-server`;
  - individual organization deployment remains a later release-manager task.

## 2026-08-02 - Expose One Owner-Driven Realm-Agent Admission Tool
- Status: Accepted by approved Change Spec `AGENT-ROLE-ADMISSION-001`
- Decision: expose exactly one OWNER-only high-risk `admit_realm_agent(realm_id, candidate)` tool with a recursively closed candidate, local realm-mismatch rejection, one bare-body admission POST, dedicated closed safe parsing, and exact same-candidate retry after `outcome_unknown`.
- Reason: role admission is one backend-owned atomic governance operation; MCP must preserve that boundary without emulating lifecycle transactions or manufacturing an additional confirmation step.
- Consequences:
  - The Agent Contract contains `65` tools at version `2026-08-02.realm-agent-admission`.
  - The exact MCP implementation identity is commit `c1f5581d0a9fbc22e625ec251fd1863394e68e6e`, tree `532f21357e0bc8a781d12d8769a3ab456b819206`; later delivery-evidence bookkeeping does not change runtime behavior.
  - Explicit owner admission intent routes to this tool only; `read_only` never places it in `next_calls`.
  - There is no admission preflight, `confirm`, client fingerprint, Steward/Methodologist principal or evidence input, generic MemoryArtifact chain, fallback, compatibility parser, adapter, alternate endpoint, legacy route, or second admission tool.
  - Lost post-dispatch responses return `outcome_unknown`; recovery is only the exact same admission candidate.
  - Existing v1 realm-agent discovery/governance-preflight contracts remain unchanged.

## 2026-07-26 - Gate Realm-Agent Governance Proposals With One Read-Only Exact-Artifact Preflight
- Status: Accepted by approved Change Spec `MCP-REALM-GOVERNANCE-PREFLIGHT-001`
- Decision: expose one additive read-only MCP tool that exact-reads a proposed realm-agent charter or registry, binds it to the submit-time registry captured in typed `source_context`, and validates strict lifecycle, governance structure, exact body hash and predecessor before sheet creation and again before acceptance.
- Reason: routine structural checks must be deterministic and repeatable without asking the owner to reconstruct technical evidence or allowing the tool to perform political review, consensus or lifecycle mutation.
- Consequences:
  - The Agent Contract contains `64` tools at version `2026-07-26.realm-agent-governance-preflight`.
  - The tool uses only private typed exact-id and accepted/current MemoryArtifact reads and returns closed bounded preflight framing.
  - A pass is structural only and never authorizes a sheet, vote, acceptance or governance write.
  - Existing realm-agent discovery and generic MemoryArtifact public contracts remain unchanged.
  - No fallback, compatibility parser, alternate endpoint, search or write path is permitted.

## 2026-07-21 - Route Reviewable MemoryArtifact Successors Through Draft Acceptance
- Status: Accepted by approved Change Spec `MEMART-PROPOSED-SUCCESSOR-001`
- Decision: Represent a reviewable replace-mode successor by passing optional canonical `supersedes_artifact_id` only to `create_memory_artifact_draft`, then use the existing exact-id read, submit, accept, and accepted readback sequence.
- Reason: The backend owns atomic lifecycle and current-path semantics; MCP must expose predecessor intent without emulating the transaction or bypassing proposal review.
- Consequences:
  - Ordinary draft creation omits the optional field and remains unchanged.
  - `supersede_memory_artifact` remains a separate direct-to-accepted operation and is never a fallback for the reviewable successor route.
  - No new MCP tool, endpoint, alias, compatibility shape, alternate spelling, or client-side lifecycle transaction is introduced.

## 2026-06-14 - Use MCP Agent Contract As Runtime Entrypoint Source Of Truth
- Status: Accepted
- Decision: Keep `onto_mcp/agent_contract.json` as the canonical machine-readable source for MCP agent operational guidance, expose agent-shaped routing through `how_to_use_onto_mcp`, and keep `docs/AGENT_ENTRY_GUIDE.md` checked against the same contract.
- Reason: Agents may connect with only an MCP URL and need runtime-visible onboarding that maps a user goal and known inputs to concrete next MCP calls without relying on repository documentation.
- Consequences:
  - Every registered MCP tool must have exactly one contract entry and one family mapping.
  - The public how-to response is `answer`, `next_calls`, optional `clarifying_question`, optional `avoid_tools`, and optional `safety_notes`; `tool_families` remains internal contract data, not the main top-level guidance.
  - Future tool additions must update the contract and guide markers or the contract coverage tests should fail.
  - `about_onto` remains semantic/domain orientation and is not the operational how-to entrypoint.

## 2026-04-30 - Preserve a Repeatable stdio MCP QA Runbook
- Status: Accepted
- Decision: Keep a repository-local `stdio MCP` QA baseline that records the correct preprod base URL, API-key auth model, `.deps` runtime fallback, and temporary QA-realm cleanup pattern.
- Reason: Reconstructing `stdio MCP` transport/auth setup from memory caused repeated avoidable setup churn and made live QA slower than necessary.
- Consequences:
  - Future agents should start live `stdio MCP` smoke from the documented runbook instead of improvising base URLs or auth assumptions.
  - Temporary QA fixtures created through MCP should be recorded and cleaned up as part of the same smoke pass.

## 2026-04-16 - Exclude Deprecated /meta/filtered From Public MCP Surface
- Status: Accepted
- Decision: Remove `list_templates` from the public MCP runtime because it depends on deprecated `/meta/filtered`.
- Reason: The template surface should not expose deprecated backend endpoints when equivalent active workflows already exist through search, read, save, link, and unlink operations.
- Consequences:
  - Template discovery stays centered on `search_templates`.
  - QA and future agents should not expect class-based template listing through deprecated filtered meta endpoints.

## 2026-04-16 - Use Onto Pagination Semantics For Entity Search
- Status: Accepted
- Decision: Entity search tools must treat Onto pagination as `first = start position` and `offset = page size`.
- Reason: Preprod validation provided a working payload shape `{\"pagination\":{\"first\":0,\"offset\":100}}` for fetching the first 100 entities, which is the inverse of the more common offset/limit interpretation.
- Consequences:
  - `search_entities`, `search_entities_with_related_meta`, and paginated object search must serialize pagination in Onto-native order.
  - QA should validate positive search paths against this contract before treating search as broken.

## 2026-04-16 - Treat saveMetaEntity Success Message As The Template ID Source
- Status: Accepted
- Decision: For the current Onto API contract, `saveMetaEntity` confirmation must be interpreted through the UUID embedded in the backend `message`, not through top-level `id/uuid` fields.
- Reason: Preprod validation showed the API returns `status/message` with the persisted UUID in `message`, and this is the intended backend shape for now.
- Consequences:
  - `save_template` extracts the confirmed template UUID from `message`.
  - QA and future agents should not expect a top-level `id` or `uuid` in the create response for template saves.

## 2026-04-16 - Treat saveEntity Success Message As The Entity ID Source
- Status: Accepted
- Decision: For the current Onto API contract, `saveEntity` confirmation must be interpreted through the UUID embedded in the backend `message`, not through top-level `id/uuid` fields.
- Reason: Preprod validation showed the API returns `status/message` with the persisted entity UUID in `message`, and downstream lifecycle steps depend on that identifier.
- Consequences:
  - `save_entity` extracts the confirmed entity UUID from `message`.
  - QA and future agents should not expect a top-level `id` or `uuid` in the create response for entity saves.

## 2026-04-16 - Treat saveEntity As The Canonical Entity Mutation Surface
- Status: Accepted
- Decision: Use `saveEntity` as the canonical MCP mutation surface for entity create/update, declassification, and reclassification instead of inventing a separate `changeMetaEntity` tool.
- Reason: In Onto, `saveEntity` already carries `metaEntityId` semantics, and changing or omitting that value is the real operational mechanism behind reclassification behavior.
- Consequences:
  - The runtime exposes `save_entity` and `save_entities_batch` rather than a separate classification-change tool.
  - Any agent updating an entity must treat `meta_entity_id` as an explicit part of the mutation contract.

## 2026-04-16 - Keep Base MCP Operations Explicit And Non-Idempotent By Search
- Status: Accepted
- Decision: Base-layer MCP mutation tools must not perform hidden preflight search or deduplication to simulate idempotent create semantics.
- Reason: Search-before-create is not atomic, introduces race conditions, and blurs the operational contract of Onto upsert endpoints such as `saveEntity` and `saveMetaEntity`.
- Consequences:
  - `save_template` and future `save_entity` remain direct wrappers over Onto upsert behavior.
  - Compatibility wrappers such as `create_template` should stay thin and must not add hidden reuse logic.

## 2026-04-16 - Use Onto API Key As Runtime Access Mechanism
- Status: Accepted
- Decision: The active MCP server runtime must access Onto API through a configured `ONTO_API_KEY`, not through interactive login/password or token exchange flows.
- Reason: The product requirement is configuration-driven service access, and user-auth flows are unnecessary for this server mode.
- Consequences:
  - Runtime MCP tools no longer include login/password auth helpers.
  - Legacy Keycloak modules are removed from the repository and no longer compete with the active runtime path.

## 2026-04-16 - Expose Static Onto Overview As MCP Tool
- Status: Accepted
- Decision: Add `about_onto` as a static MCP tool returning a canonical editorial description of Onto with optional focused variants.
- Reason: Agents need a stable and explicit way to explain Onto semantics without reconstructing them from scattered docs on each request.
- Consequences:
  - The runtime now includes a documentation-oriented tool alongside operational tools.
  - Editorial text changes require manual synchronization with the packaged content module.

## 2026-04-16 - Validate Runtime Settings At Server Start
- Status: Accepted
- Decision: Stop validating required environment variables at module import time and validate them when the server starts instead.
- Reason: Import-time failure prevents basic inspection, testing, and packaging workflows and makes the server feel broken before runtime even begins.
- Consequences:
  - `onto_mcp.server` can now be imported without env variables.
  - Startup still fails fast with a clear error when required runtime settings are missing.

## 2026-04-16 - Expose Implemented Auth Flows As MCP Tools
- Status: Accepted
- Decision: Register `login_via_token`, `get_keycloak_auth_url`, and `exchange_auth_code` as MCP tools because the underlying logic already exists in `keycloak_auth.py`.
- Reason: Documentation and code were out of sync, and these flows are part of the intended auth surface.
- Consequences:
  - The MCP contract now matches the implemented auth capabilities more closely.
  - `setup_auth_interactive` remains undocumented/deprecated until it actually exists.

## 2026-04-16 - Adopt Repository-Local Agent Context Files
- Status: Accepted
- Decision: Keep shared agent coordination state in versioned files under `docs/agents/` with a root `AGENTS.md` entrypoint.
- Reason: The repository currently lacks a durable handoff protocol, and future agent work needs a predictable read/update contract.
- Consequences:
  - Future tasks should update worklog and handoff metadata consistently.
  - Project-specific context must be maintained alongside code as the architecture evolves.
## 2026-04-16 - Use One Entity-Fields Surface With metaFieldUuid As The Template-Derived Signal
- Status: Accepted
- Decision: Expose a single `save_entity_fields` / `delete_entity_fields` surface for entity field mutations and use `metaFieldUuid` inside each field payload to distinguish template-derived fields.
- Reason: Onto uses the same entity fields endpoint and payload shape for ordinary entity fields and template-derived entity fields, with `metaFieldUuid` as the only semantic differentiator.
- Consequences:
  - The MCP runtime does not add separate wrapper tools for template-derived entity fields.
  - Template field mutations remain a separate surface through `save_template_fields` / `delete_template_fields`.
## 2026-04-17 - Prefer Confirmed Preprod Contract Over Stale OpenAPI For Template Field Saves
- Status: Accepted
- Decision: Use `PATCH /meta/{templateId}/fields` with a raw list payload for template field saves and treat `T_STRING` as the only confirmed `fieldTypeName`.
- Reason: Live preprod evidence showed the generated OpenAPI contract for template field saves was stale and did not match the accepted endpoint or payload semantics.
- Consequences:
  - `save_template_fields` no longer uses the `v2` meta fields endpoint or the wrapped `{"fields": ...}` payload.
  - QA should treat any other `fieldTypeName` as unsupported unless the backend contract is explicitly updated.

## 2026-04-17 - Prefer Confirmed Preprod Contract Over Stale OpenAPI For Entity Field Saves
- Status: Accepted
- Decision: Use `PATCH /entity/{entityId}/fields` with a raw list payload for entity field saves instead of the stale `v2` contract from OpenAPI.
- Reason: Live preprod evidence showed entity field saves are accepted on `/fields` with a raw list payload and return a status/message response.
- Consequences:
  - `save_entity_fields` no longer uses the `v2` entity fields endpoint or the wrapped `{"fields": ...}` payload.
  - QA should validate entity fields against the confirmed `/fields` path before treating any OpenAPI `v2` shape as authoritative.

## 2026-04-17 - Hardcode T_STRING As The Only Exposed MCP Field Type For Now
- Status: Accepted
- Decision: Treat `T_STRING` as the only supported `fieldTypeName` in both entity and template field save tools until Onto confirms additional field types.
- Reason: Live preprod evidence only confirms `T_STRING`, and exposing a broader field-type surface in MCP would advertise unsupported behavior.
- Consequences:
  - MCP field tools inject `fieldTypeName=T_STRING` even when the caller omits it.
  - Any other incoming `fieldTypeName` is rejected at the MCP layer as unsupported.

## 2026-04-17 - Generate Field UUIDs Client-Side When Save Payload Omits Them
- Status: Accepted
- Decision: Generate field identifiers in MCP for both entity fields and template fields when the caller omits `id` or `uuid`.
- Reason: Preprod evidence suggests the backend does not implicitly generate field ids for create requests, and field lifecycle operations depend on those identifiers existing from the start.
- Consequences:
  - `save_entity_fields` injects `id` when absent.
  - `save_template_fields` injects `uuid` when absent.

## 2026-10-29 - Adapt the canonical relation batch operation

- Decision source: owner-approved specification/start package
  `d5c14bb3-34b9-4715-aa18-b0271679e259`, with the controller-verified technical
  binding revision and current package `356a8f13-e6c9-4a8a-bf45-be8479ae6ab5`.
- Expose `create_relations_batch(realm_id, relations)` as one canonical Core
  POST with raw items, exact completed structured results and safe JSON
  operation refusals. Core remains the only owner of item/domain processing.
- A 35-second total deadline (5/25-second connect/read limits), protocol
  cancellation and the existing 60-second outer guard share terminal state.
  Untrustworthy completion reports `outcome_unknown` without results or replay.
- Existing single-relation behavior remains in place. Reverse duplicates and
  in-flight backend completion after an MCP timeout remain accepted limitations.

## 2026-11-02 - Preserve ordinary direct-owner MCP entry

- Decision source: owner's sequential role-entry repair assignment, MCP step.
- Align project intake with **MCP Direct Entry** in onto-docs/main. The role
  assembles direct context from ordinary requests and continues permitted work
  without a caller-authored manifest or acknowledgement-only turn.
- Explicit routed/native assignments retain their exact package/capability;
  runtime-start, public-contract/auth/pagination, deploy/smoke, independence,
  memory/write and no-fallback gates remain mandatory.
- This process correction changes no MCP runtime, public contract, workflow,
  credential handling or accepted/current realm authority.

## 2026-11-05 - Add configurable delegated MCP OAuth

- Decision source: native implementation assignment for approved specification
  package `f1acd520-10d4-4f29-b33f-3c36ee3f80b5`, binding separate specification
  and implementation-start gates. Repository scope is MCP only.
- Keep HTTP API keys and stdio while adding strict issuer-bound JWT validation,
  fresh introspection, explicit read/read-plus-write registration guards and
  subject-preserving Core exchange. No service/key fallback is introduced.
- OAuth session/helper ownership uses MCP-owned transactional PostgreSQL and
  256-bit public session IDs over a stateless OAuth MCP transport. The existing
  key transport and key helper backing remain independent. State maintenance
  fails closed, with fixed lifetimes and unconditional bounded sweeps.
- Confirmation remains conversational guidance without new arguments, pending
  state or universal effects/operation machinery. Tool DTOs and specialized Core
  contracts remain preserved. Provider configuration is a separately applied
  non-secret deliverable, not a live runtime configuration validator.
- Independent review and candidate/PREPROD QA remain required. T1-C and
  fixed-audience ChatGPT interoperability remain accepted, unverified risks;
  local developer checks do not establish deployed behavior.

## 2026-11-06 - Use existing MongoDB for OAuth state

- Decision source: direct owner instruction to replace PostgreSQL with existing
  MongoDB after the separately authorized PREPROD schema preparation (DevOps
  local commit `1cae319`). The owner explicitly defers specification correction
  until implementation is established; the accepted package is not rewritten.
- Store each binding and helper in one document; atomic updates preserve
  first-save timestamps, fixed expiry and revision ordering on standalone MongoDB.
- Require pre-provisioned strict schema, owner/TTL indexes and collection-only
  runtime privileges. Runtime performs no DDL or identity provisioning.
- Keep verified TLS, journaled acknowledged writes and bounded fail-closed
  maintenance. Reconcile cached owners after asynchronous TTL deletion.
- No IAM, PREPROD configuration, rollout, Core or Web UI changes are authorized
  by this code task. Credentials, TLS and backup coverage remain DevOps work.

## 2026-11-07 - Accept the omitted legacy exchange response member

- Decision source: direct owner start ("вперед") after the exact diagnosed
  Keycloak 24.0.1/MCP exchange incompatibility and proposed bounded correction.
- Keycloak 24.0.1's legacy exchange returns a signed Bearer access token without
  `issued_token_type`. Permit that omission for the explicit access-token
  request, preserving signature/issuer/expiry, subject/session, azp and Core
  audience verification. A present contradictory value, including null, fails.
- No credential fallback, provider upgrade, new configuration switch, altered
  authorization scopes or infrastructure change is introduced. Independent
  review and separately authorized PREPROD rollout remain required.

## 2026-12-10 - Expose the shared object journal

- The approved component contract replaces target search and generic AgentMemory
  record lookup with a paged object journal and three record mutations.
- Core owns record order, authorship, status transitions and atomic supersession.
  MCP forwards the page intact and supplies an object target on append when needed.
- Chat messages, shared journal entries and versioned documents have distinct
  write permissions and readback routes. Accepting a document revision requires
  a task that calls for acceptance and authority to accept it.

## 2026-12-31 - Move diagram representations as one batch

- Decision: expose `move_diagram_representations(realm_id, diagram_id, moves)`
  as a diagram write using the canonical Core coordinates batch endpoint.
  Read diagram geometry and directed links from Core. Report unconfirmed
  persistence as `outcome_unknown` and avoid automatic resends.
- Agent guidance requires a preview and conversational confirmation for
  both supplied positions and computed layouts. Core owns access checks and
  atomic persistence.
- Source: approved MCP component of package
  `ae315df7-853a-483d-a295-e762646aa74c`.
