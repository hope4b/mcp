from unittest.mock import Mock, patch

import pytest
from requests import Response

from onto_mcp import api_resources


REALM = "10000000-0000-4000-8000-000000000008"
ENTITY = "abcdef00-0000-4000-8000-000000000008"
RECORD = "30000000-0000-4000-8000-000000000008"
OTHER = "40000000-0000-4000-8000-000000000008"
BASE = f"{api_resources.ONTO_API_BASE}/realm/{REALM}"
FIELDS = {
    "memory_kind": "handoff", "title": "Import check", "summary": "Skipped rows",
    "body": "Rows 12 and 19", "reality": "observed", "status": "proposed", "author_kind": "agent",
    "source_kind": "session", "source_ref": "qa-import-check", "source_context": {},
}


@pytest.mark.parametrize("paging", [{}, {"first": 2, "offset": 2}])
def test_read_returns_the_full_ordered_page(paging):
    page = {"first": 0, "offset": 100, **paging, "total": 3, "items": [
        {"id": OTHER, "body": "First", "source_context": {"a": 1}},
        {"id": RECORD, "body": "Second", "author_id": "core-user"},
    ]}
    with patch.object(api_resources, "_request_json", return_value=page) as request:
        result = api_resources.read_object_agent_memory(REALM, ENTITY, **paging)
    request.assert_called_once_with("GET", f"{BASE}/entity/{ENTITY}/agent-memory",
                                    query_params={"first": 0, "offset": 100, **paging})
    assert result == page


@pytest.mark.parametrize("explicit, expected", [
    (None, [{"target_kind": "entity", "target_id": ENTITY, "role": "primary"}]),
    ([{"target_kind": "entity", "target_id": ENTITY.upper(), "role": "related"}],
     [{"target_kind": "entity", "target_id": ENTITY.upper(), "role": "related"}]),
    ([{"target_kind": "realm", "target_id": REALM, "role": "primary"}],
     [{"target_kind": "realm", "target_id": REALM, "role": "primary"},
      {"target_kind": "entity", "target_id": ENTITY, "role": "primary"}]),
])
def test_append_keeps_targets_and_returns_core_record(explicit, expected):
    optional = {"branch_id": "branch", "expires_at": "2027-01-01T00:00:00Z",
                "supersedes": [OTHER], "refs": ["ref"], "tags": ["tag"]}
    response = {"id": RECORD, "author_id": "core-user", **FIELDS, "targets": expected}
    with patch.object(api_resources, "_request_json", return_value=response) as request:
        result = api_resources.append_object_agent_memory(REALM, ENTITY, **FIELDS, targets=explicit, **optional)
    request.assert_called_once_with("POST", f"{BASE}/agent-memory",
                                    json_payload={**FIELDS, **optional, "targets": expected})
    assert result == response


@pytest.mark.parametrize("status", ["accepted", "rejected"])
def test_status_passes_through_requested_transition(status):
    updated = {"id": RECORD, **FIELDS, "status": status}
    with patch.object(api_resources, "_request_json", return_value=updated) as request:
        result = api_resources.change_agent_memory_record_status(REALM, RECORD, status)
    request.assert_called_once_with("POST", f"{BASE}/agent-memory/{RECORD}/status",
                                    json_payload={"status": status})
    assert result == updated


def test_status_conflict_uses_bounded_public_error():
    response = Response()
    response.status_code = 409
    response.reason = "Conflict"
    response._content = b'{"code":"UNKNOWN_AGENT_PRINCIPAL","message":"private diagnostic"}'
    with patch.object(api_resources, "_request_with_canonical_auth", return_value=response) as request:
        result = api_resources.change_agent_memory_record_status(REALM, RECORD, "proposed")
    assert request.call_count == 1
    assert result == "Onto API error 409."


def test_supersede_uses_one_call_with_path_predecessor_and_preserves_links():
    successor = {**FIELDS, "status": "accepted",
                 "targets": [{"target_kind": "entity", "target_id": ENTITY, "role": "evidence"}],
                 "supersedes": [OTHER, OTHER]}
    created = {**successor, "id": OTHER, "author_id": "core-user", "supersedes": [RECORD, OTHER]}
    with patch.object(api_resources, "_request_json", return_value=created) as request:
        assert api_resources.supersede_agent_memory_record(REALM, RECORD, **successor) == created
    request.assert_called_once_with("POST", f"{BASE}/agent-memory/{RECORD}/supersede", json_payload=successor)


def test_invalid_uuids_do_not_reach_core(monkeypatch):
    request = Mock(side_effect=AssertionError("invalid scope reached Core"))
    monkeypatch.setattr(api_resources, "_request_json", request)
    assert "UUID" in api_resources.read_object_agent_memory(REALM, "bad")
    assert "UUID" in api_resources.append_object_agent_memory("bad", ENTITY, **FIELDS)
    assert "UUID" in api_resources.change_agent_memory_record_status(REALM, "bad", "accepted")
    request.assert_not_called()
