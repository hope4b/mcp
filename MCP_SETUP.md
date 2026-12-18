# Onto MCP Server Setup

## Active Access Model

Stdio accesses Onto through configured `ONTO_API_KEY`. Login/password
authentication is removed.

HTTP callers pass a per-request key on public `/mcp` using either
`X-API-Key` or retained `X-Onto-Api-Key`. Names are ASCII
case-insensitive and values are compared as untrimmed bytes. A single header
is accepted; both are accepted only when their non-empty values are identical.
Empty or SP/HTAB-only, repeated, comma-containing, conflicting, and mixed
Bearer/API-key credentials are rejected before MCP dispatch. Bearer-only
authorization is reserved for a separate OAuth contract and is never treated
as an API key.

Core receives exactly one canonical `X-API-Key`. HTTP does not use server
`ONTO_API_KEY` as a fallback. The legacy inbound name and `Authorization` are
never projected to Core, and legacy header-name environment configuration does
not alter these fixed names. Stdio continues to use configured `ONTO_API_KEY`.

## Required MCP Tools

- `list_available_realms()`
- `list_realm_agents(realm_id)`
- `get_realm_agent(realm_id, slug)`
- `preflight_realm_agent_governance_proposal(realm_id, proposal_artifact_id)`
- `admit_realm_agent(realm_id, candidate)`
- `about_onto(focus="")`
- `search_templates(name_part, realm_id=None, include_children=False, include_parents=False)`
- `search_relation_templates(realm_id, relation_type_name="", meta_ids=None)`
- `search_entities_by_relations(realm_id, searched_meta_ids, predicates=None, include_descendants=True, first=0, offset=100, sort=None)`
- `read_object_agent_memory(realm_id, entity_id, first=0, offset=100)` reads a page of full journal records in Core order.
- `append_object_agent_memory` adds a shared journal record linked to the object.
- `change_agent_memory_record_status(realm_id, record_id, status)` requests a Core status transition.
- `supersede_agent_memory_record` creates an accepted successor with explicit targets.
- `create_memory_artifact_draft(realm_id, artifact_path, artifact_kind, write_mode, body, summary, source_ref, source_context=None, review_destination=None, agent_principal="", targets=None)`
- `get_memory_artifact(realm_id, artifact_id)`
- `get_memory_artifact_by_path(realm_id, artifact_path)`
- `get_own_memory_artifact_draft_by_path(realm_id, artifact_path, agent_principal)`
- `search_memory_artifacts(realm_id, artifact_kind="", write_mode="", artifact_path="", review_destination="", target_kind="", target_id="", query="", first=0, offset=100)`
- `update_memory_artifact_draft(realm_id, artifact_id, body=None, summary=None, review_destination=None, agent_principal="", targets=None)`
- `append_memory_artifact(realm_id, artifact_id, body, source_ref, summary="", source_context=None, agent_principal="")`
- `submit_memory_artifact(realm_id, artifact_id)`
- `accept_memory_artifact(realm_id, artifact_id)`
- `revoke_memory_artifact(realm_id, artifact_id)`
- `supersede_memory_artifact(realm_id, artifact_id, artifact_path, artifact_kind, write_mode, body, summary, source_ref, source_context=None, review_destination=None, agent_principal="", targets=None)`
- `search_objects(realm_id=None, name_filter="", template_uuid="", comment_filter="", load_all=False, first=0, offset=100)`
- `create_realm(name, comment="")`
- `update_realm(realm_id, name, comment="")`
- `delete_realm(realm_id)`
- `save_template(realm_id, name, comment="", template_id="")`
- `create_template(realm_id, name, comment="")`
- `get_template(realm_id, template_id, include_children=False, include_parents=False, name="")`
- `delete_template(realm_id, template_id)`
- `link_template_to_parents(realm_id, child_template_id, parent_template_ids)`
- `unlink_template_from_parents(realm_id, child_template_id, parent_template_ids)`
- `save_entity(realm_id, name, comment="", entity_id="", meta_entity_id="")`
- `save_entities_batch(realm_id, entities)`
- `create_entities_batch(realm_id, entities)`
- `get_entity(realm_id, entity_id, related_diagrams=False, related_entities=False, with_empty_stickers=False, name="")`
- `get_node_chat_messages(realm_id, node_id)`
- `create_node_chat_message(realm_id, node_id, text)`
- `search_entities(realm_id=None, name_filter="", meta_entity_id="", comment_filter="", include_inherited=False, first=0, offset=100)`
- `search_entities_by_fields(realm_id, field_filters, meta_entity_id="", name_filter="", comment_filter="", first=0, offset=100)`
- `search_entities_with_related_meta(realm_id=None, name_filter="", meta_entity_id="", comment_filter="", include_inherited=False, first=0, offset=100)`
- `delete_entity(realm_id, entity_ids, name="")`
- `save_entity_fields(realm_id, entity_id, fields)`
- `delete_entity_fields(realm_id, entity_id, field_ids)`
- `save_template_fields(realm_id, template_id, fields)`
- `delete_template_fields(realm_id, template_id, field_ids)`
- `search_diagrams(realm_id, name_part="", tag_ids=None, first=0, offset=100)`
- `search_context_tags(realm_id, name_part="", first=0, offset=100)`
- `create_context_tag_from_object(realm_id, entity_id)`
- `add_diagram_tag(realm_id, diagram_id, tag_id)`
- `remove_diagram_tag(realm_id, diagram_id, tag_id)`
- `add_existing_nodes_to_diagram(realm_id, diagram_id, nodes)`
- `create_diagram(realm_id, name, comment="")`
- `get_diagram(realm_id, diagram_id)`
- `update_diagram(realm_id, diagram_id, name="", comment="", tag_ids=None)`
- `delete_diagram(realm_id, diagram_id)`
- `create_relation(realm_id, start_entity_id, end_entity_id, relation_type_name, start_role="", end_role="", additional_properties=None)`
- `update_relation(realm_id, start_entity_id, end_entity_id, relation_type_name, start_role="", end_role="", additional_properties=None)`
- `delete_relation(realm_id, start_entity_id, end_entity_id, relation_type_name, name="")`
- `create_meta_relation(realm_id, start_meta_id, end_meta_id, relation_type_name, start_min=0, start_max=1, end_min=0, end_max=1, equal=False)`
- `update_meta_relation(realm_id, start_meta_id, end_meta_id, relation_type_name, start_min=0, start_max=1, end_min=0, end_max=1, equal=False)`
- `delete_meta_relation(realm_id, start_meta_id, end_meta_id, relation_type_name)`

