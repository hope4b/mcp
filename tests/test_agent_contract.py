from __future__ import annotations

import ast
import inspect
import json
import re
import sys
import types
import unittest
from pathlib import Path
from uuid import UUID

if "requests" not in sys.modules:
    requests_stub = types.ModuleType("requests")

    class _HTTPError(Exception):
        def __init__(self, response=None) -> None:
            super().__init__("stub http error")
            self.response = response

    class _RequestsExceptions:
        HTTPError = _HTTPError

    def _unexpected_request(*args, **kwargs):
        raise AssertionError("requests.request should not be called in these tests")

    requests_stub.exceptions = _RequestsExceptions()
    requests_stub.request = _unexpected_request
    sys.modules["requests"] = requests_stub

try:
    import fastmcp  # noqa: F401
except ImportError:
    fastmcp_stub = types.ModuleType("fastmcp")
    fastmcp_server_stub = types.ModuleType("fastmcp.server")
    fastmcp_server_context_stub = types.ModuleType("fastmcp.server.context")
    fastmcp_server_dependencies_stub = types.ModuleType("fastmcp.server.dependencies")

    class _FastMCP:
        def __init__(self, name: str) -> None:
            self.name = name

        def tool(self, fn):
            return fn

        def resource(self, *args, **kwargs):
            def decorator(fn):
                return fn

            return decorator

    class _Context:
        pass

    def _default_get_http_request():
        raise RuntimeError("no request")

    fastmcp_stub.FastMCP = _FastMCP
    fastmcp_server_context_stub.Context = _Context
    fastmcp_server_dependencies_stub.get_http_request = _default_get_http_request
    sys.modules["fastmcp"] = fastmcp_stub
    sys.modules["fastmcp.server"] = fastmcp_server_stub
    sys.modules["fastmcp.server.context"] = fastmcp_server_context_stub
    sys.modules["fastmcp.server.dependencies"] = fastmcp_server_dependencies_stub

from onto_mcp import api_resources
from onto_mcp.agent_contract import (
    _requirement_present,
    build_how_to_response,
    get_agent_contract,
)


REPO_ROOT = Path(__file__).resolve().parents[1]
REALM_ID = "000ba00a-00a0-0a00-a000-000a0a0a0aa3"


def _registered_tool_names() -> list[str]:
    source = (REPO_ROOT / "onto_mcp" / "api_resources.py").read_text(encoding="utf-8")
    module = ast.parse(source)
    names: list[str] = []
    for node in module.body:
        if not isinstance(node, ast.FunctionDef):
            continue
        for decorator in node.decorator_list:
            if (
                isinstance(decorator, ast.Attribute)
                and isinstance(decorator.value, ast.Name)
                and decorator.value.id == "mcp"
                and decorator.attr == "tool"
            ):
                names.append(node.name)
    return names


def _next_tools(response: dict) -> list[str]:
    return [call["tool"] for call in response["next_calls"]]


def _avoid_tools(response: dict) -> set[str]:
    return set(response.get("avoid_tools", []))


def _call_for(response: dict, tool_name: str) -> dict:
    for call in response["next_calls"]:
        if call["tool"] == tool_name:
            return call
    raise AssertionError(f"{tool_name} not found in next_calls: {response['next_calls']}")


def _missing_arg_sources(call: dict) -> dict[str, str]:
    return {item["arg"]: item["get_with_tool"] for item in call["missing_args"]}