Optional session-state helpers:
- `saveOntoAIThreadID(thread_external_id, ctx)`
- `getOntoAIThreadID(ctx)`

For every proposed realm-agent Constitution, charter, or registry, run
`preflight_realm_agent_governance_proposal` after submit and before creating
an Article 9 approval sheet or collecting positions. Repeat it immediately
before accept against the same proposal id and compare the returned exact
body hash, predecessor and captured submit-time registry evidence with the
sheet. The tool is read-only and does not calculate consensus or authorize a
lifecycle transition.

For an explicit owner instruction to add one absent resident under the exact
accepted/current v2 admission policy, call only
`admit_realm_agent(realm_id, candidate)`. The candidate is a recursively closed
object and its `realm_id` must equal the outer tool argument. Do not add an
admission preflight, confirmation turn, client fingerprint, generic lifecycle
sequence, compatibility parser, or alternate endpoint. Treat
`outcome_unknown` as an ambiguous sent request and retry only the exact same
candidate as directed by `retry_exact_admission`.

## Required Configuration

```json
{
  "mcpServers": {
    "onto-mcp-server": {
      "command": "python",
      "args": ["-m", "onto_mcp.server"],
      "cwd": "/path/to/repo",
      "env": {
        "ONTO_API_BASE": "https://app.ontonet.ru/api/v2/core",
        "ONTO_API_KEY": "replace-with-onto-api-key"
      }
    }
  }
}
```

For HTTP mode add:
- `MCP_TRANSPORT=http`
- `PORT=8080`

Configure the external client with exactly one of:

```text
X-API-Key: <onto-api-key>
X-Onto-Api-Key: <onto-api-key>
```

The second form is retained for existing integrations; no migration is
required. Do not send both unless the raw values are byte-identical, and do
not combine either with `Authorization: Bearer ...`.

`SESSION_STATE_API_KEY` is only required when you use the session-state helper tools.

## PREPROD Verification Gate

The unchanged `mcp-server` delivery contour is not part of this implementation.
After an authorized deployment, `qa-agent` records automated forwarding,
normalization, redaction, credential-matrix, legacy compatibility, and exact
candidate-source/build-image/deployed-image evidence in the corresponding QA
MemoryArtifact. The evidence must include the actual FastMCP version and
target. The pre-change revision
`636577f6375bf4aa3c910ff821bb4083e5c71857` is a tool-contract comparison
baseline, not the candidate source revision.

The owner may run the manual Claude cloud-connector check only after that
artifact contains a positive automated verdict. Record the manual result
separately only as `проверка прошла` or `проверка не прошла`.

## Smoke Checks

```bash
python -c "import onto_mcp.server; print('import-ok')"
```

```bash
python -m onto_mcp.server
```