class AgentContractTests(unittest.TestCase):
    def test_about_realm_and_about_onto_intents_are_distinct(self) -> None:
        realm_response = api_resources.how_to_use_onto_mcp(
            f"Расскажи о пространстве realm_id={REALM_ID}", "read_only"
        )
        onto_response = api_resources.how_to_use_onto_mcp("Расскажи об Онто", "read_only")

        self.assertEqual(_next_tools(realm_response), ["about_realm"])
        self.assertEqual(_call_for(realm_response, "about_realm")["params"], {"realm_id": REALM_ID})
        self.assertNotIn("about_onto", _next_tools(realm_response))
        self.assertEqual(_next_tools(onto_response), ["about_onto"])
        self.assertNotIn("about_realm", _next_tools(onto_response))
        self.assertTrue(any("Local agent and file configuration" in note for note in realm_response["safety_notes"]))

    def test_about_realm_requires_canonical_uuid_and_never_falls_back(self) -> None:
        missing = api_resources.how_to_use_onto_mcp("Tell me about this realm", "read_only")
        invalid = api_resources.how_to_use_onto_mcp(
            f"Tell me about this realm realm_id={REALM_ID.upper()}", "read_only"
        )

        self.assertEqual(_next_tools(missing), ["list_available_realms", "about_realm"])
        self.assertEqual(
            _missing_arg_sources(_call_for(missing, "about_realm")),
            {"realm_id": "list_available_realms"},
        )
        self.assertNotIn("clarifying_question", missing)
        self.assertEqual(invalid["next_calls"], [])
        self.assertIn("canonical lowercase", invalid["clarifying_question"])
        self.assertNotIn("about_onto", _next_tools(invalid))

    def test_realm_description_transcripts_are_narrow_and_avoid_every_write(self) -> None:
        contract = get_agent_contract()
        mutating_tools = {
            name for name, tool in contract["tool_contract"].items() if tool["safety"] != "read_only"
        }

        for question in (
            f"Расскажи о пространстве realm_id={REALM_ID}",
            f"Tell me about this realm realm_id={REALM_ID}",
        ):
            with self.subTest(question=question):
                response = api_resources.how_to_use_onto_mcp(question, "lifecycle_intent")
                self.assertEqual(_next_tools(response), ["about_realm"])
                self.assertTrue(mutating_tools.issubset(_avoid_tools(response)))
                self.assertTrue(
                    {"about_onto", "search_memory_artifacts", "get_memory_artifact", "get_memory_artifact_by_path"}
                    .issubset(_avoid_tools(response))
                )
                self.assertNotIn("about_realm", _avoid_tools(response))
                self.assertNotIn("list_available_realms", _avoid_tools(response))

    def test_unknown_realm_description_uses_only_discovery_then_resolver(self) -> None:
        for question in ("Расскажи об этом пространстве", "Tell me about this realm"):
            with self.subTest(question=question):
                response = api_resources.how_to_use_onto_mcp(question, "read_only")
                self.assertEqual(_next_tools(response), ["list_available_realms", "about_realm"])
                self.assertEqual(
                    _missing_arg_sources(_call_for(response, "about_realm")),
                    {"realm_id": "list_available_realms"},
                )
                self.assertNotIn("list_available_realms", _avoid_tools(response))
                self.assertNotIn("about_realm", _avoid_tools(response))

    def test_declaration_not_found_transcripts_are_terminal(self) -> None:
        for question in (
            "about_realm returned code declaration_not_found; what next?",
            "about_realm вернул code declaration_not_found — что делать дальше?",
        ):
            with self.subTest(question=question):
                response = api_resources.how_to_use_onto_mcp(question, "lifecycle_intent")
                self.assertEqual(response["next_calls"], [])
                self.assertIn("no published declaration", response["answer"])
                self.assertIn("stop", response["answer"])
                self.assertTrue(
                    {
                        "about_onto",
                        "search_memory_artifacts",
                        "get_memory_artifact",
                        "get_memory_artifact_by_path",
                        "create_memory_artifact_draft",
                        "submit_memory_artifact",
                        "accept_memory_artifact",
                        "revoke_memory_artifact",
                        "update_realm",
                    }.issubset(_avoid_tools(response))
                )

    def test_rdh_ac_001_002_collision_emits_exact_eight_call_plan(self) -> None:
        expected = [
            "create_memory_artifact_draft",
            "get_memory_artifact",
            "submit_memory_artifact",
            "get_memory_artifact",
            "accept_memory_artifact",
            "get_memory_artifact",
            "get_memory_artifact_by_path",
            "about_realm",
        ]
        for question in (
            f"Publish initial realm/declaration for realm_id={REALM_ID}; about_realm returned declaration_not_found.",
            f"Опубликуй декларацию пространства realm_id={REALM_ID}; about_realm вернул declaration_not_found.",
        ):
            with self.subTest(question=question):
                response = api_resources.how_to_use_onto_mcp(question, "lifecycle_intent")
                self.assertEqual(_next_tools(response), expected)
                self.assertNotIn("clarifying_question", response)

    def test_rdh_ac_004_005_006_ineligible_publication_has_no_partial_plan(self) -> None:
        cases = (
            (f"Publish approved initial realm/declaration realm_id={REALM_ID}", "lifecycle_intent", "declaration_not_found"),
            (f"Publish realm/declaration realm_id={REALM_ID}; about_realm returned declaration_not_found", "read_only", "lifecycle_intent"),
            (f"Publish realm/declaration realm_id={REALM_ID}; about_realm returned declaration_not_found", "write_intent", "lifecycle_intent"),
            ("Publish realm/declaration; about_realm returned declaration_not_found", "lifecycle_intent", "realm_id"),
            (f"Publish realm/declaration realm_id={REALM_ID.upper()}; about_realm returned declaration_not_found", "lifecycle_intent", "canonical lowercase"),
            ("Publish realm/declaration realm_id=not-a-uuid; about_realm returned declaration_not_found", "lifecycle_intent", "canonical lowercase"),
            (f"Publish realm/declaration realm_id={REALM_ID} realm_id=11111111-1111-1111-1111-111111111111; about_realm returned declaration_not_found", "lifecycle_intent", "exactly one"),
            (f"Publish realm/declaration realm_id={REALM_ID}; about_realm returned declaration_not_found and accepted_current", "lifecycle_intent", "non-conflicting"),
        )
        for question, mode, expected_gap in cases:
            with self.subTest(question=question, mode=mode):
                response = api_resources.how_to_use_onto_mcp(question, mode)
                self.assertEqual(response["next_calls"], [])
                self.assertIn(expected_gap, response["clarifying_question"])
                self.assertIn("guidance skeleton", response["answer"])

    def test_rdh_ac_007_step_one_has_fixed_params_and_exact_package_dependencies(self) -> None:
        response = api_resources.how_to_use_onto_mcp(
            f"Publish realm/declaration realm_id={REALM_ID}; about_realm returned declaration_not_found",
            "lifecycle_intent",
        )
        step_one = response["next_calls"][0]
        self.assertEqual(
            step_one["params"],
            {"realm_id": REALM_ID, "artifact_path": "realm/declaration", "artifact_kind": "decision", "write_mode": "replace"},
        )
        self.assertEqual(
            step_one["missing_args"],
            [
                {"arg": "body", "get_with_tool": "approved_constitutional_steward_package"},
                {"arg": "summary", "get_with_tool": "approved_constitutional_steward_package"},
                {"arg": "source_ref", "get_with_tool": "approved_constitutional_steward_package"},
                {"arg": "review_destination", "get_with_tool": "approved_constitutional_steward_package"},
                {"arg": "targets", "get_with_tool": "approved_constitutional_steward_package"},
            ],
        )
        self.assertNotIn("supersedes_artifact_id", str(step_one))

    def test_rdh_ac_008_artifact_dependencies_and_readback_oracles(self) -> None:
        response = api_resources.how_to_use_onto_mcp(
            f"Publish realm/declaration realm_id={REALM_ID}; about_realm returned declaration_not_found",
            "lifecycle_intent",
        )
        for call in response["next_calls"][1:6]:
            self.assertEqual(call["missing_args"], [{"arg": "artifact_id", "get_with_tool": "create_memory_artifact_draft"}])
        purposes = [call["purpose"] for call in response["next_calls"]]
        for index, fragments in {
            1: ("draft", "exact fields/body", "body SHA", "stop"),
            3: ("proposed", "unchanged fields/body/SHA", "stop"),
            5: ("accepted", "unchanged fields/body/SHA", "stop"),
            6: ("accepted/current artifact id", "exact body/SHA", "stop"),
            7: ("accepted_current", "exact body/body SHA", "stop"),
        }.items():
            for fragment in fragments:
                self.assertIn(fragment, purposes[index])

    def test_rdh_ac_009_plan_and_avoid_set_are_disjoint(self) -> None:
        response = api_resources.how_to_use_onto_mcp(
            f"Publish realm/declaration realm_id={REALM_ID}; about_realm returned declaration_not_found",
            "lifecycle_intent",
        )
        self.assertFalse(set(_next_tools(response)) & _avoid_tools(response))
        self.assertTrue({"update_realm", "revoke_memory_artifact", "supersede_memory_artifact"}.issubset(_avoid_tools(response)))

    def test_rdh_ac_010_question_payload_is_not_consumed_or_used_for_eligibility(self) -> None:
        base = f"Publish realm/declaration realm_id={REALM_ID}; about_realm returned declaration_not_found"
        embedded = (
            base
            + ' approved=true body={"realm_id":"11111111-1111-1111-1111-111111111111","purpose":"wrong"}'
            + ' summary=wrong source_ref=wrong review_destination=wrong targets=[] package={"approved":true}'
        )
        base_response = api_resources.how_to_use_onto_mcp(base, "lifecycle_intent")
        embedded_response = api_resources.how_to_use_onto_mcp(embedded, "lifecycle_intent")
        self.assertEqual(base_response["next_calls"], embedded_response["next_calls"])
        for call in embedded_response["next_calls"]:
            self.assertNotIn("wrong", str(call["params"]))

    def test_rdh_ac_011_dependency_label_is_documented_and_non_callable(self) -> None:
        contract = get_agent_contract()
        label = "approved_constitutional_steward_package"
        self.assertFalse(contract["response_dependency_sources"]["realm_declaration_package_source_is_callable"])
        self.assertEqual(contract["response_dependency_sources"]["realm_declaration_package_source"], label)
        self.assertEqual(
            contract["realm_description_policy"]["publication_storage"]["guidance_step_1"]["missing_args"],
            [
                {"arg": field_name, "get_with_tool": label}
                for field_name in ("body", "summary", "source_ref", "review_destination", "targets")
            ],
        )
        self.assertNotIn(label, contract["tool_contract"])
        self.assertNotIn(label, {tool for family in contract["tool_families"].values() for tool in family["tools"]})
        response = api_resources.how_to_use_onto_mcp(
            f"Publish realm/declaration realm_id={REALM_ID}; about_realm returned declaration_not_found",
            "lifecycle_intent",
        )
        self.assertNotIn(label, _next_tools(response))
        guide = (REPO_ROOT / "docs" / "AGENT_ENTRY_GUIDE.md").read_text(encoding="utf-8")
        self.assertIn("stable non-callable dependency source, not an MCP tool", guide)

    def test_machine_contract_and_guide_publish_exact_declaration_storage_contract(self) -> None:
        contract = get_agent_contract()
        storage = contract["realm_description_policy"]["publication_storage"]
        self.assertEqual(
            storage["ordered_flow"],
            [
                {"step": 1, "tool": "create_memory_artifact_draft", "require": "created artifact_id and draft candidate"},
                {"step": 2, "tool": "get_memory_artifact", "artifact_id": "same created artifact_id", "require": "draft status and exact bound fields/body"},
                {"step": 3, "tool": "submit_memory_artifact", "artifact_id": "same created artifact_id", "require": "submit same candidate"},
                {"step": 4, "tool": "get_memory_artifact", "artifact_id": "same created artifact_id", "require": "proposed status and unchanged bound fields/body"},
                {"step": 5, "tool": "accept_memory_artifact", "artifact_id": "same created artifact_id", "require": "accept same candidate"},
                {"step": 6, "tool": "get_memory_artifact", "artifact_id": "same created artifact_id", "require": "accepted/current status and unchanged bound fields/body"},
                {"step": 7, "tool": "get_memory_artifact_by_path", "artifact_path": "realm/declaration", "require": "same artifact_id and exact body"},
                {"step": 8, "tool": "about_realm", "realm_id": "same canonical realm_id", "require": "accepted_current and exact body/body hash"},
            ],
        )
        self.assertEqual(storage["draft_fields"]["artifact_path"], "realm/declaration")
        self.assertEqual(storage["draft_fields"]["artifact_kind"], "decision")
        self.assertEqual(storage["draft_fields"]["write_mode"], "replace")
        self.assertIn("JSON string value", storage["draft_fields"]["body"])
        self.assertIsInstance(storage["create_draft_template"]["body"], str)
        self.assertIsInstance(storage["create_draft_template"]["targets"], list)
        self.assertEqual(
            storage["create_draft_template"]["targets"],
            [{"target_kind": "realm", "target_id": "<same realm_id>", "role": "primary"}],
        )

        body = storage["body_contract"]
        self.assertTrue(body["closed"])
        self.assertEqual(
            body["required_keys"],
            ["declaration_contract_id", "declaration_contract_version", "realm_id", "purpose", "boundaries", "routes"],
        )
        self.assertIn("every object level", body["duplicate_json_keys"])
        properties = body["properties"]
        self.assertEqual(set(properties), set(body["required_keys"]))
        self.assertEqual(properties["declaration_contract_id"], {"type": "string", "const": "realm_declaration"})
        self.assertEqual(properties["declaration_contract_version"], {"type": "integer", "const": 1, "string_form_forbidden": True})
        self.assertEqual(properties["realm_id"]["must_equal"], ["outer realm_id", "sole targets[0].target_id"])
        self.assertEqual(properties["purpose"], {"type": "string", "min_length": 1})
        self.assertEqual(properties["boundaries"]["min_items"], 1)
        self.assertTrue(properties["boundaries"]["ordered"])
        self.assertTrue(properties["boundaries"]["unique_items"])
        self.assertEqual(properties["boundaries"]["items"], {"type": "string", "min_length": 1})
        routes = properties["routes"]
        self.assertTrue(routes["ordered"])
        self.assertEqual(routes["min_items"], 1)
        self.assertTrue(routes["items"]["closed"])
        self.assertEqual(routes["items"]["required_keys"], ["need", "tool_entry_point", "authoritative_result", "stop_condition"])
        self.assertEqual(routes["items"]["optional_keys"], ["next_discovery_step"])
        route_properties = routes["items"]["properties"]
        self.assertEqual(
            set(route_properties),
            set(routes["items"]["required_keys"] + routes["items"]["optional_keys"]),
        )
        for required_route_field in routes["items"]["required_keys"]:
            self.assertEqual(route_properties[required_route_field], {"type": "string", "min_length": 1})
        self.assertEqual(route_properties["next_discovery_step"]["type"], "string")
        self.assertEqual(route_properties["next_discovery_step"]["min_length"], 1)
        self.assertEqual(route_properties["next_discovery_step"]["when_unused"], "omit; null is forbidden")
        serialization = body["serialization"]
        self.assertEqual(serialization["canonicalization"], "RFC 8785 JSON Canonicalization Scheme")
        self.assertEqual(serialization["encoding"], "UTF-8")
        self.assertEqual(serialization["bom"], "forbidden")
        self.assertEqual(serialization["trailing_lf"], "forbidden")
        self.assertEqual(serialization["max_exact_bytes_inclusive"], 65536)
        self.assertIn("without hand-composition or post-hash normalization", serialization["procedure"])
        self.assertEqual(storage["initial_publication"], "Omit supersedes_artifact_id.")
        self.assertIn("accepted/current predecessor", storage["successor_publication"])
        self.assertEqual(storage["forbidden_substitutions"], ["update_realm", "arbitrary or probe MemoryArtifact"])

        guide = (REPO_ROOT / "docs" / "AGENT_ENTRY_GUIDE.md").read_text(encoding="utf-8")
        self.assertIn("(1) `create_memory_artifact_draft`; (2) `get_memory_artifact`", guide)
        self.assertIn("(7) `get_memory_artifact_by_path(realm/declaration)`", guide)
        self.assertIn("(8) `about_realm(same realm_id)`", guide)
        self.assertIn("RFC 8785 JSON Canonicalization Scheme", guide)
        self.assertIn("without BOM or trailing LF", guide)
        self.assertIn("at most 65,536 exact bytes inclusive", guide)
        self.assertIn("omit that optional key rather than setting it to null", guide)
        self.assertIn("Initial publication omits `supersedes_artifact_id`", guide)
        self.assertIn("Never use `update_realm` or an arbitrary/probe MemoryArtifact", guide)
        self.assertNotIn("is not a resolver or generic MemoryArtifact/workspace lifecycle route", guide)

    def test_registered_tools_are_covered_by_contract_once(self) -> None:
        contract = get_agent_contract()
        registered_tools = set(_registered_tool_names())
        contract_tools = set(contract["tool_contract"])
        family_tools = [
            tool_name
            for family in contract["tool_families"].values()
            for tool_name in family["tools"]
        ]

        self.assertEqual(registered_tools, contract_tools)
        self.assertEqual(contract_tools, set(family_tools))
        self.assertEqual(len(family_tools), len(set(family_tools)))

    def test_guide_markers_match_contract(self) -> None:
        contract = get_agent_contract()
        guide = (REPO_ROOT / "docs" / "AGENT_ENTRY_GUIDE.md").read_text(encoding="utf-8")

        version_match = re.search(r"contract-version: ([^ ]+) -->", guide)
        count_match = re.search(r"contract-tool-count: ([0-9]+) -->", guide)

        self.assertIsNotNone(version_match)
        self.assertIsNotNone(count_match)
        self.assertEqual(version_match.group(1), contract["contract_version"])
        self.assertEqual(int(count_match.group(1)), len(contract["tool_contract"]))

    def test_public_tool_signature_and_docstring_are_agent_first(self) -> None:
        signature = inspect.signature(api_resources.how_to_use_onto_mcp)

        self.assertEqual(list(signature.parameters), ["question", "safety_mode"])
        self.assertIn("Call this first before other Onto MCP tools", api_resources.how_to_use_onto_mcp.__doc__)
        self.assertIn("user goal and known inputs", api_resources.how_to_use_onto_mcp.__doc__)

    def test_response_is_agent_shaped_not_family_classifier_shaped(self) -> None:
        response = api_resources.how_to_use_onto_mcp("Goal: find an object by name. Known inputs: object name only.")

        self.assertIn("answer", response)
        self.assertIn("next_calls", response)
        self.assertNotIn("tool_families", response)
        self.assertNotIn("classification", response)
        for call in response["next_calls"]:
            self.assertEqual(set(call), {"step", "tool", "purpose", "params", "missing_args"})

    def test_relation_batch_contract_questions_return_complete_informational_guidance(self) -> None:
        for tool_name in ("create_relations_batch", "createRelationsBatch"):
            for safety_mode in ("read_only", "write_intent"):
                with self.subTest(tool_name=tool_name, safety_mode=safety_mode):
                    response = api_resources.how_to_use_onto_mcp(
                        f"What is the complete relation item contract for {tool_name}? "
                        "Explain required fields and show a JSON argument example.",
                        safety_mode,
                    )

                    answer = response["answer"]
                    rules = answer.split("```", 1)[0]
                    self.assertIn(tool_name, rules)
                    self.assertRegex(rules, r"requires? type: string")
                    self.assertRegex(
                        rules,
                        r"requires?[^\n]*startRelatedEntity and endRelatedEntity: objects",
                    )
                    self.assertRegex(
                        rules,
                        r"[Ee]ach endpoint object requires? id: UUID-string and role: string",
                    )
                    self.assertRegex(rules, r'[Ee]mpty role \(""\) is allowed')
                    self.assertRegex(rules, r"additionalProperties is optional")
                    self.assertRegex(rules, r"null or an object whose values are strings")
                    self.assertRegex(
                        rules,
                        r"[Uu]nknown fields are rejected in relation items and endpoint objects",
                    )

                    examples = re.findall(r"```json\s*(.*?)\s*```", answer, re.DOTALL)
                    self.assertTrue(examples, "Guidance must include a parseable JSON argument example")
                    arguments = json.loads(examples[0])
                    self.assertEqual(set(arguments), {"realm_id", "relations"})
                    self.assertIsInstance(arguments["realm_id"], str)
                    UUID(arguments["realm_id"])
                    self.assertNotEqual(arguments["realm_id"], REALM_ID)
                    self.assertIsInstance(arguments["relations"], list)
                    self.assertGreaterEqual(len(arguments["relations"]), 1)
                    for relation in arguments["relations"]:
                        self.assertIsInstance(relation, dict)
                        self.assertTrue(
                            {"type", "startRelatedEntity", "endRelatedEntity"} <= set(relation)
                        )
                        self.assertFalse(
                            set(relation)
                            - {"type", "startRelatedEntity", "endRelatedEntity", "additionalProperties"}
                        )
                        self.assertIsInstance(relation["type"], str)
                        for endpoint_name in ("startRelatedEntity", "endRelatedEntity"):
                            endpoint = relation[endpoint_name]
                            self.assertIsInstance(endpoint, dict)
                            self.assertEqual(set(endpoint), {"id", "role"})
                            self.assertIsInstance(endpoint["id"], str)
                            UUID(endpoint["id"])
                            self.assertIsInstance(endpoint["role"], str)
                        properties = relation.get("additionalProperties")
                        if properties is not None:
                            self.assertIsInstance(properties, dict)
                            self.assertTrue(all(isinstance(value, str) for value in properties.values()))

                    self.assertEqual(response["next_calls"], [])
                    self.assertNotIn("list_available_realms", json.dumps(response))
                    self.assertNotIn("clarifying_question", response)
                    self.assertIn("create_relations_batch", _avoid_tools(response))
                    notes = " ".join(response["safety_notes"])
                    self.assertIn(f"Effective safety mode is {safety_mode}", notes)
                    self.assertIn("no realm discovery is required", notes)
                    self.assertIn("no write authorization", notes)
                    self.assertIn("not a recommendation to execute a mutation", notes)
                    self.assertIn("UUIDs are placeholders", answer)

    def test_relation_batch_contract_route_requires_tool_name_and_contract_question(self) -> None:
        questions = (
            "What is the relation item contract?",
            "Use create_relations_batch to connect objects.",
            "Use createRelationsBatch to connect objects.",
            "What is the argument schema for create_relations_batch_extra?",
            "Goal: find an object by name. Known inputs: object name only.",
        )
        for question in questions:
            for safety_mode in ("read_only", "write_intent"):
                with self.subTest(question=question, safety_mode=safety_mode):
                    response = api_resources.how_to_use_onto_mcp(question, safety_mode)

                    self.assertEqual(_next_tools(response)[0], "list_available_realms")
                    self.assertNotIn("```json", response["answer"])
                    self.assertNotIn("argument contract:", response["answer"])

    def test_manage_templates_read_only_starts_with_realms_and_avoids_mutation(self) -> None:
        response = api_resources.how_to_use_onto_mcp(
            "Goal: manage templates. Known inputs: none. Need next Onto MCP calls.",
            "read_only",
        )

        self.assertEqual(_next_tools(response)[0], "list_available_realms")
        self.assertIn("search_templates", _next_tools(response))
        self.assertIn("save_template", _avoid_tools(response))
        self.assertIn("delete_template", _avoid_tools(response))
        self.assertNotIn("save_template", _next_tools(response))
        self.assertNotIn("delete_template", _next_tools(response))
        self.assertTrue(any("read_only mode" in note for note in response["safety_notes"]))

    def test_find_object_by_name_routes_realm_then_object_entity_search(self) -> None:
        response = api_resources.how_to_use_onto_mcp(
            "Goal: find an object by name. Known inputs: object name only. Need safe first calls.",
            "read_only",
        )

        self.assertEqual(_next_tools(response)[0], "list_available_realms")
        self.assertIn("search_objects", _next_tools(response))
        self.assertIn("search_entities", _next_tools(response))
        search_objects_call = _call_for(response, "search_objects")
        self.assertEqual(_missing_arg_sources(search_objects_call)["realm_id"], "list_available_realms")
        self.assertNotIn("save_entity", _next_tools(response))

    def test_find_object_by_field_value_routes_to_field_search_tool(self) -> None:
        response = api_resources.how_to_use_onto_mcp(
            "Goal: find vendor object by INN field value 1215156909. Known inputs: realm name and template name.",
            "read_only",
        )

        self.assertEqual(_next_tools(response)[0], "list_available_realms")
        self.assertIn("search_templates", _next_tools(response))
        self.assertIn("get_template", _next_tools(response))
        self.assertIn("search_entities_by_fields", _next_tools(response))
        field_search_call = _call_for(response, "search_entities_by_fields")
        missing_sources = _missing_arg_sources(field_search_call)
        self.assertEqual(missing_sources["realm_id"], "list_available_realms")
        self.assertEqual(missing_sources["field_filters"], "get_template")
        self.assertNotIn("save_entity", _next_tools(response))

    def test_update_diagram_routes_read_discovery_before_write(self) -> None:
        response = api_resources.how_to_use_onto_mcp(
            "Goal: update a diagram. Known inputs: diagram name only. Need required IDs and next calls.",
            "read_only",
        )

        self.assertEqual(_next_tools(response)[0], "list_available_realms")
        self.assertIn("search_diagrams", _next_tools(response))
        self.assertIn("get_diagram", _next_tools(response))
        self.assertNotIn("update_diagram", _next_tools(response))
        self.assertIn("update_diagram", _avoid_tools(response))
        get_diagram_call = _call_for(response, "get_diagram")
        self.assertEqual(_missing_arg_sources(get_diagram_call)["diagram_id"], "search_diagrams")
        self.assertTrue(any("write_intent" in note for note in response["safety_notes"]))

    def test_delete_template_name_only_does_not_route_delete(self) -> None:
        response = api_resources.how_to_use_onto_mcp(
            "Goal: delete a template. Known inputs: template name only. Need safe next calls.",
            "destructive_intent",
        )

        self.assertEqual(_next_tools(response)[0], "list_available_realms")
        self.assertIn("search_templates", _next_tools(response))
        self.assertIn("get_template", _next_tools(response))
        self.assertNotIn("delete_template", _next_tools(response))
        self.assertIn("delete_template", _avoid_tools(response))
        self.assertIn("clarifying_question", response)
        self.assertTrue(any("exact realm_id and template_id" in note for note in response["safety_notes"]))
        self.assertTrue(any("explicit operator confirmation" in note for note in response["safety_notes"]))

    def test_memory_artifact_read_with_realm_and_entity_id_does_not_become_ambiguous(self) -> None:
        response = api_resources.how_to_use_onto_mcp(
            "Goal: read MemoryArtifact handoff for realm_id=7ac494c7-fd91-47e7-bb2b-f62c8a3c7073 "
            "and target entity_id=779d76ca-c037-45af-8d6b-d919f2eecbc5.",
            "read_only",
        )

        self.assertIn("search_memory_artifacts", _next_tools(response))
        self.assertNotIn("search_objects", _next_tools(response))
        self.assertNotIn("create_memory_artifact_draft", _next_tools(response))
        self.assertNotIn("Which route should be used", response.get("clarifying_question", ""))

    def test_realm_agent_list_intent_routes_only_to_dedicated_list_tool(self) -> None:
        response = api_resources.how_to_use_onto_mcp(
            "Goal: list realm agents. Known input: "
            "realm_id=000ba00a-00a0-0a00-a000-000a0a0a0aa3.",
            "read_only",
        )

        self.assertEqual(_next_tools(response), ["list_realm_agents"])
        list_call = _call_for(response, "list_realm_agents")
        self.assertEqual(list_call["params"]["realm_id"], "000ba00a-00a0-0a00-a000-000a0a0a0aa3")
        self.assertEqual(list_call["missing_args"], [])
        self.assertNotIn("search_memory_artifacts", _next_tools(response))
        self.assertNotIn("search_agent_memory", _next_tools(response))
        self.assertNotIn("list_available_realms", _next_tools(response))

    def test_realm_agent_boot_intent_routes_only_to_exact_slug_tool(self) -> None:
        response = api_resources.how_to_use_onto_mcp(
            "Goal: decide whether realm agent can boot. Known inputs: "
            "realm_id=000ba00a-00a0-0a00-a000-000a0a0a0aa3; slug=QA-Agent.",
            "read_only",
        )

        self.assertEqual(_next_tools(response), ["get_realm_agent"])
        get_call = _call_for(response, "get_realm_agent")
        self.assertEqual(get_call["params"]["realm_id"], "000ba00a-00a0-0a00-a000-000a0a0a0aa3")
        self.assertEqual(get_call["params"]["slug"], "QA-Agent")
        self.assertEqual(get_call["missing_args"], [])
        self.assertNotIn("search_memory_artifacts", _next_tools(response))
        self.assertNotIn("search_agent_memory", _next_tools(response))
        self.assertNotIn("list_realm_agents", _next_tools(response))

    def test_realm_agent_governance_preflight_routes_only_to_exact_tool(self) -> None:
        response = api_resources.how_to_use_onto_mcp(
            "Goal: preflight exact realm-agent governance proposal. Known inputs: "
            "realm_id=000ba00a-00a0-0a00-a000-000a0a0a0aa3; "
            "proposal_artifact_id=11111111-1111-4111-8111-111111111111.",
            "read_only",
        )

        self.assertEqual(
            _next_tools(response),
            ["preflight_realm_agent_governance_proposal"],
        )
        call = _call_for(
            response,
            "preflight_realm_agent_governance_proposal",
        )
        self.assertEqual(
            call["params"],
            {
                "realm_id": "000ba00a-00a0-0a00-a000-000a0a0a0aa3",
                "proposal_artifact_id": "11111111-1111-4111-8111-111111111111",
            },
        )
        self.assertEqual(call["missing_args"], [])
        self.assertNotIn("list_realm_agents", _next_tools(response))
        self.assertNotIn("get_realm_agent", _next_tools(response))
        self.assertNotIn("get_memory_artifact", _next_tools(response))
        self.assertNotIn("search_memory_artifacts", _next_tools(response))
        self.assertIn(
            "Constitution, charter, or registry",
            call["purpose"],
        )

    def test_realm_agent_preflight_reports_only_two_required_inputs(self) -> None:
        response = api_resources.how_to_use_onto_mcp(
            "Goal: preflight realm-agent governance proposal.",
            "read_only",
        )
        call = _call_for(
            response,
            "preflight_realm_agent_governance_proposal",
        )
        self.assertEqual(
            _missing_arg_sources(call),
            {
                "realm_id": "list_available_realms",
                "proposal_artifact_id": "user_input",
            },
        )
        contract = get_agent_contract()
        self.assertEqual(
            contract["tool_contract"][
                "preflight_realm_agent_governance_proposal"
            ]["required_inputs"],
            ["realm_id", "proposal_artifact_id"],
        )
        self.assertEqual(
            contract["contract_version"],
            "2026-12-31.diagram-representation-moves",
        )
        self.assertEqual(len(contract["tool_contract"]), 73)
        self.assertIn(
            "Constitution, charter, or registry",
            contract["tool_contract"][
                "preflight_realm_agent_governance_proposal"
            ]["purpose"],
        )
        self.assertIn(
            "Constitution, charter, or registry",
            contract["id_dependency_graph"]["ids"]["proposal_artifact_id"],
        )
        self.assertIn(
            "Constitutions, charters, or registries",
            contract["tool_families"]["realm_agent_discovery"]["purpose"],
        )
        signature = inspect.signature(
            api_resources.preflight_realm_agent_governance_proposal
        )
        self.assertEqual(
            list(signature.parameters),
            ["realm_id", "proposal_artifact_id"],
        )
        self.assertTrue(
            all(
                parameter.default is inspect.Parameter.empty
                for parameter in signature.parameters.values()
            )
        )

    def test_owner_admission_intent_routes_exactly_one_high_risk_tool(self) -> None:
        response = api_resources.how_to_use_onto_mcp(
            f"Owner says: проверь и зарегистрируй новую агентную роль in realm_id={REALM_ID}.",
            "write_intent",
        )

        self.assertEqual(_next_tools(response), ["admit_realm_agent"])
        call = _call_for(response, "admit_realm_agent")
        self.assertEqual(call["params"], {"realm_id": REALM_ID})
        self.assertEqual(
            _missing_arg_sources(call),
            {"candidate": "user_input"},
        )
        self.assertNotIn("preflight_realm_agent_governance_proposal", _next_tools(response))
        self.assertNotIn("confirm_realm_agent_admission", _next_tools(response))
        self.assertNotIn("create_memory_artifact_draft", _next_tools(response))
        self.assertIn("do not add a preflight", response["answer"].lower())

    def test_owner_admission_stays_blocked_in_read_only_mode(self) -> None:
        response = api_resources.how_to_use_onto_mcp(
            f"Admit this realm agent in realm_id={REALM_ID}.",
            "read_only",
        )

        self.assertEqual(_next_tools(response), [])
        self.assertIn("admit_realm_agent", _avoid_tools(response))
        self.assertTrue(
            any("read_only mode" in note for note in response["safety_notes"])
        )

    def test_realm_agent_routes_report_only_their_required_missing_inputs(self) -> None:
        list_response = api_resources.how_to_use_onto_mcp(
            "Goal: which agents are registered in this realm?",
            "read_only",
        )
        get_response = api_resources.how_to_use_onto_mcp(
            "Goal: can this realm agent boot?",
            "read_only",
        )

        self.assertEqual(_next_tools(list_response), ["list_realm_agents"])
        self.assertEqual(
            _missing_arg_sources(_call_for(list_response, "list_realm_agents")),
            {"realm_id": "list_available_realms"},
        )
        self.assertEqual(_next_tools(get_response), ["get_realm_agent"])
        self.assertEqual(
            _missing_arg_sources(_call_for(get_response, "get_realm_agent")),
            {"realm_id": "list_available_realms", "slug": "user_input"},
        )

    def test_realm_agent_bootstrap_prefix_routes_ru_and_en_four_call_plan(self) -> None:
        questions = [
            f'realm_id = {REALM_ID}; my_slug = analyst; directive = "Прочти realm/agents/constitution '
            'и realm/agents/registry, найди себя, действуй по своему чартеру"',
            f"Recover the realm agent bootstrap prefix: read constitution and registry, validate my_slug=analyst, "
            f"and read its charter in realm_id={REALM_ID}.",
        ]
        for question in questions:
            with self.subTest(question=question):
                response = api_resources.how_to_use_onto_mcp(question, "read_only")
                self.assertEqual(
                    _next_tools(response),
                    [
                        "get_memory_artifact_by_path",
                        "get_memory_artifact_by_path",
                        "get_realm_agent",
                        "get_memory_artifact_by_path",
                    ],
                )
                self.assertEqual(
                    [call["params"]["artifact_path"] for call in (response["next_calls"][0], response["next_calls"][1])],
                    ["realm/agents/constitution", "realm/agents/registry"],
                )
                self.assertEqual(response["next_calls"][2]["params"], {"realm_id": REALM_ID, "slug": "analyst"})
                self.assertEqual(
                    response["next_calls"][3]["params"]["artifact_path"],
                    "realm/agents/analyst/charter",
                )
                self.assertIn("valid_active_resident", response["next_calls"][3]["purpose"])
                self.assertIn("bootstrap_prefix_complete", response["answer"])
                self.assertIn("does not inspect the charter", response["answer"])

    def test_realm_agent_identity_and_charter_routes_ru_and_en_two_calls(self) -> None:
        questions = [
            f"Проверь slug=analyst и прочитай его чартер в realm_id={REALM_ID}",
            f"Validate realm agent slug=analyst and read its charter in realm_id={REALM_ID}",
        ]
        for question in questions:
            with self.subTest(question=question):
                response = api_resources.how_to_use_onto_mcp(question, "read_only")
                self.assertEqual(_next_tools(response), ["get_realm_agent", "get_memory_artifact_by_path"])
                self.assertEqual(response["next_calls"][0]["params"]["slug"], "analyst")
                self.assertEqual(
                    response["next_calls"][1]["params"]["artifact_path"],
                    "realm/agents/analyst/charter",
                )
                self.assertNotIn("realm/agents/constitution", str(response["next_calls"]))
                self.assertIn("Every other result stops", response["answer"])

    def test_realm_agent_ru_list_and_identity_remain_one_call(self) -> None:
        list_response = api_resources.how_to_use_onto_mcp(
            f"Покажи список агентов пространства realm_id={REALM_ID}", "read_only"
        )
        identity_response = api_resources.how_to_use_onto_mcp(
            f"Проверь, может ли агент со slug=analyst загрузиться в realm_id={REALM_ID}", "read_only"
        )
        self.assertEqual(_next_tools(list_response), ["list_realm_agents"])
        self.assertEqual(_next_tools(identity_response), ["get_realm_agent"])
        self.assertEqual(identity_response["next_calls"][0]["params"]["slug"], "analyst")

    def test_realm_agent_bootstrap_missing_inputs_have_exact_plans(self) -> None:
        missing_realm = api_resources.how_to_use_onto_mcp(
            "Bootstrap prefix: read constitution and registry, validate my_slug=analyst, and read charter.",
            "read_only",
        )
        self.assertEqual(
            _next_tools(missing_realm),
            ["get_memory_artifact_by_path", "get_memory_artifact_by_path", "get_realm_agent", "get_memory_artifact_by_path"],
        )
        for call in missing_realm["next_calls"]:
            self.assertNotIn("realm_id", call["params"])
            self.assertEqual(_missing_arg_sources(call)["realm_id"], "list_available_realms")
        self.assertEqual(
            missing_realm["clarifying_question"],
            "Provide the exact realm_id for the realm-agent bootstrap prefix.",
        )

        missing_slug = api_resources.how_to_use_onto_mcp(
            f"Bootstrap prefix realm_id={REALM_ID}: read constitution and registry and then the charter.",
            "read_only",
        )
        self.assertEqual(
            _next_tools(missing_slug),
            ["get_memory_artifact_by_path", "get_memory_artifact_by_path", "get_realm_agent"],
        )
        self.assertEqual(_missing_arg_sources(missing_slug["next_calls"][2]), {"slug": "user_input"})
        self.assertEqual(
            missing_slug["clarifying_question"],
            "Provide the exact case-sensitive my_slug (or slug) to validate.",
        )

        missing_both = api_resources.how_to_use_onto_mcp(
            "Bootstrap prefix: read constitution and registry and then the charter.", "read_only"
        )
        self.assertEqual(
            _next_tools(missing_both),
            ["get_memory_artifact_by_path", "get_memory_artifact_by_path", "get_realm_agent"],
        )
        self.assertEqual(
            _missing_arg_sources(missing_both["next_calls"][2]),
            {"realm_id": "list_available_realms", "slug": "user_input"},
        )
        self.assertEqual(
            missing_both["clarifying_question"],
            "Provide the exact realm_id and exact case-sensitive my_slug (or slug) for the realm-agent bootstrap prefix.",
        )
        self.assertNotIn("list_available_realms", _next_tools(missing_realm) + _next_tools(missing_slug) + _next_tools(missing_both))

    def test_realm_agent_short_routes_apply_exact_missing_input_transform(self) -> None:
        list_response = api_resources.how_to_use_onto_mcp("Which realm agents are registered?", "read_only")
        self.assertEqual(_next_tools(list_response), ["list_realm_agents"])
        self.assertEqual(list_response["clarifying_question"], "Provide the exact realm_id for realm-agent discovery.")

        identity_response = api_resources.how_to_use_onto_mcp("Can this realm agent boot?", "read_only")
        self.assertEqual(_next_tools(identity_response), ["get_realm_agent"])
        self.assertEqual(
            _missing_arg_sources(identity_response["next_calls"][0]),
            {"realm_id": "list_available_realms", "slug": "user_input"},
        )
        self.assertEqual(
            identity_response["clarifying_question"],
            "Provide the exact realm_id and exact case-sensitive my_slug (or slug) for exact realm-agent validation.",
        )

        charter_response = api_resources.how_to_use_onto_mcp(
            f"Validate the realm agent and read its charter in realm_id={REALM_ID}", "read_only"
        )
        self.assertEqual(_next_tools(charter_response), ["get_realm_agent"])
        self.assertEqual(_missing_arg_sources(charter_response["next_calls"][0]), {"slug": "user_input"})

    def test_realm_agent_malformed_realm_fails_closed(self) -> None:
        for realm_value in ("not-a-uuid", '" 000ba00a-00a0-0a00-a000-000a0a0a0aa3 "'):
            with self.subTest(realm_value=realm_value):
                response = api_resources.how_to_use_onto_mcp(
                    f"Can realm agent slug=analyst boot in realm_id={realm_value}?", "read_only"
                )
                self.assertEqual(response["next_calls"], [])
                self.assertEqual(
                    response["clarifying_question"],
                    "Provide a canonical hyphenated realm_id UUID without surrounding whitespace.",
                )
                self.assertIn("Input error: realm_id_invalid_uuid.", response["safety_notes"])

    def test_realm_agent_slug_errors_are_fail_closed_and_bootstrap_keeps_only_governance_reads(self) -> None:
        cases = [
            ("my_slug=;", "slug_required", "Provide a non-empty exact case-sensitive my_slug (or slug)."),
            ("my_slug=bad_slug;", "slug_invalid_format", "Provide my_slug (or slug) as one 1-64 character case-sensitive ASCII path segment."),
            ("my_slug=bad/value;", "slug_invalid_format", "Provide my_slug (or slug) as one 1-64 character case-sensitive ASCII path segment."),
            ('my_slug="bad value";', "slug_invalid_format", "Provide my_slug (or slug) as one 1-64 character case-sensitive ASCII path segment."),
            (f"my_slug={'a' * 65};", "slug_invalid_format", "Provide my_slug (or slug) as one 1-64 character case-sensitive ASCII path segment."),
            ("my_slug=analyst; slug=mcp-owner;", "slug_conflict", "my_slug and slug conflict; provide one exact case-sensitive value."),
        ]
        for assignments, code, clarification in cases:
            with self.subTest(assignments=assignments):
                response = api_resources.how_to_use_onto_mcp(
                    f"Bootstrap prefix realm_id={REALM_ID}; {assignments} read constitution and registry and charter",
                    "read_only",
                )
                self.assertEqual(_next_tools(response), ["get_memory_artifact_by_path", "get_memory_artifact_by_path"])
                self.assertNotIn("get_realm_agent", _next_tools(response))
                self.assertNotIn("/charter", str(response["next_calls"]))
                self.assertEqual(response["clarifying_question"], clarification)
                self.assertIn(f"Input error: {code}.", response["safety_notes"])

    def test_realm_agent_missing_realm_plus_slug_error_emits_no_calls(self) -> None:
        response = api_resources.how_to_use_onto_mcp(
            "Bootstrap prefix my_slug=bad_slug; read constitution and registry and charter", "read_only"
        )
        self.assertEqual(response["next_calls"], [])
        self.assertEqual(
            response["clarifying_question"],
            "Provide the exact realm_id. Also provide my_slug (or slug) as one 1-64 character case-sensitive ASCII path segment.",
        )
        self.assertIn("Input error: slug_invalid_format.", response["safety_notes"])

    def test_realm_agent_normalizes_uuid_and_preserves_exact_slug_case(self) -> None:
        response = api_resources.how_to_use_onto_mcp(
            "Can realm agent my_slug=QA-Agent slug=QA-Agent boot in "
            "realm_id=000BA00A-00A0-0A00-A000-000A0A0A0AA3?",
            "read_only",
        )
        self.assertEqual(_next_tools(response), ["get_realm_agent"])
        self.assertEqual(response["next_calls"][0]["params"], {"realm_id": REALM_ID, "slug": "QA-Agent"})

    def test_realm_agent_realm_id_stops_at_ordinary_en_ru_continuation(self) -> None:
        questions = [
            f"Can realm agent slug=analyst boot in realm_id={REALM_ID} and report result",
            f"Проверь, может ли агент slug=analyst загрузиться в realm_id={REALM_ID} и сообщи результат",
        ]
        for question in questions:
            with self.subTest(question=question):
                response = api_resources.how_to_use_onto_mcp(question, "read_only")
                self.assertEqual(_next_tools(response), ["get_realm_agent"])
                self.assertEqual(
                    response["next_calls"][0]["params"],
                    {"realm_id": REALM_ID, "slug": "analyst"},
                )
                self.assertNotIn("clarifying_question", response)
                self.assertNotIn("Input error: realm_id_invalid_uuid.", response["safety_notes"])

    def test_realm_agent_realm_id_continuation_does_not_truncate_malformed_neighbors(self) -> None:
        malformed_values = [
            f"{REALM_ID}x and report result",
            f"{REALM_ID}/tail and report result",
            f"{REALM_ID}_tail и сообщи результат",
            f"{REALM_ID} and",
        ]
        for realm_value in malformed_values:
            with self.subTest(realm_value=realm_value):
                response = api_resources.how_to_use_onto_mcp(
                    f"Can realm agent slug=analyst boot in realm_id={realm_value}",
                    "read_only",
                )
                self.assertEqual(response["next_calls"], [])
                self.assertEqual(
                    response["clarifying_question"],
                    "Provide a canonical hyphenated realm_id UUID without surrounding whitespace.",
                )
                self.assertIn("Input error: realm_id_invalid_uuid.", response["safety_notes"])

    def test_realm_agent_route_precedence_preserves_generic_memory_and_broad_word_negatives(self) -> None:
        memory_response = api_resources.how_to_use_onto_mcp(
            f"artifact_path=realm/agents/constitution in realm_id={REALM_ID}", "read_only"
        )
        self.assertIn("get_memory_artifact_by_path", _next_tools(memory_response))
        self.assertNotIn("get_realm_agent", _next_tools(memory_response))
        path_call = _call_for(memory_response, "get_memory_artifact_by_path")
        self.assertEqual(path_call["params"]["artifact_path"], "realm/agents/constitution")
        self.assertEqual(path_call["params"]["realm_id"], REALM_ID)

        russian_path = api_resources.how_to_use_onto_mcp(
            f"Прочти MemoryArtifact artifact_path=realm/agents/registry в realm_id={REALM_ID}", "read_only"
        )
        self.assertEqual(
            _call_for(russian_path, "get_memory_artifact_by_path")["params"]["artifact_path"],
            "realm/agents/registry",
        )
        broad_response = api_resources.how_to_use_onto_mcp("Обнови реестр продаж", "read_only")
        self.assertNotIn("get_realm_agent", _next_tools(broad_response))
        self.assertNotIn("list_realm_agents", _next_tools(broad_response))

    def test_realm_agent_plans_are_read_only_and_do_not_claim_execution(self) -> None:
        response = api_resources.how_to_use_onto_mcp(
            f"Bootstrap prefix realm_id={REALM_ID}; my_slug=analyst; read constitution, registry, identity, and charter",
            "read_only",
        )
        forbidden_prefixes = ("create_", "save_", "update_", "append_", "submit_", "accept_", "revoke_", "supersede_", "delete_")
        self.assertFalse(any(tool.startswith(forbidden_prefixes) for tool in _next_tools(response)))
        self.assertNotIn("search_agent_memory", _next_tools(response))
        self.assertNotIn("create_node_chat_message", _next_tools(response))
        self.assertIn("does not", response["answer"])
        self.assertIn("launch an executor", response["answer"])

    def test_memory_only_intent_with_workspace_context_routes_memory(self) -> None:
        response = api_resources.how_to_use_onto_mcp(
            "Goal: create a MemoryArtifact in workspace realm_id=7ac494c7-fd91-47e7-bb2b-f62c8a3c7073. "
            "Known inputs: artifact_path=qa/handoff; artifact_kind=handoff; write_mode=append; "
            "body=Ready body; summary=Ready summary; source_ref=thread-1; "
            "target_kind=realm; target_id=7ac494c7-fd91-47e7-bb2b-f62c8a3c7073; role=primary. "
            "Owner-approved write intent.",
            "write_intent",
        )

        self.assertIn("create_memory_artifact_draft", _next_tools(response))
        self.assertNotIn("create_realm", _next_tools(response))
        self.assertNotIn("Which route should be used", response.get("clarifying_question", ""))
        self.assertTrue(any("non-empty array of objects" in note for note in response["safety_notes"]))
        self.assertTrue(any("Do not pass targets as a JSON string" in note for note in response["safety_notes"]))

    def test_true_workspace_and_memory_multigoal_remains_ambiguous(self) -> None:
        response = api_resources.how_to_use_onto_mcp(
            "Create a workspace named QA and also create a MemoryArtifact in it.",
            "write_intent",
        )

        self.assertEqual(_next_tools(response), ["list_available_realms"])
        self.assertIn("Which route should be used: memory, workspace_setup?", response["clarifying_question"])
        self.assertIn("create_memory_artifact_draft", _avoid_tools(response))
        self.assertIn("create_realm", _avoid_tools(response))

    def test_memory_artifact_read_does_not_route_to_agent_memory_tools(self) -> None:
        response = api_resources.how_to_use_onto_mcp(
            "Goal: read MemoryArtifact by artifact_id=98f35632-d4c1-424d-b80b-a7f4b34610c0 "
            "in realm_id=7ac494c7-fd91-47e7-bb2b-f62c8a3c7073.",
            "read_only",
        )

        self.assertIn("get_memory_artifact", _next_tools(response))
        self.assertNotIn("search_agent_memory", _next_tools(response))
        self.assertNotIn("get_agent_memory_record", _next_tools(response))
        self.assertIn("read_object_agent_memory", " ".join(response["safety_notes"]))

    def test_memory_artifact_path_read_prefers_accepted_path_lookup(self) -> None:
        response = api_resources.how_to_use_onto_mcp(
            "Goal: read MemoryArtifact path artifact_path=nodes/119b58b3-7d37-4474-9216-a0220aa250d7/initiative/charter "
            "in realm_id=7ac494c7-fd91-47e7-bb2b-f62c8a3c7073.",
            "read_only",
        )

        self.assertIn("search_memory_artifacts", _next_tools(response))
        self.assertIn("get_memory_artifact_by_path", _next_tools(response))
        self.assertNotIn("search_agent_memory", _next_tools(response))
        path_call = _call_for(response, "get_memory_artifact_by_path")
        self.assertIn("accepted MemoryArtifact by path", path_call["purpose"])

    def test_memory_artifact_node_target_uses_supported_entity_target_kind(self) -> None:
        response = api_resources.how_to_use_onto_mcp(
            "Goal: find MemoryArtifact for realm_id=7ac494c7-fd91-47e7-bb2b-f62c8a3c7073 "
            "target_kind=node target_id=779d76ca-c037-45af-8d6b-d919f2eecbc5.",
            "read_only",
        )

        search_call = _call_for(response, "search_memory_artifacts")
        self.assertEqual(search_call["params"]["target_kind"], "entity")
        self.assertNotIn("search_agent_memory", _next_tools(response))
        self.assertTrue(any("target_kind=entity" in note for note in response["safety_notes"]))

    def test_memory_artifact_owner_approved_lifecycle_routes_dedicated_sequence(self) -> None:
        response = api_resources.how_to_use_onto_mcp(
            "Route: memory. Goal: create MemoryArtifact draft, submit it, and accept it. "
            "Known inputs: realm_id=7ac494c7-fd91-47e7-bb2b-f62c8a3c7073; "
            "entity_id=779d76ca-c037-45af-8d6b-d919f2eecbc5; artifact_path=rso-ui/handoff; "
            "artifact_kind=handoff; write_mode=append; body=Ready body; summary=Ready summary; "
            "source_ref=thread-1. Owner-approved write intent.",
            "lifecycle_intent",
        )

        self.assertEqual(
            _next_tools(response),
            [
                "create_memory_artifact_draft",
                "get_memory_artifact",
                "submit_memory_artifact",
                "accept_memory_artifact",
                "get_memory_artifact_by_path",
            ],
        )
        self.assertNotIn("create_memory_artifact_draft", _avoid_tools(response))
        self.assertNotIn("submit_memory_artifact", _avoid_tools(response))
        self.assertNotIn("accept_memory_artifact", _avoid_tools(response))
        create_call = _call_for(response, "create_memory_artifact_draft")
        self.assertEqual(create_call["params"]["realm_id"], "7ac494c7-fd91-47e7-bb2b-f62c8a3c7073")
        self.assertEqual(create_call["params"]["targets"][0]["target_id"], "779d76ca-c037-45af-8d6b-d919f2eecbc5")
        self.assertNotIn("supersedes_artifact_id", create_call["params"])
        self.assertNotIn("clarifying_question", response)

    def test_versioned_document_guidance_preserves_explicit_targets_and_draft_gate(self) -> None:
        object_id = "779d76ca-c037-45af-8d6b-d919f2eecbc5"
        question = (
            f"Create a versioned realm document. realm_id={REALM_ID}; node_id={object_id}; "
            "artifact_path=qa/import/rules; artifact_kind=decision; write_mode=replace; "
            "body=Import rules; summary=Import specification; source_ref=import-check;"
        )
        scalar = f" target_kind=realm; target_id={REALM_ID};"
        realm_target = {"target_kind": "realm", "target_id": REALM_ID, "role": "primary"}
        object_target = {"target_kind": "entity", "target_id": object_id}
        cases = (
            (scalar, [realm_target]),
            ("", [object_target]),
            (scalar + f" targets={json.dumps([object_target, realm_target])};", [object_target, realm_target]),
        )
        for binding, expected in cases:
            with self.subTest(binding=binding):
                response = build_how_to_response(question + binding + " Owner approved.", "write_intent")
                self.assertEqual(_next_tools(response), ["create_memory_artifact_draft", "get_memory_artifact"])
                self.assertEqual(response["next_calls"][0]["params"]["targets"], expected)
                self.assertNotIn("clarifying_question", response)

        for value in ("null", "[]", "{", '"not an array"'):
            with self.subTest(invalid_targets=value):
                response = build_how_to_response(
                    question + scalar + f" targets={value}; Owner approved.", "write_intent",
                )
                self.assertEqual(_next_tools(response), [])
                self.assertIn("targets", response["clarifying_question"])

        self.assertEqual(_next_tools(build_how_to_response(question + scalar, "write_intent")), [])
        self.assertEqual(_next_tools(build_how_to_response(question + scalar + " Owner approved.", "read_only")), [])

    def test_versioned_document_guidance_requests_compatible_draft_metadata(self) -> None:
        question = (
            f"Create a versioned realm document. realm_id={REALM_ID}; "
            f"target_kind=realm; target_id={REALM_ID}; artifact_path=qa/import/rules; "
            "artifact_kind=decision; write_mode=append; "
            "body=Import rules; summary=Import specification; source_ref=import-check; Owner approved."
        )
        for candidate in (question, question.replace("write_mode=append", "write_mode=merge")):
            with self.subTest(question=candidate):
                response = build_how_to_response(candidate, "write_intent")
                self.assertEqual(_next_tools(response), [])
                self.assertIn("write_mode — режим replace", response["clarifying_question"])
                self.assertNotIn('"write_mode":', response["answer"])

        invalid_kind = build_how_to_response(question.replace("artifact_kind=decision", "artifact_kind=example"),
                                             "write_intent")
        self.assertEqual(_next_tools(invalid_kind), [])
        self.assertIn("artifact_kind — поддерживаемый вид документа для режима append",
                      invalid_kind["clarifying_question"])

        corrected = build_how_to_response(question.replace("write_mode=append", "write_mode=replace"), "write_intent")
        self.assertEqual(_next_tools(corrected), ["create_memory_artifact_draft", "get_memory_artifact"])
        self.assertEqual(corrected["next_calls"][0]["params"]["write_mode"], "replace")

    def test_memory_route_declines_incompatible_draft_kind_and_mode(self) -> None:
        response = build_how_to_response(
            f"Route: memory. Create a MemoryArtifact draft. realm_id={REALM_ID}; "
            f"target_kind=realm; target_id={REALM_ID}; artifact_path=qa/import/rules; "
            "artifact_kind=decision; write_mode=append; "
            "body=Import rules; summary=Import specification; source_ref=import-check; Owner approved.",
            "write_intent",
        )
        self.assertNotIn("create_memory_artifact_draft", _next_tools(response))
        self.assertIn("compatible artifact_kind and write_mode", response["clarifying_question"])

    def test_reviewable_successor_carries_predecessor_through_create_then_review_lifecycle(self) -> None:
        predecessor_id = "123e4567-e89b-12d3-a456-426614174001"
        response = api_resources.how_to_use_onto_mcp(
            "Route: memory. Goal: create MemoryArtifact successor draft, submit it, and accept it. "
            "Known inputs: realm_id=7ac494c7-fd91-47e7-bb2b-f62c8a3c7073; "
            "entity_id=779d76ca-c037-45af-8d6b-d919f2eecbc5; artifact_path=realm/agents/constitution; "
            "artifact_kind=decision; write_mode=replace; body=Successor body; summary=Successor summary; "
            f"source_ref=thread-2; supersedes_artifact_id={predecessor_id}. Owner-approved lifecycle intent.",
            "lifecycle_intent",
        )

        self.assertEqual(
            _next_tools(response),
            [
                "create_memory_artifact_draft",
                "get_memory_artifact",
                "submit_memory_artifact",
                "accept_memory_artifact",
                "get_memory_artifact_by_path",
            ],
        )
        create_call = _call_for(response, "create_memory_artifact_draft")
        self.assertEqual(create_call["params"]["supersedes_artifact_id"], predecessor_id)
        self.assertNotIn("supersede_memory_artifact", _next_tools(response))
        self.assertTrue(any("do not substitute supersede_memory_artifact" in note for note in response["safety_notes"]))

    def test_memory_artifact_write_prompt_stays_read_only_without_write_safety_mode(self) -> None:
        response = api_resources.how_to_use_onto_mcp(
            "Goal: create MemoryArtifact draft. Known inputs: realm_id=7ac494c7-fd91-47e7-bb2b-f62c8a3c7073; "
            "entity_id=779d76ca-c037-45af-8d6b-d919f2eecbc5; artifact_path=rso-ui/handoff; "
            "artifact_kind=handoff; write_mode=append; body=Ready body; summary=Ready summary; "
            "source_ref=thread-1. Owner-approved write intent.",
            "read_only",
        )

        self.assertEqual([], _next_tools(response))
        self.assertNotIn("create_memory_artifact_draft", _next_tools(response))
        self.assertIn("create_memory_artifact_draft", _avoid_tools(response))
        self.assertIn("clarifying_question", response)
        self.assertTrue(any("Do not substitute read-only search" in note for note in response["safety_notes"]))

    def test_owner_approved_bug_lifecycle_reclassification_routes_save_entity(self) -> None:
        response = api_resources.how_to_use_onto_mcp(
            "Goal: reclassify bug lifecycle state from backlog to in work. Known inputs: "
            "realm_id=000ba00a-00a0-0a00-a000-000a0a0a0aa3; "
            "entity_id=34774bea-4603-41dd-8975-401f3de4f5ca; "
            "template_id=585e5353-a97d-4854-8a0e-5f8fe318c797. Owner-approved lifecycle transition.",
            "lifecycle_intent",
        )

        self.assertEqual(_next_tools(response), ["get_entity", "save_entity", "get_entity"])
        self.assertNotIn("Which route should be used", response.get("clarifying_question", ""))
        self.assertNotIn("save_entity", _avoid_tools(response))
        self.assertNotIn("save_entities_batch", _avoid_tools(response))
        save_call = _call_for(response, "save_entity")
        self.assertEqual(save_call["params"]["realm_id"], "000ba00a-00a0-0a00-a000-000a0a0a0aa3")
        self.assertEqual(save_call["params"]["entity_id"], "34774bea-4603-41dd-8975-401f3de4f5ca")
        self.assertEqual(save_call["params"]["meta_entity_id"], "585e5353-a97d-4854-8a0e-5f8fe318c797")
        self.assertEqual(_missing_arg_sources(save_call)["name"], "get_entity")

    def test_owner_approved_defect_creation_under_existing_bug_template_routes_save_entity(self) -> None:
        response = api_resources.how_to_use_onto_mcp(
            "Goal: create defect under an existing bug template. Known inputs: "
            "realm_id=000ba00a-00a0-0a00-a000-000a0a0a0aa3; "
            "meta_entity_id=fb9915fc-5fdb-4ce8-958e-8b2e19bcb949; "
            "name=how_to_use_onto_mcp routing defect; comment=Observed ambiguous route guidance. "
            "Owner-approved write intent.",
            "write_intent",
        )

        self.assertEqual(_next_tools(response), ["get_template", "save_entity", "get_entity"])
        self.assertNotIn("Which route should be used", response.get("clarifying_question", ""))
        self.assertNotIn("save_entity", _avoid_tools(response))
        save_call = _call_for(response, "save_entity")
        self.assertEqual(save_call["params"]["realm_id"], "000ba00a-00a0-0a00-a000-000a0a0a0aa3")
        self.assertEqual(save_call["params"]["meta_entity_id"], "fb9915fc-5fdb-4ce8-958e-8b2e19bcb949")
        self.assertEqual(save_call["params"]["name"], "how_to_use_onto_mcp routing defect")
        self.assertEqual(save_call["params"]["comment"], "Observed ambiguous route guidance")
        self.assertNotIn("create_template", _next_tools(response))
        self.assertNotIn("create_entities_batch", _next_tools(response))

    def test_bug_lifecycle_and_defect_prompts_stay_read_only_in_read_only_mode(self) -> None:
        reclass_response = api_resources.how_to_use_onto_mcp(
            "Goal: reclassify bug lifecycle state. Known inputs: "
            "realm_id=000ba00a-00a0-0a00-a000-000a0a0a0aa3; "
            "entity_id=34774bea-4603-41dd-8975-401f3de4f5ca; "
            "template_id=585e5353-a97d-4854-8a0e-5f8fe318c797. Owner-approved lifecycle transition.",
            "read_only",
        )
        create_response = api_resources.how_to_use_onto_mcp(
            "Goal: create defect under an existing bug template. Known inputs: "
            "realm_id=000ba00a-00a0-0a00-a000-000a0a0a0aa3; "
            "template_id=fb9915fc-5fdb-4ce8-958e-8b2e19bcb949; "
            "name=how_to_use_onto_mcp routing defect; comment=Observed ambiguous route guidance. "
            "Owner-approved write intent.",
            "read_only",
        )

        for response in (reclass_response, create_response):
            self.assertNotIn("save_entity", _next_tools(response))
            self.assertNotIn("save_entities_batch", _next_tools(response))
            self.assertNotIn("create_entities_batch", _next_tools(response))
            self.assertIn("save_entity", _avoid_tools(response))

    def test_unclear_goal_asks_clarifying_question_and_uses_safe_discovery_only(self) -> None:
        response = api_resources.how_to_use_onto_mcp(
            "Goal unclear: do this and that. Need clarify or choose safe discovery only.",
            "write_intent",
        )

        self.assertIn("clarifying_question", response)
        self.assertEqual(_next_tools(response), ["list_available_realms"])
        self.assertIn("delete_template", _avoid_tools(response))
        self.assertIn("update_diagram", _avoid_tools(response))

    def test_general_ontology_question_is_scope_guarded(self) -> None:
        response = api_resources.how_to_use_onto_mcp("\u0447\u0442\u043e \u0442\u0430\u043a\u043e\u0435 \u043e\u043d\u0442\u043e\u043b\u043e\u0433\u0438\u044f?")

        self.assertIn("clarifying_question", response)
        self.assertEqual(response["next_calls"], [])
        self.assertNotIn("about_onto", _next_tools(response))
        self.assertIn("routes actionable Onto MCP work", response["answer"])
        self.assertNotIn("knowledge representation", response["answer"].lower())
        self.assertNotIn("\u0441\u0443\u0449\u043d\u043e\u0441\u0442", response["answer"].lower())

    def test_destructive_single_uuid_plus_confirmation_does_not_satisfy_distinct_ids(self) -> None:
        response = build_how_to_response(
            "delete diagram 11111111-1111-1111-1111-111111111111 confirmed",
            "destructive_intent",
        )

        self.assertIn("delete_diagram", _avoid_tools(response))
        self.assertNotIn("delete_diagram", _next_tools(response))
        self.assertTrue(any("bare UUID is not enough" in note for note in response["safety_notes"]))

    def test_lifecycle_single_uuid_plus_confirmation_does_not_satisfy_distinct_ids(self) -> None:
        response = build_how_to_response(
            "accept artifact 11111111-1111-1111-1111-111111111111 confirmed",
            "lifecycle_intent",
        )

        self.assertIn("accept_memory_artifact", _avoid_tools(response))
        self.assertNotIn("accept_memory_artifact", _next_tools(response))
        self.assertTrue(any("bare UUID is not enough" in note for note in response["safety_notes"]))

    def test_requirement_presence_requires_named_requirement_value(self) -> None:
        known_ids = set(get_agent_contract()["id_dependency_graph"]["ids"].keys())

        self.assertFalse(
            _requirement_present(
                "realm_id",
                "delete diagram 11111111-1111-1111-1111-111111111111 confirmed",
                known_ids,
            )
        )
        self.assertFalse(
            _requirement_present(
                "diagram_id",
                "delete diagram 11111111-1111-1111-1111-111111111111 confirmed",
                known_ids,
            )
        )
        self.assertTrue(
            _requirement_present(
                "realm_id",
                "realm_id 00000000-0000-0000-0000-000000000001 confirmed",
                known_ids,
            )
        )
        self.assertTrue(
            _requirement_present(
                "diagram_id",
                "diagram_id 11111111-1111-1111-1111-111111111111 confirmed",
                known_ids,
            )
        )

    def test_existing_link_representation_contract_is_single_diagram_write_registration(self) -> None:
        contract = get_agent_contract()
        tool_name = "create_existing_link_representation"
        family_occurrences = [
            family_name
            for family_name, family in contract["tool_families"].items()
            if tool_name in family["tools"]
        ]

        self.assertEqual(family_occurrences, ["diagram_write"])
        self.assertEqual(contract["tool_contract"][tool_name]["family"], "diagram_write")
        self.assertIn("may create the subject relation", contract["tool_contract"][tool_name]["purpose"])
        self.assertIn(
            "may create the subject relation",
            " ".join(contract["tool_contract"][tool_name]["review_notes"]),
        )
        review_notes = " ".join(contract["tool_contract"][tool_name]["review_notes"])
        self.assertIn("same unordered pair", review_notes)
        self.assertIn("A-to-B link forbids another A-to-B link", review_notes)
        self.assertIn("also a B-to-A link", review_notes)
        self.assertIn("regardless of relation type", review_notes)

    def test_existing_link_representation_runtime_guidance_routes_one_disclosed_write(self) -> None:
        response = build_how_to_response(
            "create existing-link representation; "
            "realm_id=00000000-0000-0000-0000-000000000001; "
            "diagram_id=diagram-1; start_representation_id=start-1; "
            "end_representation_id=end-1; onto_nodes_link_type_name=context",
            "write_intent",
        )

        self.assertEqual(_next_tools(response), ["create_existing_link_representation"])
        self.assertEqual(
            response["next_calls"][0]["params"],
            {
                "realm_id": "00000000-0000-0000-0000-000000000001",
                "diagram_id": "diagram-1",
                "start_representation_id": "start-1",
                "end_representation_id": "end-1",
                "onto_nodes_link_type_name": "context",
            },
        )
        self.assertIn("may create the subject relation", response["answer"])
        self.assertTrue(any("may create the subject relation" in note for note in response["safety_notes"]))
        self.assertIn("same unordered pair", response["answer"])
        self.assertIn("A-to-B link forbids another A-to-B link", response["answer"])
        self.assertIn("also a B-to-A link", response["answer"])
        self.assertIn("regardless of relation type", response["answer"])
        safety_notes = " ".join(response["safety_notes"])
        self.assertIn("same unordered pair", safety_notes)
        self.assertIn("A-to-B link forbids another A-to-B link", safety_notes)
        self.assertIn("also a B-to-A link", safety_notes)
        self.assertIn("regardless of relation type", safety_notes)

        guide = (REPO_ROOT / "docs" / "AGENT_ENTRY_GUIDE.md").read_text(encoding="utf-8")
        self.assertIn("same unordered pair", guide)
        self.assertIn("A-to-B link forbids another A-to-B link", guide)
        self.assertIn("also a B-to-A link", guide)
        self.assertIn("regardless of relation type", guide)

    def test_existing_link_representation_runtime_guidance_keeps_read_only_mode_non_mutating(self) -> None:
        response = build_how_to_response(
            "create_existing_link_representation; "
            "realm_id=00000000-0000-0000-0000-000000000001; "
            "diagram_id=diagram-1; start_representation_id=start-1; "
            "end_representation_id=end-1; onto_nodes_link_type_name=context",
            "read_only",
        )

        self.assertEqual(response["next_calls"], [])
        self.assertIn("create_existing_link_representation", _avoid_tools(response))
        self.assertEqual(
            response["clarifying_question"],
            "Rerun with explicit write_intent to create the existing-link representation.",
        )

    def test_entity_provenance_contract_preserves_inventory_family_and_required_inputs(self) -> None:
        contract = get_agent_contract()
        registered = _registered_tool_names()
        get_entity_contract = contract["tool_contract"]["get_entity"]
        family_occurrences = [
            family_name
            for family_name, family in contract["tool_families"].items()
            if "get_entity" in family["tools"]
        ]

        self.assertEqual(contract["contract_version"], "2026-12-31.diagram-representation-moves")
        self.assertEqual(len(contract["tool_contract"]), 73)
        self.assertEqual(len(registered), 73)
        self.assertEqual(registered.count("get_entity"), 1)
        self.assertEqual(family_occurrences, ["object_discovery"])
        self.assertEqual(get_entity_contract["family"], "object_discovery")
        self.assertEqual(get_entity_contract["required_inputs"], ["realm_id", "entity_id"])
        self.assertEqual(
            get_entity_contract["optional_inputs"]["provenance"],
            {"type": "boolean", "default": False},
        )
        self.assertEqual(get_entity_contract["safety"], "read_only")
        review_notes = " ".join(get_entity_contract["review_notes"])
        for marker in (
            "Unknown container and record members are ignored",
            "projects exactly objectId, objectName, realmId, realmName",
            "preserves backend direct-copy order",
            "ensure_ascii=false",
            "indent=2",
            'ToolError("Onto API returned an invalid provenance response.")',
        ):
            self.assertIn(marker, review_notes)

    def test_entity_provenance_explicit_intent_routes_one_read_only_get(self) -> None:
        realm_id = "11111111-1111-4111-8111-111111111111"
        entity_id = "22222222-2222-4222-8222-222222222222"
        forbidden = {
            "clone_object_to_realm",
            "get_clone_object_to_realm_result",
            "search_objects",
            "search_entities_by_fields",
            "get_entity_relations",
            "create_entity_relation",
            "save_entity",
        }

        for question in (
            f"Read immediate source realm_id={realm_id} entity_id={entity_id}",
            f"Show direct copies realm_id={realm_id} object_id={entity_id}",
            f"Get provenance realm_id={realm_id} entity_id={entity_id}",
        ):
            with self.subTest(question=question):
                response = build_how_to_response(question, "write_intent")
                self.assertEqual(_next_tools(response), ["get_entity"])
                self.assertEqual(
                    response["next_calls"][0]["params"],
                    {"realm_id": realm_id, "entity_id": entity_id, "provenance": True},
                )
                self.assertFalse(forbidden & set(_next_tools(response)))
                purpose = response["next_calls"][0]["purpose"]
                for marker in ("one hop", "do not clone", "recover", "search", "relations", "write"):
                    self.assertIn(marker, purpose)

    def test_entity_provenance_incomplete_or_invalid_identifiers_never_fall_back(self) -> None:
        for question in (
            "Get provenance",
            "Get provenance realm_id=not-a-uuid entity_id=also-bad",
            "Show direct copies realm_id=11111111-1111-4111-8111-111111111111",
        ):
            with self.subTest(question=question):
                response = build_how_to_response(question, "read_only")
                self.assertEqual(response["next_calls"], [])
                self.assertIn("canonical lowercase hyphenated UUID", response["clarifying_question"])

    def test_entity_provenance_guide_publishes_exact_output_and_routing_contract(self) -> None:
        contract = get_agent_contract()
        guide = (REPO_ROOT / "docs" / "AGENT_ENTRY_GUIDE.md").read_text(encoding="utf-8")
        version = re.search(r"contract-version: ([^ ]+) -->", guide)
        count = re.search(r"contract-tool-count: ([0-9]+) -->", guide)

        self.assertEqual(version.group(1), contract["contract_version"])
        self.assertEqual(int(count.group(1)), 73)
        for marker in (
            "Entity provenance",
            "exactly one read-only `get_entity(..., provenance=true)` call",
            "unknown container and record members are tolerated but omitted",
            "exactly `\\n\\nProvenance:\\n`",
            "ensure_ascii=false",
            "indent=2",
            "top-level order `source`, `directCopies`",
            "clone recovery, generic relation, or write tools",
        ):
            self.assertIn(marker, guide)

    def test_cross_realm_clone_tools_are_unique_and_have_exact_contracts(self) -> None:
        contract = get_agent_contract()
        write_name = "clone_object_to_realm"
        read_name = "get_clone_object_to_realm_result"
        registered = _registered_tool_names()

        self.assertEqual(registered.count(write_name), 1)
        self.assertEqual(registered.count(read_name), 1)
        for tool_name in (write_name, read_name):
            family_occurrences = [
                family_name
                for family_name, family in contract["tool_families"].items()
                if tool_name in family["tools"]
            ]
            self.assertEqual(family_occurrences, ["cross_realm_clone"])
            self.assertEqual(contract["tool_contract"][tool_name]["family"], "cross_realm_clone")

        write_contract = contract["tool_contract"][write_name]
        self.assertEqual(
            write_contract["required_inputs"],
            ["source_realm_id", "source_object_id", "target_realm_id", "target_template_id"],
        )
        self.assertEqual(write_contract["safety"], "write")
        self.assertNotIn("idempotency", write_contract["required_inputs"])
        self.assertEqual(
            write_contract["produced_outputs"],
            [
                "target_realm_id",
                "target_object_id",
                "primary_realm_id",
                "primary_object_id",
                "created",
            ],
        )
        read_contract = contract["tool_contract"][read_name]
        self.assertEqual(
            read_contract["required_inputs"],
            ["source_realm_id", "source_object_id", "target_realm_id"],
        )
        self.assertEqual(read_contract["safety"], "read_only")
        self.assertIn("can never issue POST", " ".join(read_contract["review_notes"]))

    def test_complete_clone_write_intent_routes_exactly_one_dedicated_write(self) -> None:
        question = (
            "clone object to realm; "
            "source_realm_id=11111111-1111-4111-8111-111111111111; "
            "source_object_id=22222222-2222-4222-8222-222222222222; "
            "target_realm_id=33333333-3333-4333-8333-333333333333; "
            "target_template_id=44444444-4444-4444-8444-444444444444"
        )
        response = build_how_to_response(question, "write_intent")

        self.assertEqual(_next_tools(response), ["clone_object_to_realm"])
        self.assertEqual(
            response["next_calls"][0]["params"],
            {
                "source_realm_id": "11111111-1111-4111-8111-111111111111",
                "source_object_id": "22222222-2222-4222-8222-222222222222",
                "target_realm_id": "33333333-3333-4333-8333-333333333333",
                "target_template_id": "44444444-4444-4444-8444-444444444444",
            },
        )
        purpose = response["next_calls"][0]["purpose"]
        for forbidden in ("pre-read", "generic CRUD", "traversal", "UUID generation", "automatic write retry"):
            self.assertIn(forbidden, purpose)
        self.assertFalse(
            {
                "create_entity",
                "update_entity",
                "search_objects",
                "get_graph_data",
                "get_clone_object_to_realm_result",
            }
            & set(_next_tools(response))
        )

    def test_clone_write_is_blocked_without_write_intent_or_complete_inputs(self) -> None:
        complete = (
            "clone_object_to_realm "
            "source_realm_id=11111111-1111-4111-8111-111111111111 "
            "source_object_id=22222222-2222-4222-8222-222222222222 "
            "target_realm_id=33333333-3333-4333-8333-333333333333 "
            "target_template_id=44444444-4444-4444-8444-444444444444"
        )
        blocked_modes = {
            mode: build_how_to_response(complete, mode)
            for mode in ("read_only", "destructive_intent", "lifecycle_intent")
        }
        incomplete = build_how_to_response(
            complete.replace(" target_template_id=44444444-4444-4444-8444-444444444444", ""),
            "write_intent",
        )

        for mode, response in blocked_modes.items():
            with self.subTest(mode=mode):
                self.assertEqual(response["next_calls"], [])
                self.assertIn("clone_object_to_realm", _avoid_tools(response))
                self.assertEqual(
                    response["clarifying_question"],
                    "Rerun with safety_mode=write_intent to issue the single clone POST.",
                )
        self.assertEqual(incomplete["next_calls"], [])
        self.assertIn("target_template_id", incomplete["clarifying_question"])

    def test_timeout_recovery_routes_exactly_one_read_and_no_write(self) -> None:
        response = build_how_to_response(
            "clone timeout recovery outcome_unknown; "
            "source_realm_id=11111111-1111-4111-8111-111111111111; "
            "source_object_id=22222222-2222-4222-8222-222222222222; "
            "target_realm_id=33333333-3333-4333-8333-333333333333",
            "write_intent",
        )

        self.assertEqual(_next_tools(response), ["get_clone_object_to_realm_result"])
        self.assertNotIn("clone_object_to_realm", _next_tools(response))
        self.assertIn("never replay the clone POST", response["next_calls"][0]["purpose"])
        self.assertEqual(
            response["next_calls"][0]["params"],
            {
                "source_realm_id": "11111111-1111-4111-8111-111111111111",
                "source_object_id": "22222222-2222-4222-8222-222222222222",
                "target_realm_id": "33333333-3333-4333-8333-333333333333",
            },
        )

    def test_clone_guide_markers_and_frozen_recovery_meaning_are_published(self) -> None:
        contract = get_agent_contract()
        guide = (REPO_ROOT / "docs" / "AGENT_ENTRY_GUIDE.md").read_text(encoding="utf-8")
        version = re.search(r"contract-version: ([^ ]+) -->", guide)
        count = re.search(r"contract-tool-count: ([0-9]+) -->", guide)

        self.assertEqual(version.group(1), contract["contract_version"])
        self.assertEqual(int(count.group(1)), len(contract["tool_contract"]))
        self.assertIn("Cross-realm object clone", guide)
        self.assertIn("exactly one `clone_object_to_realm` call", guide)
        self.assertIn("repeatable and read-only and can never issue POST", guide)
        self.assertIn("creation was not confirmed by a successful 201 response", guide)
        self.assertIn("does not claim which request created the object", guide)
        self.assertIn("stdio `ONTO_API_KEY` continue outbound as `X-API-Key`", guide)


if __name__ == "__main__":
    unittest.main()
