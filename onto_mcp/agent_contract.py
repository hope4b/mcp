from __future__ import annotations

import copy
import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from .connector_guidance import DIAGRAM_MOVE_GUIDANCE
from .memory_artifact_contract import WRITE_MODE_BY_KIND


CONTRACT_PATH = Path(__file__).with_name("agent_contract.json")

_DESTRUCTIVE_RE = re.compile(r"\b(delete|destroy|remove permanently)\b", re.IGNORECASE)
_LIFECYCLE_RE = re.compile(r"\b(submit|accept|approve|revoke|supersede|transition|status)\b", re.IGNORECASE)
_WRITE_RE = re.compile(r"\b(create|update|save|write|draft|link|unlink|add|remove|append|manage)\b", re.IGNORECASE)
_CONFIRMATION_RE = re.compile(r"\b(confirm|confirmed|explicit|operator intent|approved|approval)\b", re.IGNORECASE)
_RELATION_BATCH_TOOL_RE = re.compile(r"\b(?:create_relations_batch|createRelationsBatch)\b", re.IGNORECASE)
_RELATION_BATCH_CONTRACT_RE = re.compile(
    r"\b(?:contract|schema|fields?|arguments?|parameters?|payload|format|examples?|structure)\b|"
    r"контракт|схем|пол[яею]|аргумент|параметр|формат|пример|структур",
    re.IGNORECASE,
)
_REQUIREMENT_TOKEN_RE = re.compile(r"\b[a-z][a-z0-9_]*(?:_ids|_id)\b", re.IGNORECASE)
_NAMED_REQUIREMENT_VALUE_RE = re.compile(
    r"\b(?P<name>[a-z][a-z0-9_]*(?:_ids|_id))\b\s*(?:=|:|is)?\s*(?P<value>[^\s,;]+)",
    re.IGNORECASE,
)
_ROUTE_DIRECTIVE_RE = re.compile(r"\broute\s*:\s*(?P<route>[a-z][a-z0-9_-]*)\b", re.IGNORECASE)
_SCOPE_GLOSSARY_RE = re.compile(
    r"(\bwhat\s+is\s+(?:an?\s+)?ontology\b|\bdefine\s+ontology\b|\bontology\s+definition\b|"
    r"\b\u0447\u0442\u043e\s+\u0442\u0430\u043a\u043e\u0435\s+\u043e\u043d\u0442\u043e\u043b\u043e\u0433)",
    re.IGNORECASE,
)
_ABOUT_ONTO_RE = re.compile(
    r"(?:\btell\s+me\s+about\s+onto\b|\babout\s+onto\b|\bdescribe\s+onto\b|"
    r"расскажи\s+(?:мне\s+)?(?:об|про)\s+онто|опиши\s+онто)",
    re.IGNORECASE,
)
_ABOUT_REALM_RE = re.compile(
    r"(?:\btell\s+me\s+about\s+(?:this\s+|the\s+)?(?:realm|workspace|space)\b|"
    r"\babout\s+(?:this\s+|the\s+)?(?:realm|workspace|space)\b|"
    r"\bdescribe\s+(?:this\s+|the\s+)?(?:realm|workspace|space)\b|"
    r"расскажи\s+(?:мне\s+)?(?:о|об|про)\s+(?:этом\s+)?(?:пространстве|реалме)|"
    r"опиши\s+(?:это\s+)?(?:пространство|реалм)|деклараци[яию]\s+пространства)",
    re.IGNORECASE,
)
_REALM_DECLARATION_NOT_FOUND_RE = re.compile(
    r"(?=.*\babout_realm\b)(?=.*\bdeclaration_not_found\b)",
    re.IGNORECASE | re.DOTALL,
)
_REALM_DECLARATION_PUBLICATION_RE = re.compile(
    r"(?=.*(?:\brealm/declaration\b|деклараци[яию]\s+пространства))"
    r"(?=.*(?:\bpublish\b|\bpublication\b|\bupdate\b|\bcreate\b|\breplace\b|"
    r"опублик|публикац|обнов|созда|замен|измен))",
    re.IGNORECASE | re.DOTALL,
)
_REALM_DECLARATION_CONFLICTING_STATE_RE = re.compile(
    r"(?=.*\babout_realm\b)(?=.*\b(?:accepted_current|declaration_not_current)\b)",
    re.IGNORECASE | re.DOTALL,
)
_REALM_DECLARATION_PACKAGE_SOURCE = "approved_constitutional_steward_package"
_REALM_DECLARATION_PACKAGE_FIELDS = (
    "body",
    "summary",
    "source_ref",
    "review_destination",
    "targets",
)
_PUBLIC_ROUTE_ALIASES = {
    "memory": "memory",
    "memory_artifact": "memory",
    "memoryartifact": "memory",
    "agent_memory": "memory",
}
_REALM_UUID_RE = re.compile(
    r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}"
)
_REALM_AGENT_SLUG_RE = re.compile(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*")
_SCALAR_LABELS = {"realm_id", "my_slug", "slug", "artifact_path"}
_NAMED_ASSIGNMENT_LABELS = (
    "realm_id",
    "diagram_id",
    "start_representation_id",
    "end_representation_id",
    "onto_nodes_link_type_name",
    "my_slug",
    "slug",
    "artifact_path",
    "artifact_id",
    "proposal_artifact_id",
    "source_realm_id",
    "source_object_id",
    "target_realm_id",
    "target_template_id",
    "entity_id",
    "object_id",
    "node_id",
    "target_id",
    "target_kind",
)


@lru_cache(maxsize=1)
def load_agent_contract() -> dict[str, Any]:
    with CONTRACT_PATH.open(encoding="utf-8") as contract_file:
        return json.load(contract_file)


def get_agent_contract() -> dict[str, Any]:
    """Return a copy so callers cannot mutate the cached contract."""
    return copy.deepcopy(load_agent_contract())


def build_how_to_response(question: str = "", safety_mode: str = "read_only") -> dict[str, Any]:
    contract = load_agent_contract()
    normalized_question = (question or "").strip()
    effective_safety_mode = _normalize_safety_mode(contract, safety_mode)

    if _is_scope_glossary_prompt(normalized_question):
        return _scope_guard_response(effective_safety_mode)

    if not normalized_question:
        return _general_onboarding_response(contract, effective_safety_mode)

    if re.search(r"\bmove_diagram_representations\b", normalized_question, re.IGNORECASE):
        return {
            "answer": DIAGRAM_MOVE_GUIDANCE,
            "next_calls": [],
            "safety_notes": [f"Effective safety mode is {effective_safety_mode}."],
        }

    if (
        _RELATION_BATCH_TOOL_RE.search(normalized_question)
        and _RELATION_BATCH_CONTRACT_RE.search(normalized_question)
    ):
        return _relation_batch_contract_response(contract, effective_safety_mode)

    import_guidance = _object_memory_guidance(contract, normalized_question, effective_safety_mode)
    if import_guidance is not None:
        return import_guidance

    matched_task_classes = _match_task_classes(contract, normalized_question)
    if not matched_task_classes:
        return _unclear_response(contract, normalized_question, effective_safety_mode)

    if len(matched_task_classes) > 1:
        return _ambiguous_response(contract, matched_task_classes, effective_safety_mode)

    return _matched_route_response(
        contract=contract,
        task_class_name=matched_task_classes[0],
        question=normalized_question,
        effective_safety_mode=effective_safety_mode,
    )


def _relation_batch_contract_response(contract: dict[str, Any], effective_safety_mode: str) -> dict[str, Any]:
    documentation = contract["tool_contract"]["create_relations_batch"]["item_contract_documentation"]
    return {
        "answer": (
            "create_relations_batch (createRelationsBatch) argument contract:\n"
            + "\n".join(documentation["rules"])
            + "\nIllustrative argument example (UUIDs are placeholders, not selected targets):\n```json\n"
            + json.dumps(documentation["argument_example"], ensure_ascii=False, indent=2)
            + "\n```"
        ),
        "next_calls": [],
        "avoid_tools": _all_mutating_tool_names(contract),
        "safety_notes": [
            f"Effective safety mode is {effective_safety_mode}.",
            "This is contract documentation only; no realm discovery is required to read it.",
            "The example grants no write authorization and is not a recommendation to execute a mutation.",
        ],
    }


def _normalize_safety_mode(contract: dict[str, Any], safety_mode: str) -> str:
    normalized = (safety_mode or "read_only").strip().lower().replace("-", "_")
    for mode_name, mode in contract["safety_modes"].items():
        aliases = {alias.replace("-", "_") for alias in mode.get("aliases", [])}
        if normalized == mode_name or normalized in aliases:
            return mode_name
    return "read_only"


def _match_task_classes(contract: dict[str, Any], question: str) -> list[str]:
    question_lower = question.lower()
    explicit_task_class = _explicit_task_class(contract, question_lower)
    if explicit_task_class:
        return [explicit_task_class]
    if _REALM_DECLARATION_NOT_FOUND_RE.search(question) or _REALM_DECLARATION_PUBLICATION_RE.search(question):
        return ["realm_declaration"]
    if _ABOUT_ONTO_RE.search(question):
        return ["semantic_orientation"]
    if _ABOUT_REALM_RE.search(question):
        return ["realm_declaration"]
    if _realm_agent_discovery_requested(question):
        return ["realm_agents"]
    if _entity_provenance_requested(question):
        return ["object_search"]
    if _cross_realm_clone_requested(question):
        return ["cross_realm_clone"]
    if _bug_lifecycle_or_defect_requested(question_lower):
        return ["bug_lifecycle"]
    if _has_named_assignment(question, "artifact_path"):
        return ["memory"]
    if _existing_link_representation_requested(question):
        return ["diagram_work"]

    matches: list[str] = []
    for task_class_name, task_class in contract["task_classes"].items():
        keywords = task_class.get("keywords", [])
        if any(_keyword_matches(question_lower, keyword) for keyword in keywords):
            matches.append(task_class_name)
    if "memory" in matches and "workspace_setup" in matches and not _workspace_management_requested(question_lower):
        matches.remove("workspace_setup")
    if "object_search" in matches and _field_value_search_requested(question):
        return ["object_search"]
    return matches


def _workspace_management_requested(question_lower: str) -> bool:
    return bool(
        re.search(
            r"\b(?:create|update|rename|delete|remove|manage)\s+(?:(?:a|an|the|current|new|named)\s+)?"
            r"(?:realm|workspace|space)\b",
            question_lower,
        )
    )


def _explicit_task_class(contract: dict[str, Any], question_lower: str) -> str:
    match = _ROUTE_DIRECTIVE_RE.search(question_lower)
    if not match:
        return ""
    route_name = match.group("route").replace("-", "_")
    task_class_name = _PUBLIC_ROUTE_ALIASES.get(route_name, route_name)
    if task_class_name in contract["task_classes"]:
        return task_class_name
    return ""


def _keyword_matches(question_lower: str, keyword: str) -> bool:
    keyword_lower = keyword.lower()
    pattern = r"(?<![a-z0-9_])" + re.escape(keyword_lower) + r"(?![a-z0-9_])"
    return bool(re.search(pattern, question_lower))


def _is_scope_glossary_prompt(question: str) -> bool:
    return bool(question and _SCOPE_GLOSSARY_RE.search(question))


def _detect_intent(question: str) -> str:
    if _realm_agent_admission_requested(question):
        return "write"
    if _LIFECYCLE_RE.search(question):
        return "lifecycle"
    if _DESTRUCTIVE_RE.search(question):
        return "destructive"
    if _WRITE_RE.search(question):
        return "write"
    return "read"


def _has_confirmation(question: str) -> bool:
    return bool(_CONFIRMATION_RE.search(question))


def _scope_guard_response(effective_safety_mode: str) -> dict[str, Any]:
    return {
        "answer": (
            "This tool routes actionable Onto MCP work. It does not answer glossary or encyclopedia prompts. "
            "Ask for a concrete MCP goal such as finding an object, inspecting templates, updating a diagram, "
            "or planning a safe delete sequence."
        ),
        "next_calls": [],
        "clarifying_question": "What actionable Onto MCP task should I route, and what inputs are already known?",
        "avoid_tools": _all_mutating_tool_names(load_agent_contract()),
        "safety_notes": [
            f"Effective safety mode is {effective_safety_mode}.",
            "No Onto MCP tool sequence should be selected until the request is an operational MCP goal.",
        ],
    }


def _general_onboarding_response(contract: dict[str, Any], effective_safety_mode: str) -> dict[str, Any]:
    return {
        "answer": (
            "Use this as the first Onto MCP routing call. Provide the user's goal and known inputs; start with "
            "realm discovery before realm-scoped tools."
        ),
        "next_calls": [
            _next_call(
                1,
                "list_available_realms",
                "Discover accessible realms and choose the realm_id for the user's goal.",
            )
        ],
        "clarifying_question": "What Onto MCP goal should be routed, and which names or IDs are already known?",
        "avoid_tools": _all_mutating_tool_names(contract),
        "safety_notes": [
            f"Effective safety mode is {effective_safety_mode}.",
            "Keep write, destructive, lifecycle, admin-like, and high-risk tools out of next_calls until intent and required IDs are explicit.",
        ],
    }


def _unclear_response(contract: dict[str, Any], question: str, effective_safety_mode: str) -> dict[str, Any]:
    return {
        "answer": (
            "The request is not specific enough to choose an Onto MCP tool sequence. Safe discovery can start, "
            "but mutation or deletion must wait for a concrete goal."
        ),
        "next_calls": [
            _next_call(
                1,
                "list_available_realms",
                "Safe discovery of accessible realms while the actionable MCP goal is clarified.",
            )
        ],
        "clarifying_question": (
            "Which Onto MCP goal should be routed: find/read/update/delete templates, objects, diagrams, "
            "relations, memory artifacts, or workspace state?"
        ),
        "avoid_tools": _all_mutating_tool_names(contract),
        "safety_notes": [
            f"Effective safety mode is {effective_safety_mode}.",
            f"Do not invent a tool sequence for this unclear request: {question}",
        ],
    }


def _ambiguous_response(
    contract: dict[str, Any],
    matched_task_classes: list[str],
    effective_safety_mode: str,
) -> dict[str, Any]:
    candidate_families = _families_for_task_classes(contract, matched_task_classes)
    return {
        "answer": "The request matches more than one Onto MCP route. Use only safe discovery until the route is clarified.",
        "next_calls": [
            _next_call(
                1,
                "list_available_realms",
                "Discover accessible realms; this is safe before disambiguating the route.",
            )
        ],
        "clarifying_question": "Which route should be used: " + ", ".join(matched_task_classes) + "?",
        "avoid_tools": _blocked_tool_names(contract, candidate_families, effective_safety_mode, "", require_ids=True),
        "safety_notes": [
            f"Effective safety mode is {effective_safety_mode}.",
            "Ambiguous requests must not produce immediate write, destructive, lifecycle, admin-like, or high-risk next calls.",
        ],
    }


def _matched_route_response(
    *,
    contract: dict[str, Any],
    task_class_name: str,
    question: str,
    effective_safety_mode: str,
) -> dict[str, Any]:
    intent = _detect_intent(question)
    route = _route_for_task_class(task_class_name, question)
    family_names = contract["task_classes"][task_class_name]["families"]
    next_calls = route["next_calls"](question, effective_safety_mode, contract)
    avoid_tools = _blocked_tool_names(
        contract,
        family_names,
        effective_safety_mode,
        question,
        require_ids=intent in {"write", "destructive", "lifecycle"},
    )
    next_call_tools = {call["tool"] for call in next_calls}
    avoid_tools = [tool_name for tool_name in avoid_tools if tool_name not in next_call_tools]
    if route["name"] == "cross_realm_clone_write" and effective_safety_mode != "write_intent":
        avoid_tools = _dedupe_strings([*avoid_tools, "clone_object_to_realm"])
    if route["name"] == "entity_provenance":
        avoid_tools = _dedupe_strings(
            [
                *avoid_tools,
                *_all_mutating_tool_names(contract),
                "clone_object_to_realm",
                "get_clone_object_to_realm_result",
                "search_objects",
                "search_entities",
                "search_entities_by_fields",
                "search_entities_with_related_meta",
                "search_entities_by_relations",
                "search_relation_templates",
            ]
        )
    if task_class_name == "realm_declaration":
        avoid_tools = _realm_declaration_avoid_tools(contract, next_call_tools)
    safety_notes = _route_safety_notes(
        contract=contract,
        route_name=route["name"],
        family_names=family_names,
        question=question,
        effective_safety_mode=effective_safety_mode,
        intent=intent,
        avoid_tools=avoid_tools,
    )

    response: dict[str, Any] = {
        "answer": route["answer"](effective_safety_mode),
        "next_calls": next_calls,
    }
    clarifying_question = route["clarifying_question"](question, effective_safety_mode)
    if clarifying_question:
        response["clarifying_question"] = clarifying_question
    if avoid_tools:
        response["avoid_tools"] = avoid_tools
    if safety_notes:
        response["safety_notes"] = safety_notes
    return response


def _route_for_task_class(task_class_name: str, question: str) -> dict[str, Any]:
    question_lower = question.lower()
    if task_class_name == "semantic_orientation":
        return {
            "name": "semantic_orientation",
            "next_calls": lambda _question, _mode, _contract: [
                _next_call(1, "about_onto", "Return the global Onto explanation.")
            ],
            "answer": lambda _mode: "Use about_onto for the global Onto explanation.",
            "clarifying_question": lambda _question, _mode: None,
        }
    if task_class_name == "realm_declaration":
        if _REALM_DECLARATION_PUBLICATION_RE.search(question):
            return {
                "name": "realm_declaration_publication",
                "next_calls": _realm_declaration_publication_next_calls,
                "answer": lambda _mode: (
                    "Initial realm/declaration publication uses the existing MemoryArtifact lifecycle. How-to emits "
                    "only a guidance skeleton: it never receives or validates the approved declaration payload. "
                    "The authorized executor must independently possess the exact owner-approved Constitutional "
                    "Steward package and authority before step 1. Initial publication omits supersedes_artifact_id. "
                    "If any read-back fails or is ambiguous, stop without retry, fallback, or a second candidate."
                ),
                "clarifying_question": _realm_declaration_publication_clarifying_question,
            }
        if _REALM_DECLARATION_NOT_FOUND_RE.search(question):
            return {
                "name": "realm_declaration_not_found",
                "next_calls": lambda _question, _mode, _contract: [],
                "answer": lambda _mode: (
                    "The realm has no published declaration. Report declaration_not_found to the user and stop; "
                    "do not probe, mutate, search another path, call about_onto, or infer a fallback."
                ),
                "clarifying_question": lambda _question, _mode: None,
            }
        return {
            "name": "realm_declaration",
            "next_calls": _realm_declaration_next_calls,
            "answer": lambda _mode: (
                "Use about_realm for the exact accepted/current declaration of one concrete realm. "
                "It does not interpret or execute declaration routes, select residents, authorize calls, or create runs."
            ),
            "clarifying_question": _realm_declaration_clarifying_question,
        }
    if task_class_name == "realm_agents":
        return _realm_agent_route(question)
    if task_class_name == "cross_realm_clone":
        return _cross_realm_clone_route(question)
    if task_class_name == "bug_lifecycle":
        return _bug_lifecycle_route()
    if task_class_name == "object_search":
        if _entity_provenance_requested(question):
            return {
                "name": "entity_provenance",
                "next_calls": _entity_provenance_next_calls,
                "answer": lambda _mode: (
                    "Use one read-only get_entity call with provenance=true to read only the immediate source "
                    "and direct copies of the exact entity."
                ),
                "clarifying_question": _entity_provenance_clarifying_question,
            }
        return {
            "name": "object_search",
            "next_calls": _object_search_next_calls,
            "answer": lambda mode: (
                "Start with realm discovery, then search objects/entities by the known name or filter."
            ),
            "clarifying_question": lambda _question, _mode: None,
        }
    if task_class_name == "diagram_work":
        if _existing_link_representation_requested(question):
            return _existing_link_representation_route()
        if _DESTRUCTIVE_RE.search(question):
            return _diagram_delete_route()
        if "update" in question_lower or "edit" in question_lower or "rename" in question_lower:
            return _diagram_update_route()
        return _diagram_discovery_route()
    if task_class_name == "template_entity_modeling":
        if _DESTRUCTIVE_RE.search(question) and "template" in question_lower:
            return _template_delete_route()
        if "field" in question_lower:
            return _template_field_route()
        return _template_management_route()
    if task_class_name == "memory":
        return _memory_route()
    return _generic_route(task_class_name)


def _realm_declaration_input(question: str) -> tuple[str, bool]:
    assignments = list(
        re.finditer(
            r"(?<![A-Za-z0-9_\"'])realm_id(?![A-Za-z0-9_])\s*(?:=|:|\bis\b)\s*"
            r"(?P<value>\"[^\"]*\"|'[^']*'|[^\s,;]+)",
            question,
            re.IGNORECASE,
        )
    )
    if not assignments:
        return "", False
    if len(assignments) != 1:
        return "", True
    raw = assignments[0].group("value").strip().strip("\"'").rstrip(".:")
    canonical = bool(_REALM_UUID_RE.fullmatch(raw) and raw == raw.lower())
    return (raw if canonical else ""), not canonical


def _realm_declaration_next_calls(
    question: str,
    _effective_safety_mode: str,
    _contract: dict[str, Any],
) -> list[dict[str, Any]]:
    realm_id, invalid = _realm_declaration_input(question)
    if invalid:
        return []
    if realm_id:
        return [
            _next_call(
                1,
                "about_realm",
                "Resolve only the exact accepted/current realm/declaration artifact; do not interpret or execute its routes.",
                params={"realm_id": realm_id},
            )
        ]
    return [
        _next_call(1, "list_available_realms", "Select the concrete realm_id to describe."),
        _next_call(
            2,
            "about_realm",
            "Resolve only the selected realm's exact accepted/current realm/declaration artifact.",
            missing_args=[_missing_arg("realm_id", "list_available_realms")],
        ),
    ]


def _realm_declaration_publication_next_calls(
    question: str,
    effective_safety_mode: str,
    _contract: dict[str, Any],
) -> list[dict[str, Any]]:
    realm_id, invalid = _realm_declaration_input(question)
    if (
        effective_safety_mode != "lifecycle_intent"
        or invalid
        or not realm_id
        or not _realm_declaration_initial_state_is_exact(question)
    ):
        return []

    artifact_dependency = [_missing_arg("artifact_id", "create_memory_artifact_draft")]
    package_dependencies = [
        _missing_arg(field_name, _REALM_DECLARATION_PACKAGE_SOURCE)
        for field_name in _REALM_DECLARATION_PACKAGE_FIELDS
    ]
    return [
        _next_call(
            1,
            "create_memory_artifact_draft",
            "Create the exact owner-approved Constitutional Steward initial declaration candidate; package values "
            "must be supplied directly by the authorized execution flow, not by how-to.",
            params={
                "realm_id": realm_id,
                "artifact_path": "realm/declaration",
                "artifact_kind": "decision",
                "write_mode": "replace",
            },
            missing_args=package_dependencies,
        ),
        _next_call(
            2,
            "get_memory_artifact",
            "Read back the same artifact and require draft status plus exact fields/body and the expected body SHA "
            "from the approved package; stop on any failed or ambiguous read-back.",
            params={"realm_id": realm_id},
            missing_args=artifact_dependency,
        ),
        _next_call(
            3,
            "submit_memory_artifact",
            "Submit the same verified initial declaration candidate.",
            params={"realm_id": realm_id},
            missing_args=artifact_dependency,
        ),
        _next_call(
            4,
            "get_memory_artifact",
            "Read back the same artifact and require proposed status plus unchanged fields/body/SHA; stop on any "
            "failed or ambiguous read-back.",
            params={"realm_id": realm_id},
            missing_args=artifact_dependency,
        ),
        _next_call(
            5,
            "accept_memory_artifact",
            "Accept the same verified proposed declaration candidate under the separately authorized lifecycle flow.",
            params={"realm_id": realm_id},
            missing_args=artifact_dependency,
        ),
        _next_call(
            6,
            "get_memory_artifact",
            "Read back the same artifact and require accepted status plus unchanged fields/body/SHA; stop on any "
            "failed or ambiguous read-back.",
            params={"realm_id": realm_id},
            missing_args=artifact_dependency,
        ),
        _next_call(
            7,
            "get_memory_artifact_by_path",
            "Require realm/declaration to resolve the same accepted/current artifact id with the exact body/SHA; "
            "stop on any failed or ambiguous read-back.",
            params={"realm_id": realm_id, "artifact_path": "realm/declaration"},
        ),
        _next_call(
            8,
            "about_realm",
            "Require the accepted_current projection for the same realm with the exact body/body SHA from the "
            "approved package; stop on any failed or ambiguous read-back.",
            params={"realm_id": realm_id},
        ),
    ]


def _realm_declaration_initial_state_is_exact(question: str) -> bool:
    return bool(
        _REALM_DECLARATION_NOT_FOUND_RE.search(question)
        and not _REALM_DECLARATION_CONFLICTING_STATE_RE.search(question)
    )


def _realm_declaration_publication_clarifying_question(
    question: str,
    effective_safety_mode: str,
) -> str | None:
    if effective_safety_mode != "lifecycle_intent":
        return "Use safety_mode=lifecycle_intent to receive initial declaration lifecycle guidance."
    realm_id, invalid = _realm_declaration_input(question)
    if invalid:
        return "Provide exactly one realm_id as a canonical lowercase hyphenated UUID."
    if not realm_id:
        return "Provide realm_id as a canonical lowercase hyphenated UUID."
    if _REALM_DECLARATION_CONFLICTING_STATE_RE.search(question):
        return "Provide one non-conflicting observed about_realm -> declaration_not_found result as initial-state evidence."
    if not _REALM_DECLARATION_NOT_FOUND_RE.search(question):
        return "Provide the observed about_realm -> declaration_not_found result as initial-state evidence."
    return None


def _realm_declaration_clarifying_question(question: str, _mode: str) -> str | None:
    realm_id, invalid = _realm_declaration_input(question)
    if invalid:
        return "Provide realm_id as a canonical lowercase hyphenated UUID without surrounding whitespace."
    if not realm_id:
        return None
    return None


def _realm_agent_discovery_requested(question: str) -> bool:
    return bool(_realm_agent_intent(question))


def _realm_agent_intent(question: str) -> str:
    question_lower = question.lower()
    if _realm_agent_admission_requested(question):
        return "admission"
    if _realm_agent_preflight_requested(question):
        return "governance_preflight"

    has_slug_label = _has_named_assignment(question, "slug") or _has_named_assignment(question, "my_slug")
    has_charter = bool(re.search(r"(?:\bcharter\b|чартер)", question_lower))
    has_constitution = "realm/agents/constitution" in question_lower or bool(
        re.search(r"(?:\bconstitution\b|конституц)", question_lower)
    )
    has_registry = "realm/agents/registry" in question_lower or bool(
        re.search(r"(?:\bregistry\b|реестр)", question_lower)
    )
    has_identity_context = bool(
        re.search(
            r"(?:\bmy_slug\b|\bslug\b|\bfind\s+(?:myself|self)\b|найди\s+себя|"
            r"действуй\s+по\s+(?:своему|моему)\s+чартер)",
            question_lower,
        )
    )
    explicit_prefix = bool(
        re.search(r"(?:\bbootstrap[_ -]?prefix\b|realm-agent\s+bootstrap|realm agent\s+bootstrap)", question_lower)
    )
    recovery_context = bool(
        re.search(r"(?:restore|recover).{0,24}(?:agent|context)|восстанов(?:ить|и).{0,24}контекст", question_lower)
    )
    if explicit_prefix or (
        has_constitution
        and has_registry
        and (has_identity_context or has_charter or recovery_context)
    ):
        return "bootstrap_prefix"

    identity_language = bool(
        re.search(
            r"(?:\brealm[- ]agent\b|\bagent\s+slug\b|\bexact\s+slug\b|"
            r"\bcan\b.{0,24}\bboot\b|\bboot\b.{0,24}\bagent\b|"
            r"realm-агент|агент\s+пространства|slug\s+агента|"
            r"может\s+ли|загруз(?:ить|иться)|запустить\s+агента|проверь)",
            question_lower,
        )
    )
    if has_charter and (has_slug_label or identity_language):
        return "identity_and_charter"
    if has_slug_label and identity_language:
        return "identity_decision"
    if identity_language and bool(re.search(r"(?:\bboot\b|может\s+ли|загруз)", question_lower)):
        return "identity_decision"

    list_language = bool(
        re.search(
            r"(?:\blist\b.{0,24}\brealm[- ]agents?\b|\bwhich\s+(?:realm[- ]+)?agents\b|"
            r"список\s+агентов|агенты\s+пространства|обитатели\s+пространства|"
            r"покажи.{0,24}агент)",
            question_lower,
        )
    )
    return "list" if list_language else ""


def _realm_agent_route(question: str) -> dict[str, Any]:
    intent = _realm_agent_intent(question) or "list"
    return {
        "name": f"realm_agents_{intent}",
        "next_calls": _realm_agent_next_calls,
        "answer": lambda mode: _realm_agent_answer(intent),
        "clarifying_question": lambda current_question, _mode: _realm_agent_clarifying_question(
            current_question, intent
        ),
    }


def _realm_agent_answer(intent: str) -> str:
    if intent == "admission":
        return (
            "Use exactly one OWNER-only high-risk admit_realm_agent call with the closed candidate. "
            "Do not add a preflight, confirm argument, client fingerprint, or generic lifecycle chain."
        )
    if intent == "governance_preflight":
        return (
            "Use the dedicated read-only realm-agent governance-proposal preflight "
            "without counting votes or mutating governance."
        )
    if intent == "bootstrap_prefix":
        return (
            "Use the read-only realm-agent bootstrap prefix: read the accepted/current constitution and registry, "
            "validate the exact slug, then read the charter only after get_realm_agent returns "
            "valid_active_resident with boot_allowed=true. Every other result stops and reports a blocker. "
            "After the accepted/current charter is read, follow its recovery list in order and restore working state "
            "from the role's own zone; stop without substitution if a required source is unavailable, forbidden, "
            "malformed, or conflicts with governance. This plan yields only bootstrap_prefix_complete: it does not "
            "inspect the charter, complete recovery, assemble a verified boot package, launch an executor, or grant authorization."
        )
    if intent == "identity_and_charter":
        return (
            "Validate the exact case-sensitive slug with get_realm_agent, then read its accepted/current charter only "
            "after valid_active_resident with boot_allowed=true. Every other result stops and reports a blocker. "
            "The charter then defines ordered recovery and role-zone working-state restoration; this guidance does not "
            "inspect or execute that continuation, launch an executor, or grant authorization."
        )
    if intent == "identity_decision":
        return "Use get_realm_agent for the exact case-sensitive realm-agent boot identity decision."
    return "Use list_realm_agents to list and validate the current realm-agent registry residents."


def _realm_agent_next_calls(
    question: str,
    effective_safety_mode: str,
    contract: dict[str, Any],
) -> list[dict[str, Any]]:
    intent = _realm_agent_intent(question) or "list"
    state = _realm_agent_input_state(question)
    if state["realm_error"]:
        return []
    if state["slug_error"] and (not state["realm_id"] or intent != "bootstrap_prefix"):
        return []

    realm_id = state["realm_id"]
    slug = state["slug"]
    realm_missing = [] if realm_id else [_missing_arg("realm_id", "list_available_realms")]
    if intent == "admission":
        if "high_risk" not in contract["safety_modes"][effective_safety_mode]["allows"]:
            return []
        params: dict[str, Any] = {}
        if realm_id:
            params["realm_id"] = realm_id
        return [
            _next_call(
                1,
                "admit_realm_agent",
                (
                    "Perform the owner's exact single-role admission instruction with the bare closed candidate; "
                    "retry the same call only when outcome_unknown says retry_exact_admission."
                ),
                params=params,
                missing_args=[
                    *realm_missing,
                    _missing_arg("candidate", "user_input"),
                ],
            )
        ]
    if intent == "governance_preflight":
        proposal_artifact_id = _named_input_value(
            question,
            "proposal_artifact_id",
        )
        missing_args = list(realm_missing)
        if not proposal_artifact_id:
            missing_args.append(
                _missing_arg("proposal_artifact_id", "user_input")
            )
        params: dict[str, Any] = {}
        if realm_id:
            params["realm_id"] = realm_id
        if proposal_artifact_id:
            params["proposal_artifact_id"] = proposal_artifact_id
        return [
            _next_call(
                1,
                "preflight_realm_agent_governance_proposal",
                (
                    "Structurally validate the exact proposed Constitution, "
                    "charter, or registry without counting votes or mutating "
                    "governance."
                ),
                params=params,
                missing_args=missing_args,
            )
        ]
    if intent == "list":
        return [
            _next_call(
                1,
                "list_realm_agents",
                "List and validate every current realm-agent registry row without generic memory search.",
                params={"realm_id": realm_id} if realm_id else {},
                missing_args=realm_missing,
            )
        ]

    calls: list[dict[str, Any]] = []
    if intent == "bootstrap_prefix":
        for artifact_path, purpose in (
            ("realm/agents/constitution", "Read the accepted/current realm constitution as the first bootstrap-prefix source."),
            ("realm/agents/registry", "Read the accepted/current realm-agent registry before validating the exact slug."),
        ):
            calls.append(
                _next_call(
                    len(calls) + 1,
                    "get_memory_artifact_by_path",
                    purpose,
                    params={"realm_id": realm_id, "artifact_path": artifact_path}
                    if realm_id
                    else {"artifact_path": artifact_path},
                    missing_args=list(realm_missing),
                )
            )
        if state["slug_error"]:
            return calls

    get_missing = list(realm_missing)
    if not slug:
        get_missing.append(_missing_arg("slug", "user_input"))
    get_params: dict[str, Any] = {}
    if realm_id:
        get_params["realm_id"] = realm_id
    if slug:
        get_params["slug"] = slug
    calls.append(
        _next_call(
            len(calls) + 1,
            "get_realm_agent",
            "Validate the whole current registry and the exact case-sensitive slug boot identity decision.",
            params=get_params,
            missing_args=get_missing,
        )
    )
    if intent in {"bootstrap_prefix", "identity_and_charter"} and slug:
        charter_params = {"artifact_path": f"realm/agents/{slug}/charter"}
        if realm_id:
            charter_params["realm_id"] = realm_id
        calls.append(
            _next_call(
                len(calls) + 1,
                "get_memory_artifact_by_path",
                "Only after get_realm_agent returns valid_active_resident with boot_allowed=true, read the exact accepted/current charter; every other result stops and reports a blocker.",
                params=charter_params,
                missing_args=list(realm_missing),
            )
        )
    return calls


def _realm_agent_input_state(question: str) -> dict[str, str]:
    realm_present, realm_raw = _named_scalar_assignment(question, "realm_id")
    realm_id = realm_raw.lower() if realm_present and _REALM_UUID_RE.fullmatch(realm_raw) else ""
    realm_error = "realm_id_invalid_uuid" if realm_present and not realm_id else ""

    slug_values: dict[str, str] = {}
    slug_error = ""
    for label in ("my_slug", "slug"):
        present, raw = _named_scalar_assignment(question, label)
        if not present:
            continue
        if not raw:
            slug_error = "slug_required"
            continue
        if not _REALM_AGENT_SLUG_RE.fullmatch(raw) or len(raw) > 64:
            slug_error = "slug_invalid_format"
            continue
        slug_values[label] = raw
    if len(set(slug_values.values())) > 1:
        slug_error = "slug_conflict"
    slug = next(iter(slug_values.values()), "") if not slug_error else ""
    return {
        "realm_id": realm_id,
        "realm_error": realm_error,
        "slug": slug,
        "slug_error": slug_error,
    }


def _realm_agent_clarifying_question(question: str, intent: str) -> str | None:
    state = _realm_agent_input_state(question)
    realm_missing = not state["realm_id"] and not state["realm_error"]
    if state["realm_error"]:
        return "Provide a canonical hyphenated realm_id UUID without surrounding whitespace."
    if intent == "admission":
        if realm_missing:
            return (
                "Provide the exact realm_id and the complete closed RealmAgentAdmissionCandidateV1 "
                "from the owner-instructed admission workflow."
            )
        return (
            "Provide the complete closed RealmAgentAdmissionCandidateV1 from the owner-instructed "
            "admission workflow."
        )
    if intent == "governance_preflight":
        if not _named_input_value(question, "proposal_artifact_id"):
            return "Which exact proposal_artifact_id should be structurally preflighted?"
        return None
    if state["slug_error"]:
        if state["slug_error"] == "slug_required":
            slug_text = "provide a non-empty exact case-sensitive my_slug (or slug)."
        elif state["slug_error"] == "slug_invalid_format":
            slug_text = "provide my_slug (or slug) as one 1-64 character case-sensitive ASCII path segment."
        else:
            slug_text = "resolve the my_slug and slug conflict by providing one exact case-sensitive value."
        if realm_missing:
            return f"Provide the exact realm_id. Also {slug_text[0].lower() + slug_text[1:]}"
        if state["slug_error"] == "slug_conflict":
            return "my_slug and slug conflict; provide one exact case-sensitive value."
        return slug_text[0].upper() + slug_text[1:]
    slug_required = intent not in {"list", "governance_preflight", "admission"} and not state["slug"]
    if realm_missing and slug_required:
        if intent == "bootstrap_prefix":
            return "Provide the exact realm_id and exact case-sensitive my_slug (or slug) for the realm-agent bootstrap prefix."
        return "Provide the exact realm_id and exact case-sensitive my_slug (or slug) for exact realm-agent validation."
    if realm_missing:
        if intent == "bootstrap_prefix":
            return "Provide the exact realm_id for the realm-agent bootstrap prefix."
        if intent == "list":
            return "Provide the exact realm_id for realm-agent discovery."
        return "Provide the exact realm_id for exact realm-agent validation."
    if slug_required:
        return "Provide the exact case-sensitive my_slug (or slug) to validate."
    return None


def _realm_agent_preflight_requested(question: str) -> bool:
    question_lower = question.lower()
    return bool(
        _named_input_value(question, "proposal_artifact_id")
        or (
            ("preflight" in question_lower or "pre-flight" in question_lower)
            and (
                "governance" in question_lower
                or "charter" in question_lower
                or "registry" in question_lower
                or "realm agent" in question_lower
                or "realm-agent" in question_lower
            )
        )
    )


def _realm_agent_admission_requested(question: str) -> bool:
    question_lower = question.lower()
    return bool(
        re.search(
            r"(?:\badmit\b.{0,32}\brealm[- ]agent\b|"
            r"\bregister\b.{0,32}\b(?:new\s+)?(?:realm[- ]agent|agent\s+role)\b|"
            r"проверь\s+и\s+зарегистрируй|"
            r"зарегистрируй.{0,32}(?:новую\s+)?(?:агентную\s+роль|агента\s+пространства))",
            question_lower,
        )
    )


def _cross_realm_clone_requested(question: str) -> bool:
    question_lower = question.lower()
    return bool(
        "clone_object_to_realm" in question_lower
        or "get_clone_object_to_realm_result" in question_lower
        or re.search(r"\b(?:cross[- ]realm clone|clone object to realm|clone timeout recovery)\b", question_lower)
    )


def _entity_provenance_requested(question: str) -> bool:
    question_lower = question.lower()
    return bool(
        "provenance" in question_lower
        or re.search(r"\bimmediate[- ]source\b", question_lower)
        or re.search(r"\bdirect[- ]cop(?:y|ies)\b", question_lower)
    )


def _entity_provenance_inputs(question: str) -> dict[str, Any]:
    _realm_present, realm_id = _named_scalar_assignment(question, "realm_id")
    _entity_present, entity_id = _named_scalar_assignment(question, "entity_id")
    if not entity_id:
        _object_present, entity_id = _named_scalar_assignment(question, "object_id")
    inputs: dict[str, Any] = {}
    if _REALM_UUID_RE.fullmatch(realm_id) and realm_id == realm_id.lower():
        inputs["realm_id"] = realm_id
    if _REALM_UUID_RE.fullmatch(entity_id) and entity_id == entity_id.lower():
        inputs["entity_id"] = entity_id
    if len(inputs) == 2:
        inputs["provenance"] = True
    return inputs


def _entity_provenance_next_calls(
    question: str,
    _effective_safety_mode: str,
    _contract: dict[str, Any],
) -> list[dict[str, Any]]:
    inputs = _entity_provenance_inputs(question)
    if set(inputs) != {"realm_id", "entity_id", "provenance"}:
        return []
    return [
        _next_call(
            1,
            "get_entity",
            "Read exactly one hop of provenance with the existing entity GET; do not clone, recover, search, traverse relations, or write.",
            params=inputs,
        )
    ]


def _entity_provenance_clarifying_question(
    question: str,
    _effective_safety_mode: str,
) -> str | None:
    inputs = _entity_provenance_inputs(question)
    missing = [name for name in ("realm_id", "entity_id") if name not in inputs]
    if missing:
        return "Provide canonical lowercase hyphenated UUID values for: " + ", ".join(missing) + "."
    return None


def _cross_realm_clone_is_result_read(question: str) -> bool:
    question_lower = question.lower()
    return bool(
        "get_clone_object_to_realm_result" in question_lower
        or re.search(r"\b(?:unresolved|unknown|ambiguous|timeout)\b.{0,48}\bclone\b", question_lower)
        or re.search(r"\bclone\b.{0,48}\b(?:result|recovery|unresolved|unknown|ambiguous|timeout)\b", question_lower)
    )


def _cross_realm_clone_inputs(question: str, *, result_read: bool) -> dict[str, str]:
    names = ["source_realm_id", "source_object_id", "target_realm_id"]
    if not result_read:
        names.append("target_template_id")
    inputs = {name: _named_scalar_assignment(question, name)[1] for name in names}
    return {
        name: value
        for name, value in inputs.items()
        if _REALM_UUID_RE.fullmatch(value) and value == value.lower()
    }


def _cross_realm_clone_route(question: str) -> dict[str, Any]:
    result_read = _cross_realm_clone_is_result_read(question)
    return {
        "name": "cross_realm_clone_result" if result_read else "cross_realm_clone_write",
        "next_calls": _cross_realm_clone_next_calls,
        "answer": lambda _mode: (
            "Use only the repeatable read-only clone-result lookup; it never issues a POST."
            if result_read
            else "Use the dedicated cross-realm clone write only with complete exact inputs and write_intent; it issues one POST and never retries the write."
        ),
        "clarifying_question": _cross_realm_clone_clarifying_question,
    }


def _cross_realm_clone_next_calls(
    question: str,
    effective_safety_mode: str,
    contract: dict[str, Any],
) -> list[dict[str, Any]]:
    result_read = _cross_realm_clone_is_result_read(question)
    inputs = _cross_realm_clone_inputs(question, result_read=result_read)
    required = 3 if result_read else 4
    if len(inputs) != required:
        return []
    if result_read:
        return [
            _next_call(
                1,
                "get_clone_object_to_realm_result",
                "Perform exactly one read-only result GET after an unresolved clone outcome; never replay the clone POST.",
                params=inputs,
            )
        ]
    if effective_safety_mode != "write_intent":
        return []
    return [
        _next_call(
            1,
            "clone_object_to_realm",
            "Perform exactly one cross-realm clone POST with no pre-read, generic CRUD composition, traversal, UUID generation, or automatic write retry.",
            params=inputs,
        )
    ]


def _cross_realm_clone_clarifying_question(
    question: str,
    effective_safety_mode: str,
) -> str | None:
    result_read = _cross_realm_clone_is_result_read(question)
    names = ["source_realm_id", "source_object_id", "target_realm_id"]
    if not result_read:
        names.append("target_template_id")
    inputs = _cross_realm_clone_inputs(question, result_read=result_read)
    missing = [name for name in names if name not in inputs]
    if missing:
        return "Provide canonical lowercase hyphenated UUID values for: " + ", ".join(missing) + "."
    if not result_read and effective_safety_mode != "write_intent":
        return "Rerun with safety_mode=write_intent to issue the single clone POST."
    return None


def _object_search_next_calls(question: str, _effective_safety_mode: str, _contract: dict[str, Any]) -> list[dict[str, Any]]:
    name_filter = _known_name_param(question, "object")
    if _field_value_search_requested(question):
        field_value = _named_input_value(question, "field_value") or _named_input_value(question, "value")
        field_id = _named_input_value(question, "field_id")
        field_filters = [{"field_id": field_id, "value": field_value}] if field_id and field_value else None
        return [
            _next_call(1, "list_available_realms", "Discover the realm_id to search in."),
            _next_call(
                2,
                "search_templates",
                "Find the relevant template so get_template can expose field ids for field-value lookup.",
                missing_args=[_missing_arg("realm_id", "list_available_realms")],
            ),
            _next_call(
                3,
                "get_template",
                "Inspect the relevant template to obtain the field_id for the requested field name, such as INN or OGRN.",
                missing_args=[
                    _missing_arg("realm_id", "list_available_realms"),
                    _missing_arg("template_id", "search_templates"),
                ],
            ),
            _next_call(
                4,
                "search_entities_by_fields",
                "Search entities by exact template field values. Call with field_filters=[{'field_id': '<id from get_template>', 'value': '<exact value>'}], first=0, offset=100. Do not use metaFieldUuid; offset is page size, not skip.",
                params={"field_filters": field_filters, "first": 0, "offset": 100} if field_filters else {"first": 0, "offset": 100},
                missing_args=[
                    _missing_arg("realm_id", "list_available_realms"),
                    _missing_arg("field_filters", "get_template"),
                ],
            ),
        ]

    calls = [
        _next_call(1, "list_available_realms", "Discover the realm_id to search in."),
        _next_call(
            2,
            "search_objects",
            "Search objects by the known name or object filter.",
            params={"name_filter": name_filter, "first": 0, "offset": 100},
            missing_args=[_missing_arg("realm_id", "list_available_realms")],
        ),
    ]
    calls.append(
        _next_call(
            len(calls) + 1,
            "search_entities",
            "Run the entity search variant if object search needs confirmation or template filtering.",
            params={"name_filter": name_filter, "first": 0, "offset": 100},
            missing_args=[_missing_arg("realm_id", "list_available_realms")],
        )
    )

    return calls


def _field_value_search_requested(question: str) -> bool:
    question_lower = question.lower()
    return any(
        marker in question_lower
        for marker in ("field value", "by field", "field_id", "field filter", "inn", "ogrn", "инн", "огрн")
    )


def _template_management_route() -> dict[str, Any]:
    return {
        "name": "template_management",
        "next_calls": _template_management_next_calls,
        "answer": lambda mode: (
            "Start with realm discovery, then search/read templates. In read_only mode, template writes and deletes are only avoided actions."
        ),
        "clarifying_question": lambda question, _mode: (
            None
            if _has_known_template_name(question)
            else "Which template name/filter and template action should be routed after realm discovery?"
        ),
    }


def _template_management_next_calls(question: str, _effective_safety_mode: str, _contract: dict[str, Any]) -> list[dict[str, Any]]:
    name_part = _known_name_param(question, "template")
    return [
        _next_call(1, "list_available_realms", "Discover the realm_id for template work."),
        _next_call(
            2,
            "search_templates",
            "Find candidate templates and exact template_id values.",
            params={"name_part": name_part},
            missing_args=[_missing_arg("realm_id", "list_available_realms")],
        ),
        _next_call(
            3,
            "get_template",
            "Inspect the selected template before any write or delete decision.",
            missing_args=[
                _missing_arg("realm_id", "list_available_realms"),
                _missing_arg("template_id", "search_templates"),
            ],
        ),
    ]


def _template_delete_route() -> dict[str, Any]:
    return {
        "name": "template_delete",
        "next_calls": _template_management_next_calls,
        "answer": lambda mode: (
            "Do not delete by name. Discover the realm, search the template, inspect the exact template_id, "
            "then require explicit operator confirmation before delete_template can be considered."
        ),
        "clarifying_question": lambda _question, _mode: (
            "After search_templates/get_template identify exact realm_id and template_id, does the operator explicitly confirm deletion?"
        ),
    }


def _template_field_route() -> dict[str, Any]:
    return {
        "name": "template_field",
        "next_calls": _template_management_next_calls,
        "answer": lambda mode: "Find the template first; field writes/deletes are not immediate next calls without exact IDs and write intent.",
        "clarifying_question": lambda _question, _mode: "Which field operation and field payload should be routed after the template is identified?",
    }


def _diagram_discovery_route() -> dict[str, Any]:
    return {
        "name": "diagram_discovery",
        "next_calls": _diagram_discovery_next_calls,
        "answer": lambda mode: "Start with realm discovery, then search and inspect diagrams before any diagram mutation.",
        "clarifying_question": lambda _question, _mode: None,
    }


def _existing_link_representation_route() -> dict[str, Any]:
    return {
        "name": "existing_link_representation",
        "next_calls": _existing_link_representation_next_calls,
        "answer": lambda mode: (
            "Use create_existing_link_representation with the exact diagram and two representation ids plus the "
            "relation type name. It performs one POST, and the backend may create the subject relation when it is absent. "
            "At most one link total may exist between the same unordered pair of represented objects: an existing "
            "A-to-B link forbids another A-to-B link and also a B-to-A link, regardless of relation type."
        ),
        "clarifying_question": _existing_link_representation_clarifying_question,
    }


def _existing_link_representation_requested(question: str) -> bool:
    question_lower = question.lower()
    return bool(
        "create_existing_link_representation" in question_lower
        or re.search(r"\b(?:create|add|materialize)\b.{0,48}\bexisting[- ]link representation\b", question_lower)
        or re.search(r"(?:созда|добав|отобраз).{0,64}представлен.{0,32}существующ.{0,24}связ", question_lower)
    )


def _existing_link_representation_inputs(question: str) -> dict[str, str]:
    return {
        input_name: _named_input_value(question, input_name)
        for input_name in (
            "realm_id",
            "diagram_id",
            "start_representation_id",
            "end_representation_id",
            "onto_nodes_link_type_name",
        )
    }


def _existing_link_representation_next_calls(
    question: str,
    effective_safety_mode: str,
    contract: dict[str, Any],
) -> list[dict[str, Any]]:
    inputs = _existing_link_representation_inputs(question)
    write_allowed = "write" in contract["safety_modes"][effective_safety_mode]["allows"]
    if not write_allowed or not all(inputs.values()):
        return []
    return [
        _next_call(
            1,
            "create_existing_link_representation",
            "Create or resolve the link representation with one POST. The backend may create the subject relation when it is absent.",
            params=inputs,
        )
    ]


def _existing_link_representation_clarifying_question(
    question: str,
    effective_safety_mode: str,
) -> str | None:
    inputs = _existing_link_representation_inputs(question)
    missing = [input_name for input_name, value in inputs.items() if not value]
    if missing:
        return "Provide the exact required inputs: " + ", ".join(missing) + "."
    if effective_safety_mode == "read_only":
        return "Rerun with explicit write_intent to create the existing-link representation."
    return None


def _diagram_update_route() -> dict[str, Any]:
    return {
        "name": "diagram_update",
        "next_calls": _diagram_discovery_next_calls,
        "answer": lambda mode: (
            "For a diagram update, first discover realm_id and diagram_id through read-only calls. "
            "update_diagram is not an immediate next call until exact IDs and write_intent are present."
        ),
        "clarifying_question": lambda _question, _mode: (
            "What diagram metadata should change: name, comment, or tag_ids?"
        ),
    }


def _diagram_delete_route() -> dict[str, Any]:
    return {
        "name": "diagram_delete",
        "next_calls": _diagram_discovery_next_calls,
        "answer": lambda mode: (
            "Do not delete a diagram by name. Search and inspect the exact diagram_id, then require explicit operator confirmation."
        ),
        "clarifying_question": lambda _question, _mode: (
            "After search_diagrams/get_diagram identify exact realm_id and diagram_id, does the operator explicitly confirm deletion?"
        ),
    }


def _diagram_discovery_next_calls(question: str, _effective_safety_mode: str, _contract: dict[str, Any]) -> list[dict[str, Any]]:
    name_part = _known_name_param(question, "diagram")
    return [
        _next_call(1, "list_available_realms", "Discover the realm_id for diagram work."),
        _next_call(
            2,
            "search_diagrams",
            "Find candidate diagrams and exact diagram_id values.",
            params={"name_part": name_part, "first": 0, "offset": 100},
            missing_args=[_missing_arg("realm_id", "list_available_realms")],
        ),
        _next_call(
            3,
            "get_diagram",
            "Inspect the selected diagram before any update or delete.",
            missing_args=[
                _missing_arg("realm_id", "list_available_realms"),
                _missing_arg("diagram_id", "search_diagrams"),
            ],
        ),
    ]


def _generic_route(task_class_name: str) -> dict[str, Any]:
    def next_calls(_question: str, _effective_safety_mode: str, _contract: dict[str, Any]) -> list[dict[str, Any]]:
        return [
            _next_call(1, "list_available_realms", "Discover the realm_id for realm-scoped Onto MCP work.")
        ]

    return {
        "name": task_class_name,
        "next_calls": next_calls,
        "answer": lambda mode: "Start with safe realm discovery, then use read-only search/get tools for exact IDs.",
        "clarifying_question": lambda _question, _mode: None,
    }


def _bug_lifecycle_route() -> dict[str, Any]:
    return {
        "name": "bug_lifecycle",
        "next_calls": _bug_lifecycle_next_calls,
        "answer": lambda mode: (
            "For owner-approved single-object bug lifecycle reclassification, read the exact entity, then use "
            "save_entity with the existing entity_id and target meta_entity_id/template_id. For safe defect creation "
            "under an existing bug template, read the template and use save_entity with the provided name, comment, "
            "and meta_entity_id. No new MCP tool or backend endpoint is required."
        ),
        "clarifying_question": _bug_lifecycle_clarifying_question,
    }


def _bug_lifecycle_next_calls(
    question: str,
    effective_safety_mode: str,
    contract: dict[str, Any],
) -> list[dict[str, Any]]:
    if effective_safety_mode == "read_only":
        return _bug_read_only_next_calls(question)
    if _bug_reclassification_requested(question):
        if _bug_reclassification_inputs_ready(question) and _bug_lifecycle_allowed(contract, effective_safety_mode, question):
            return _bug_reclassification_write_next_calls(question)
        return _bug_read_only_next_calls(question)
    if _bug_defect_create_requested(question):
        if _bug_defect_create_inputs_ready(question) and _bug_write_allowed(contract, effective_safety_mode, question):
            return _bug_defect_create_next_calls(question)
        return _bug_read_only_next_calls(question)
    return _bug_read_only_next_calls(question)


def _bug_read_only_next_calls(question: str) -> list[dict[str, Any]]:
    realm_id = _named_input_value(question, "realm_id")
    entity_id = _named_input_value(question, "entity_id") or _named_input_value(question, "object_id")
    template_id = _bug_target_template_id(question)
    calls: list[dict[str, Any]] = []
    if not realm_id:
        calls.append(_next_call(1, "list_available_realms", "Discover the realm_id for bug lifecycle work."))
    if entity_id:
        calls.append(
            _next_call(
                len(calls) + 1,
                "get_entity",
                "Read the exact bug object before any lifecycle/state reclassification.",
                params={"realm_id": realm_id, "entity_id": entity_id} if realm_id else {"entity_id": entity_id},
                missing_args=[] if realm_id else [_missing_arg("realm_id", "list_available_realms")],
            )
        )
    elif template_id:
        calls.append(
            _next_call(
                len(calls) + 1,
                "get_template",
                "Read the existing bug/defect template before any owner-approved defect creation.",
                params={"realm_id": realm_id, "template_id": template_id} if realm_id else {"template_id": template_id},
                missing_args=[] if realm_id else [_missing_arg("realm_id", "list_available_realms")],
            )
        )
    else:
        calls.append(
            _next_call(
                len(calls) + 1,
                "search_templates",
                "Find the existing bug/defect template and exact template_id before any write.",
                params={"name_part": _known_name_param(question, "template")},
                missing_args=[] if realm_id else [_missing_arg("realm_id", "list_available_realms")],
            )
        )
        calls.append(
            _next_call(
                len(calls) + 1,
                "search_entities",
                "Find the exact bug object/entity_id if the task is reclassification rather than creation.",
                params={"first": 0, "offset": 100},
                missing_args=[] if realm_id else [_missing_arg("realm_id", "list_available_realms")],
            )
        )
    return calls


def _bug_reclassification_write_next_calls(question: str) -> list[dict[str, Any]]:
    realm_id = _named_input_value(question, "realm_id")
    entity_id = _named_input_value(question, "entity_id") or _named_input_value(question, "object_id")
    meta_entity_id = _bug_target_template_id(question)
    name = _bug_entity_name(question)
    comment = _bug_comment(question)
    save_params = {
        "realm_id": realm_id,
        "entity_id": entity_id,
        "meta_entity_id": meta_entity_id,
    }
    if name:
        save_params["name"] = name
    if comment:
        save_params["comment"] = comment
    return [
        _next_call(
            1,
            "get_entity",
            "Read back the exact bug object before reclassification; reuse its current name/comment if not provided explicitly.",
            params={"realm_id": realm_id, "entity_id": entity_id},
        ),
        _next_call(
            2,
            "save_entity",
            "Reclassify the same single bug object by saving it with the existing entity_id and target meta_entity_id/template_id. This uses existing saveEntity upsert semantics.",
            params=save_params,
            missing_args=[] if name else [_missing_arg("name", "get_entity")],
        ),
        _next_call(
            3,
            "get_entity",
            "Read back the same object after save_entity to verify the lifecycle/state classification.",
            params={"realm_id": realm_id, "entity_id": entity_id},
        ),
    ]


def _bug_defect_create_next_calls(question: str) -> list[dict[str, Any]]:
    realm_id = _named_input_value(question, "realm_id")
    meta_entity_id = _bug_target_template_id(question)
    return [
        _next_call(
            1,
            "get_template",
            "Read the existing bug/defect template before creation; do not create a new template.",
            params={"realm_id": realm_id, "template_id": meta_entity_id},
        ),
        _next_call(
            2,
            "save_entity",
            "Create the owner-approved defect under the existing bug template with saveEntity semantics.",
            params={
                "realm_id": realm_id,
                "name": _bug_entity_name(question),
                "comment": _bug_comment(question),
                "meta_entity_id": meta_entity_id,
            },
        ),
        _next_call(
            3,
            "get_entity",
            "Read back the created defect using the entity_id returned by save_entity.",
            params={"realm_id": realm_id},
            missing_args=[_missing_arg("entity_id", "save_entity")],
        ),
    ]


def _bug_lifecycle_clarifying_question(question: str, effective_safety_mode: str) -> str | None:
    if effective_safety_mode == "read_only":
        return None
    if _bug_reclassification_requested(question):
        missing = _missing_bug_reclassification_inputs(question)
        if missing:
            return "Provide these bug reclassification inputs before routing save_entity: " + ", ".join(missing) + "."
        if not _has_confirmation(question):
            return "Does the owner explicitly approve this single-object bug lifecycle/state reclassification?"
        return None
    if _bug_defect_create_requested(question):
        missing = _missing_bug_defect_create_inputs(question)
        if missing:
            return "Provide these defect creation inputs before routing save_entity: " + ", ".join(missing) + "."
        if not _has_confirmation(question):
            return "Does the owner explicitly approve creating this defect under the existing bug template?"
        return None
    return "Is this a bug lifecycle/state reclassification of an existing object or safe defect creation under an existing bug template?"


def _bug_lifecycle_or_defect_requested(question_lower: str) -> bool:
    has_bug_or_defect = any(token in question_lower for token in ("bug", "defect", "\u0431\u0430\u0433"))
    has_lifecycle = any(
        token in question_lower
        for token in ("lifecycle", "state", "status", "classification", "reclass", "\u043f\u0435\u0440\u0435\u043a\u043b\u0430\u0441\u0441")
    )
    has_create = bool(_WRITE_RE.search(question_lower)) and any(token in question_lower for token in ("template", "meta_entity_id", "template_id"))
    return has_bug_or_defect and (has_lifecycle or has_create)


def _bug_reclassification_requested(question: str) -> bool:
    question_lower = question.lower()
    return any(token in question_lower for token in ("reclass", "classification", "lifecycle", "state", "status", "\u043f\u0435\u0440\u0435\u043a\u043b\u0430\u0441\u0441"))


def _bug_defect_create_requested(question: str) -> bool:
    question_lower = question.lower()
    return bool(_WRITE_RE.search(question)) and any(token in question_lower for token in ("defect", "bug", "\u0431\u0430\u0433"))


def _bug_lifecycle_allowed(contract: dict[str, Any], effective_safety_mode: str, question: str) -> bool:
    return "lifecycle" in contract["safety_modes"][effective_safety_mode]["allows"] and _has_confirmation(question)


def _bug_write_allowed(contract: dict[str, Any], effective_safety_mode: str, question: str) -> bool:
    return "write" in contract["safety_modes"][effective_safety_mode]["allows"] and _has_confirmation(question)


def _bug_reclassification_inputs_ready(question: str) -> bool:
    return not _missing_bug_reclassification_inputs(question)


def _bug_defect_create_inputs_ready(question: str) -> bool:
    return not _missing_bug_defect_create_inputs(question)


def _missing_bug_reclassification_inputs(question: str) -> list[str]:
    missing = [
        input_name
        for input_name in ["realm_id", "entity_id"]
        if not _has_named_input(question, input_name)
    ]
    if not _bug_target_template_id(question):
        missing.append("template_id or meta_entity_id")
    return missing


def _missing_bug_defect_create_inputs(question: str) -> list[str]:
    missing = [input_name for input_name in ["realm_id"] if not _has_named_input(question, input_name)]
    if not _bug_target_template_id(question):
        missing.append("template_id or meta_entity_id")
    if not _bug_entity_name(question):
        missing.append("name")
    if not _bug_comment(question):
        missing.append("comment")
    return missing


def _bug_target_template_id(question: str) -> str:
    return _named_input_value(question, "meta_entity_id") or _named_input_value(question, "template_id")


def _bug_entity_name(question: str) -> str:
    return _named_input_value(question, "name") or _named_input_value(question, "entity_name") or _named_input_value(question, "object_name")


def _bug_comment(question: str) -> str:
    return _named_input_value(question, "comment") or _named_input_value(question, "description")


_CHAT_SURFACE = re.compile(r"чат[а-я]* объекта|object chat", re.IGNORECASE)
_JOURNAL_SURFACE = re.compile(r"журнал[а-я]* объекта|object journal|\bappend_object_agent_memory\b", re.IGNORECASE)
_DOCUMENT_SURFACE = re.compile(r"правила.*спецификаци|документ[а-я]* пространства|versioned (?:realm )?document", re.IGNORECASE)
_DOCUMENT_WRITE = re.compile(r"\s*(?:оформи|напиши|создай|(?:please )?(?:draft|create|write))\b", re.I)
_IMPORT_ROWS = re.compile(r"пропущенн[а-я]* строк[а-я]* импорт|skipped import rows", re.IGNORECASE)
_OMITTED = object()
_DRAFT_FIELDS = {
    "artifact_kind": "поддерживаемый вид документа, совместимый с write_mode",
    "write_mode": "режим append или replace, совместимый с artifact_kind",
    "summary": "краткое текстовое описание документа",
    "source_ref": "текстовая ссылка на источник документа",
    "artifact_path": "точный путь документа",
    "body": "текст документа",
    "realm_id": "UUID пространства",
    "targets": "непустой JSON-массив целей документа",
}
_JOURNAL_FIELDS = {
    "realm_id": "UUID пространства",
    "entity_id": "UUID объекта",
    "memory_kind": "поддерживаемый Core вид записи (строка)",
    "title": "текстовый заголовок",
    "summary": "краткое текстовое резюме",
    "body": "текст записи",
    "reality": "поддерживаемая Core категория фактичности (строка)",
    "status": "разрешённый Core начальный статус (строка)",
    "author_kind": "поддерживаемый Core вид автора (строка)",
    "source_kind": "поддерживаемый Core вид источника (строка)",
    "source_ref": "текстовая ссылка на источник",
    "source_context": "JSON-объект с контекстом источника, допустим {}",
}


def _object_memory_guidance(
    contract: dict[str, Any], question: str, mode: str
) -> dict[str, Any] | None:
    chat = bool(_CHAT_SURFACE.search(question))
    journal = bool(_JOURNAL_SURFACE.search(question))
    document = bool(_DOCUMENT_SURFACE.search(question))
    if chat and journal and document and _IMPORT_ROWS.search(question):
        return {
            "answer": (
                "На примере пропущенных строк импорта:\n"
                "- В чате объекта спросите команду, какие строки импорта пропущены.\n"
                "- В общем журнале объекта оставьте результат проверки этих строк для следующей смены.\n"
                "- В версионируемом документе пространства храните правила обработки этих строк."
            ),
            "next_calls": [],
            "avoid_tools": _all_mutating_tool_names(contract),
            "safety_notes": [],
        }

    # Leave general memory reads and the established lifecycle routes to their own handlers.
    if sum((chat, journal, document)) != 1:
        return None
    if not re.match(
        r"\s*(?:спроси|оставь|запиши|оформи|напиши|создай|(?:please )?(?:ask|leave|post|record|append|write|draft|create))\b",
        question,
        re.IGNORECASE,
    ):
        return None

    realm_id = _named_input_value(question, "realm_id")
    object_ids = set()
    for name in ("entity_id", "node_id", "object_id"):
        present, value = _named_scalar_assignment(question, name)
        if present:
            object_ids.add(value.lower())
    entity_id = next(iter(object_ids)) if len(object_ids) == 1 else ""
    if not _REALM_UUID_RE.fullmatch(entity_id):
        entity_id = ""
    params: dict[str, Any] = {"realm_id": realm_id}
    calls: list[dict[str, Any]] = []
    if chat:
        tool = "create_node_chat_message"
        params.update(node_id=entity_id, text=_named_input_value(question, "text") or
                      _guidance_match(question, r"(?:чат[а-я]* объекта|object chat)[^:\n]*:\s*([^\n?]+\?)"))
        fields = {"realm_id": "UUID пространства", "node_id": "UUID объекта", "text": "текст сообщения"}
        permission = "отправьте сообщение, только если у вас есть право записи в чат объекта"
        readback = "Результат — сообщение в чате объекта. Читайте переписку через get_node_chat_messages."
    elif journal:
        tool = "append_object_agent_memory"
        params.update({key: _named_input_value(question, key) for key in _JOURNAL_FIELDS
                       if key not in {"realm_id", "entity_id", "source_context"}})
        session = _guidance_match(question, r"(?:сессия|session)\s+([\w-]+)")
        params.update(
            entity_id=entity_id,
            body=params["body"] or _guidance_match(question, r"(?:журнал[а-я]* объекта|object journal)[^:\n]*:\s*([^.;\n]+)"),
            source_ref=params["source_ref"] or session,
            source_kind=params["source_kind"] or ("session" if session else ""),
        )
        context = _guidance_json_value(question, "source_context")
        if isinstance(context, dict):
            params["source_context"] = context
        fields = _JOURNAL_FIELDS
        permission = "добавьте запись, только если у вас есть право записи в общий журнал объекта"
        readback = (
            "Результат — общая запись журнала объекта. Читайте её через read_object_agent_memory или в Thinking. "
            "Для смены статуса используйте change_agent_memory_record_status с record_id. "
            "Для замещения используйте supersede_agent_memory_record с record_id и явными целями преемника."
        )
    else:
        tool = "create_memory_artifact_draft"
        params.update({key: _named_input_value(question, key) for key in _DRAFT_FIELDS
                       if key not in {"realm_id", "targets"}})
        params["artifact_path"] = params["artifact_path"] or _guidance_match(
            question, r"(?:по пути|at path)\s+([^\s.;]+)"
        )
        params["body"] = params["body"] or _guidance_match(question, r"(?:текст|text)\s*:\s*([^\n]+?)"
            r"(?=\.\s*(?:Опиши|Describe)\b|[;\n]|$)")
        metadata_needed = _draft_metadata_needed(params["artifact_kind"], params["write_mode"])
        for key in metadata_needed:
            params.pop(key)
        targets = _guidance_document_targets(question, entity_id)
        if targets is not None:
            params["targets"] = targets
        fields = _DRAFT_FIELDS
        permission = "создайте черновик, только если у вас есть право записи документа"
        readback = (
            "Результат — черновик документа. Читайте рабочий черновик через get_memory_artifact по точному artifact_id. "
            "get_memory_artifact_by_path по artifact_path возвращает текущую принятую редакцию. "
            "Принимайте эту редакцию, только если задача требует приёмки и у вас есть полномочие её принять."
        )
        # Use the established draft and lifecycle gates for explicitly supplied complete requests.
        if (all(params.get(key) for key in fields)
                and (_DOCUMENT_WRITE.match(question) or _memory_create_requested(question))
                and _memory_high_risk_allowed(contract, mode, question)):
            draft_params = dict(params)
            predecessor = _named_input_value(question, "supersedes_artifact_id")
            if predecessor:
                draft_params["supersedes_artifact_id"] = predecessor
            calls = _memory_create_plan(question, mode, contract, draft_params)
            calls[0]["purpose"] = permission

    supplied = {key: value for key, value in params.items() if value or key == "source_context"}
    missing = {key: description for key, description in fields.items() if key not in supplied}
    if document:
        missing.update(metadata_needed)
    if (chat or journal) and not missing and "write" in contract["safety_modes"][mode]["allows"]:
        calls = [_next_call(1, tool, permission, params=supplied)]

    answer = (
        f"{tool}: {permission}. {readback}\n"
        f"Предлагаемые аргументы {tool}:\n"
        + json.dumps(supplied, ensure_ascii=False, indent=2)
    )
    if document:
        answer += (
            "\nДля самостоятельного документа передайте одну цель realm с UUID пространства. "
            "Для связи с объектами передайте по цели entity с UUID каждого объекта в одном массиве targets. "
            "Если role опущена, используется primary."
        )
    response = {
        "answer": answer,
        "next_calls": calls,
        "avoid_tools": [name for name in _all_mutating_tool_names(contract)
                        if name not in {call["tool"] for call in calls}],
        "safety_notes": [f"Effective safety mode is {mode}."],
    }
    if missing:
        response["clarifying_question"] = f"Укажите для {tool}: " + "; ".join(
            f"{key} — {description}" for key, description in missing.items()
        ) + "."
    return response


def _draft_metadata_needed(artifact_kind: str, write_mode: str) -> dict[str, str]:
    expected_mode = WRITE_MODE_BY_KIND.get(artifact_kind.strip().lower())
    normalized_mode = write_mode.strip().lower()
    missing = {}
    if expected_mode is None:
        missing["artifact_kind"] = (
            f"поддерживаемый вид документа для режима {normalized_mode}"
            if normalized_mode in WRITE_MODE_BY_KIND.values() else _DRAFT_FIELDS["artifact_kind"]
        )
    if expected_mode is not None and normalized_mode != expected_mode:
        missing["write_mode"] = f"режим {expected_mode}, совместимый с artifact_kind"
    elif normalized_mode not in WRITE_MODE_BY_KIND.values():
        missing["write_mode"] = _DRAFT_FIELDS["write_mode"]
    return missing


def _guidance_document_targets(question: str, entity_id: str) -> list[dict[str, Any]] | None:
    targets = _guidance_json_value(question, "targets", default=_OMITTED)
    if targets is _OMITTED:
        has_id, target_id = _named_scalar_assignment(question, "target_id")
        has_kind, target_kind = _named_scalar_assignment(question, "target_kind")
        if has_id or has_kind:
            if not has_id and target_kind == "entity":
                target_id = entity_id
            targets = [{
                "target_kind": target_kind.lower() if has_kind else "entity",
                "target_id": target_id,
                "role": _named_input_value(question, "role") or "primary",
            }]
        elif entity_id:
            targets = [{"target_kind": "entity", "target_id": entity_id}]
    if isinstance(targets, list) and targets and all(
        isinstance(target, dict)
        and target.get("target_kind") in ("realm", "template", "entity", "diagram")
        and isinstance(target.get("target_id"), str)
        and _REALM_UUID_RE.fullmatch(target["target_id"])
        and isinstance(target.get("role", "primary"), str)
        for target in targets
    ):
        return targets
    return None


def _guidance_json_value(question: str, name: str, *, default: Any = None) -> Any:
    label = re.escape(name)
    assignment = re.search(rf'(?:"{label}"|\b{label}\b)\s*(?:[:=]|\bis\b)\s*', question, re.IGNORECASE)
    if assignment is not None:
        try:
            return json.JSONDecoder().raw_decode(question[assignment.end():])[0]
        except ValueError:
            return None
    return default


def _guidance_match(question: str, pattern: str) -> str:
    match = re.search(pattern, question, re.IGNORECASE)
    return match.group(1).strip() if match else ""


def _memory_route() -> dict[str, Any]:
    return {
        "name": "memory",
        "next_calls": _memory_next_calls,
        "answer": lambda mode: (
            "Route MemoryArtifact work through dedicated MemoryArtifact tools. In read_only mode this only searches or reads MemoryArtifacts; owner-approved "
            "write/lifecycle intent can route draft, read-back, submit, and accept calls."
        ),
        "clarifying_question": _memory_clarifying_question,
    }


def _memory_next_calls(
    question: str,
    effective_safety_mode: str,
    contract: dict[str, Any],
) -> list[dict[str, Any]]:
    if (
        effective_safety_mode == "read_only"
        and (_memory_create_requested(question) or _memory_lifecycle_requested(question))
    ):
        return []

    if _memory_create_inputs_ready(question) and _memory_high_risk_allowed(contract, effective_safety_mode, question):
        return _memory_create_plan(question, effective_safety_mode, contract, _memory_create_params(question))

    if (
        _memory_lifecycle_requested(question)
        and _memory_lifecycle_allowed(contract, effective_safety_mode, question)
        and _has_named_input(question, "realm_id")
        and _has_named_input(question, "artifact_id")
    ):
        return _memory_existing_artifact_lifecycle_next_calls(question)

    return _memory_read_next_calls(question)


def _memory_read_next_calls(question: str) -> list[dict[str, Any]]:
    realm_id = _named_input_value(question, "realm_id")
    target_id = _memory_target_id(question)
    artifact_path = _named_input_value(question, "artifact_path")
    artifact_id = _named_input_value(question, "artifact_id")
    calls: list[dict[str, Any]] = []

    if not realm_id:
        calls.append(_next_call(1, "list_available_realms", "Discover the realm_id for memory work."))

    search_params: dict[str, Any] = {}
    if realm_id:
        search_params["realm_id"] = realm_id
    if artifact_path:
        search_params["artifact_path"] = artifact_path
    if target_id:
        search_params["target_kind"] = _memory_target_kind(question)
        search_params["target_id"] = target_id
    search_params.setdefault("first", 0)
    search_params.setdefault("offset", 100)

    calls.append(
        _next_call(
            len(calls) + 1,
            "search_memory_artifacts",
            "Search accepted MemoryArtifacts compactly through the dedicated artifact API.",
            params=search_params,
            missing_args=[] if realm_id else [_missing_arg("realm_id", "list_available_realms")],
        )
    )

    if artifact_path:
        calls.append(
            _next_call(
                len(calls) + 1,
                "get_memory_artifact_by_path",
                "Read the current accepted MemoryArtifact by path. Path lookup resolves the current accepted artifact; "
                "it is not an AgentMemory record lookup.",
                params={"realm_id": realm_id, "artifact_path": artifact_path} if realm_id else {"artifact_path": artifact_path},
                missing_args=[] if realm_id else [_missing_arg("realm_id", "list_available_realms")],
            )
        )
    if artifact_id:
        calls.append(
            _next_call(
                len(calls) + 1,
                "get_memory_artifact",
                "Read the MemoryArtifact by exact artifact_id through the dedicated artifact API.",
                params={"realm_id": realm_id, "artifact_id": artifact_id} if realm_id else {"artifact_id": artifact_id},
                missing_args=[] if realm_id else [_missing_arg("realm_id", "list_available_realms")],
            )
        )
    return calls


def _memory_create_plan(
    question: str, mode: str, contract: dict[str, Any], params: dict[str, Any],
) -> list[dict[str, Any]]:
    realm_id = params["realm_id"]
    calls = [
        _next_call(
            1,
            "create_memory_artifact_draft",
            "Create the owner-approved MemoryArtifact draft using the exact realm, artifact path, body, summary, source, and target.",
            params=params,
        ),
        _next_call(
            2,
            "get_memory_artifact",
            "Read back the created draft using the artifact_id returned by create_memory_artifact_draft.",
            params={"realm_id": realm_id},
            missing_args=[_missing_arg("artifact_id", "create_memory_artifact_draft")],
        ),
    ]
    if _memory_lifecycle_requested(question) and _memory_lifecycle_allowed(contract, mode, question):
        calls.extend(_memory_submit_accept_next_calls(realm_id, params["artifact_path"], start_step=len(calls) + 1))
    return calls


def _memory_submit_accept_next_calls(realm_id: str, artifact_path: str, *, start_step: int) -> list[dict[str, Any]]:
    calls = [
        _next_call(
            start_step,
            "submit_memory_artifact",
            "Submit the reviewed draft for MemoryArtifact lifecycle review.",
            params={"realm_id": realm_id},
            missing_args=[_missing_arg("artifact_id", "create_memory_artifact_draft")],
        ),
        _next_call(
            start_step + 1,
            "accept_memory_artifact",
            "Accept the submitted MemoryArtifact only when the task requires acceptance and you are authorized to accept it.",
            params={"realm_id": realm_id},
            missing_args=[_missing_arg("artifact_id", "create_memory_artifact_draft")],
        ),
    ]
    if artifact_path:
        calls.append(
            _next_call(
                start_step + 2,
                "get_memory_artifact_by_path",
                "Verify the accepted MemoryArtifact is visible by path after accept.",
                params={"realm_id": realm_id, "artifact_path": artifact_path},
            )
        )
    else:
        calls.append(
            _next_call(
                start_step + 2,
                "search_memory_artifacts",
                "Verify the accepted MemoryArtifact is visible in accepted search after accept.",
                params={"realm_id": realm_id},
            )
        )
    return calls


def _memory_existing_artifact_lifecycle_next_calls(question: str) -> list[dict[str, Any]]:
    realm_id = _named_input_value(question, "realm_id")
    artifact_id = _named_input_value(question, "artifact_id")
    params = {"realm_id": realm_id, "artifact_id": artifact_id}
    calls = [
        _next_call(1, "get_memory_artifact", "Read the exact MemoryArtifact before lifecycle transition.", params=params)
    ]
    if re.search(r"\bsubmit\b", question, re.IGNORECASE):
        calls.append(_next_call(len(calls) + 1, "submit_memory_artifact", "Submit the exact MemoryArtifact.", params=params))
    if re.search(r"\baccept|approve\b", question, re.IGNORECASE):
        calls.append(_next_call(len(calls) + 1, "accept_memory_artifact", "Accept the exact MemoryArtifact.", params=params))
    if re.search(r"\brevoke\b", question, re.IGNORECASE):
        calls.append(_next_call(len(calls) + 1, "revoke_memory_artifact", "Revoke the exact MemoryArtifact.", params=params))
    calls.append(
        _next_call(
            len(calls) + 1,
            "get_memory_artifact",
            "Read back the MemoryArtifact after the lifecycle transition.",
            params=params,
        )
    )
    return calls


def _memory_create_params(question: str) -> dict[str, Any]:
    target_id = _memory_target_id(question)
    target_kind = _named_input_value(question, "target_kind") or "entity"
    target_role = _named_input_value(question, "role") or "primary"
    params = {
        "realm_id": _named_input_value(question, "realm_id"),
        "artifact_path": _named_input_value(question, "artifact_path"),
        "artifact_kind": _named_input_value(question, "artifact_kind"),
        "write_mode": _named_input_value(question, "write_mode"),
        "body": _named_input_value(question, "body") or "<body provided by operator>",
        "summary": _named_input_value(question, "summary") or "<summary provided by operator>",
        "source_ref": _named_input_value(question, "source_ref"),
        "targets": [{"target_kind": target_kind, "target_id": target_id, "role": target_role}],
    }
    supersedes_artifact_id = _named_input_value(question, "supersedes_artifact_id")
    if supersedes_artifact_id:
        params["supersedes_artifact_id"] = supersedes_artifact_id
    return params


def _memory_clarifying_question(question: str, effective_safety_mode: str) -> str | None:
    intent = _detect_intent(question)
    if intent not in {"write", "lifecycle"}:
        return None
    if effective_safety_mode == "read_only":
        return "Should this MemoryArtifact write/lifecycle flow run with owner-approved write_intent or lifecycle_intent?"
    if _memory_create_requested(question):
        artifact_kind = _named_input_value(question, "artifact_kind")
        write_mode = _named_input_value(question, "write_mode")
        if artifact_kind and write_mode and _draft_metadata_needed(artifact_kind, write_mode):
            return (
                "Provide a compatible artifact_kind and write_mode. "
                "The worklog, handoff and review_log kinds use append. Other supported kinds use replace."
            )
    missing_inputs = _missing_memory_create_inputs(question)
    if _memory_create_requested(question) and missing_inputs:
        return "Provide these MemoryArtifact create inputs before routing create_memory_artifact_draft: " + ", ".join(missing_inputs) + "."
    if not _has_confirmation(question):
        return "Does the owner explicitly approve this MemoryArtifact write or lifecycle transition?"
    return None


def _memory_create_requested(question: str) -> bool:
    question_lower = question.lower()
    return bool(_WRITE_RE.search(question) and ("memory" in question_lower or "artifact" in question_lower))


def _memory_lifecycle_requested(question: str) -> bool:
    return bool(_LIFECYCLE_RE.search(question))


def _memory_high_risk_allowed(contract: dict[str, Any], effective_safety_mode: str, question: str) -> bool:
    return "high_risk" in contract["safety_modes"][effective_safety_mode]["allows"] and _has_confirmation(question)


def _memory_lifecycle_allowed(contract: dict[str, Any], effective_safety_mode: str, question: str) -> bool:
    return "lifecycle" in contract["safety_modes"][effective_safety_mode]["allows"] and _has_confirmation(question)


def _memory_create_inputs_ready(question: str) -> bool:
    return not _missing_memory_create_inputs(question) and not _draft_metadata_needed(
        _named_input_value(question, "artifact_kind"), _named_input_value(question, "write_mode"),
    )


def _missing_memory_create_inputs(question: str) -> list[str]:
    missing = [
        input_name
        for input_name in ["realm_id", "artifact_path", "artifact_kind", "write_mode", "body", "summary", "source_ref"]
        if not _has_named_input(question, input_name)
    ]
    if not _memory_target_id(question):
        missing.append("target_id or entity_id")
    return missing


def _memory_target_id(question: str) -> str:
    return (
        _named_input_value(question, "target_id")
        or _named_input_value(question, "entity_id")
        or _named_input_value(question, "node_id")
        or _json_string_value(question, "target_id")
    )


def _memory_target_kind(question: str) -> str:
    target_kind = (_named_input_value(question, "target_kind") or "").lower()
    if target_kind in {"realm", "template", "entity", "diagram"}:
        return target_kind
    return "entity"


def _has_named_input(question: str, input_name: str) -> bool:
    if _named_input_value(question, input_name):
        return True
    pattern = r"(?<![a-z0-9_])" + re.escape(input_name) + r"(?![a-z0-9_])\s+(?:provided|ready|known|available)"
    return bool(re.search(pattern, question, re.IGNORECASE))


def _named_input_value(question: str, input_name: str) -> str:
    if input_name in _SCALAR_LABELS:
        present, raw = _named_scalar_assignment(question, input_name)
        if not present:
            return ""
        if input_name == "realm_id":
            return raw.lower() if _REALM_UUID_RE.fullmatch(raw) else ""
        if input_name in {"my_slug", "slug"}:
            return raw if len(raw) <= 64 and _REALM_AGENT_SLUG_RE.fullmatch(raw) else ""
        return raw
    return _extract_named_text(question, input_name).strip().strip("\"'")


def _has_named_assignment(question: str, input_name: str) -> bool:
    return _named_scalar_assignment(question, input_name)[0]


def _named_scalar_assignment(question: str, label: str) -> tuple[bool, str]:
    assignment = re.compile(
        rf"(?<![A-Za-z0-9_]){re.escape(label)}(?![A-Za-z0-9_])\s*(?:=|:|\bis\b)\s*",
        re.IGNORECASE,
    ).search(question)
    if not assignment:
        return False, ""
    remainder = question[assignment.end() :]
    if not remainder or remainder[0] in ";,.:!?\n":
        return True, ""
    if label in {"my_slug", "slug"} and re.match(
        r"(?:can\b|may\b|boot\b|read\b|then\b|and\b|может\b|загруз|запустить\b|проч|действуй\b|найди\b|и\b)",
        remainder,
        re.IGNORECASE,
    ):
        return True, ""
    if remainder[0] in "\"'":
        quote = remainder[0]
        end = remainder.find(quote, 1)
        return True, remainder[1:end] if end >= 0 else remainder[1:].strip()

    boundaries = [len(remainder)]
    punctuation = re.search(r"[;,.:!?\n]", remainder)
    if punctuation:
        boundaries.append(punctuation.start())
    labels = "|".join(re.escape(item) for item in _NAMED_ASSIGNMENT_LABELS)
    next_assignment = re.search(
        rf"\s+(?:(?:in|and|with|в|и)\s+)?(?=(?:{labels})(?![A-Za-z0-9_])\s*(?:=|:|\bis\b))",
        remainder,
        re.IGNORECASE,
    )
    if next_assignment:
        boundaries.append(next_assignment.start())
    if label == "realm_id":
        canonical_continuation = re.match(
            rf"(?P<uuid>{_REALM_UUID_RE.pattern})\s+(?:and|и)\s+(?=\S)",
            remainder,
            re.IGNORECASE,
        )
        if canonical_continuation:
            boundaries.append(canonical_continuation.end("uuid"))
    if label in {"my_slug", "slug"}:
        prose = re.search(
            r"\s+(?=(?:can\b|may\b|boot\b|read\b|then\b|and\b|"
            r"может\b|загруз(?:ить|иться)\b|запустить\b|проч(?:ти|итать|итай)\b|"
            r"действуй\b|найди\b|и\b))",
            remainder,
            re.IGNORECASE,
        )
        if prose:
            boundaries.append(prose.start())
    raw = remainder[: min(boundaries)].strip()
    return True, raw.strip("\"'")


def _json_string_value(question: str, input_name: str) -> str:
    pattern = re.compile(rf'"{re.escape(input_name)}"\s*:\s*"(?P<value>[^"]+)"', re.IGNORECASE)
    match = pattern.search(question)
    return match.group("value").strip() if match else ""


def _route_safety_notes(
    *,
    contract: dict[str, Any],
    route_name: str,
    family_names: list[str],
    question: str,
    effective_safety_mode: str,
    intent: str,
    avoid_tools: list[str],
) -> list[str]:
    notes = [f"Effective safety mode is {effective_safety_mode}."]
    if route_name.startswith("realm_agents_"):
        state = _realm_agent_input_state(question)
        input_error = state["realm_error"] or state["slug_error"]
        if input_error:
            notes.append(f"Input error: {input_error}.")
    if route_name.startswith("realm_declaration"):
        _realm_id, invalid = _realm_declaration_input(question)
        if invalid:
            notes.append("Input error: realm_id_invalid_uuid.")
        notes.append("Local agent and file configuration does not change about_realm capabilities.")
        if route_name == "realm_declaration_not_found":
            notes.append("declaration_not_found is terminal: report it and stop with zero fallback or mutation calls.")
        if route_name == "realm_declaration_publication":
            notes.append(
                "Publication guidance is eligible only with explicit publication intent, lifecycle_intent, exactly "
                "one canonical lowercase realm_id, and observed about_realm -> declaration_not_found evidence."
            )
            notes.append(
                "How-to does not parse, carry, reconstruct, hash, or validate declaration package values from the "
                "question. The authorized executor must independently possess the exact approved Constitutional "
                "Steward package and authority before step 1."
            )
            notes.append(
                "approved_constitutional_steward_package is a stable non-callable dependency-source label, not a "
                "tool. Initial publication omits supersedes_artifact_id. Never use update_realm, direct supersede, "
                "revoke, or an arbitrary/probe artifact."
            )
            notes.append("A failed or ambiguous read-back stops without replay, fallback, or a second candidate.")
    if effective_safety_mode == "read_only":
        notes.append("read_only mode must keep write, destructive, lifecycle, admin-like, and high-risk tools out of next_calls.")
    if avoid_tools:
        notes.append("Avoided tools are not immediate next calls for the current inputs and safety mode.")
    if route_name == "diagram_update" and "update_diagram" in avoid_tools:
        notes.append("update_diagram requires exact realm_id and diagram_id plus write_intent before it can be routed as a mutation.")
    if route_name == "existing_link_representation":
        notes.append(
            "create_existing_link_representation makes exactly one POST; the backend may create the subject relation "
            "when it is absent. At most one link total may exist between the same unordered pair of represented "
            "objects: an existing A-to-B link forbids another A-to-B link and also a B-to-A link, regardless of "
            "relation type."
        )
    if route_name == "template_delete" and "delete_template" in avoid_tools:
        notes.append("delete_template requires exact realm_id and template_id plus explicit operator confirmation.")
    if route_name == "memory":
        notes.append("MemoryArtifact reads must use search_memory_artifacts, get_memory_artifact_by_path, or get_memory_artifact.")
        notes.append("Use read_object_agent_memory for the object journal.")
        notes.append("Accepted artifacts are visible through search_memory_artifacts or get_memory_artifact_by_path; drafts are read by artifact_id.")
        notes.append("For object/node-scoped MemoryArtifact searches, use target_kind=entity with the object id as target_id.")
        notes.append(
            "MemoryArtifact targets must be a non-empty array of objects with target_kind, target_id, and optional role; "
            "role defaults to primary. Do not pass targets as a JSON string."
        )
        if _named_input_value(question, "supersedes_artifact_id"):
            notes.append(
                "A reviewable replace-mode successor carries supersedes_artifact_id only into "
                "create_memory_artifact_draft, then uses read, submit, accept, and accepted readback; "
                "do not substitute supersede_memory_artifact."
            )
        if effective_safety_mode == "read_only" and intent in {"write", "lifecycle"}:
            notes.append("Do not substitute read-only search for a requested MemoryArtifact write; rerun with owner-approved write_intent or lifecycle_intent.")
    if _tools_for_safety(contract, family_names, "high_risk"):
        notes.append("High-risk tools require owner-approved intent before use.")
    if route_name == "memory" and intent == "lifecycle" and _memory_create_inputs_ready(question):
        notes.append("Lifecycle calls use the artifact_id returned by create_memory_artifact_draft in this planned sequence.")
    elif intent in {"destructive", "lifecycle"}:
        notes.append(f"{intent} intent requires exact named IDs and explicit operator confirmation; a bare UUID is not enough.")
    elif _tools_for_safety(contract, family_names, "destructive"):
        notes.append("Destructive tools require exact named IDs and explicit operator confirmation before use.")
    return _dedupe_strings(notes)


def _known_name_param(question: str, kind: str) -> str:
    value = _extract_named_text(question, f"{kind} name")
    if value:
        return value
    if f"{kind} name" in question.lower():
        return f"<{kind} name>"
    return ""


def _has_known_template_name(question: str) -> bool:
    question_lower = question.lower()
    return "template name" in question_lower or bool(_extract_named_text(question, "template name"))


def _extract_named_text(question: str, label: str) -> str:
    pattern = re.compile(rf"\b{re.escape(label)}\b\s*(?:=|:|is)\s*(?P<value>[^.;\n]+)", re.IGNORECASE)
    match = pattern.search(question)
    if not match:
        return ""
    value = match.group("value").strip()
    if value.lower() in {"only", "none", "unknown"}:
        return ""
    if value.lower().endswith(" only"):
        value = value[:-5].strip()
    return value


def _next_call(
    step: int,
    tool: str,
    purpose: str,
    *,
    params: dict[str, Any] | None = None,
    missing_args: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    return {
        "step": step,
        "tool": tool,
        "purpose": purpose,
        "params": params or {},
        "missing_args": missing_args or [],
    }


def _missing_arg(arg: str, get_with_tool: str) -> dict[str, str]:
    return {"arg": arg, "get_with_tool": get_with_tool}


def _families_for_task_classes(contract: dict[str, Any], task_class_names: list[str]) -> list[str]:
    families: list[str] = []
    for task_class_name in task_class_names:
        for family_name in contract["task_classes"][task_class_name]["families"]:
            if family_name not in families:
                families.append(family_name)
    return families


def _blocked_tool_names(
    contract: dict[str, Any],
    family_names: list[str],
    effective_safety_mode: str,
    question: str,
    *,
    require_ids: bool,
) -> list[str]:
    allowed_safety = set(contract["safety_modes"][effective_safety_mode]["allows"])
    blocked: list[str] = []
    for family_name in family_names:
        for tool_name in contract["tool_families"][family_name]["tools"]:
            tool_safety = contract["tool_contract"][tool_name]["safety"]
            if tool_safety == "read_only":
                continue
            if tool_safety not in allowed_safety:
                blocked.append(tool_name)
                continue
            if tool_safety == "high_risk" and not _has_confirmation(question):
                blocked.append(tool_name)
                continue
            if require_ids and not _tool_required_ids_present(contract, tool_name, question):
                blocked.append(tool_name)
                continue
            if tool_name == "create_memory_artifact_draft" and not _memory_create_inputs_ready(question):
                blocked.append(tool_name)
                continue
            if tool_safety in {"destructive", "lifecycle"} and not _has_confirmation(question):
                blocked.append(tool_name)
    return _dedupe_strings(blocked)


def _all_mutating_tool_names(contract: dict[str, Any]) -> list[str]:
    return _dedupe_strings(
        [
            tool_name
            for tool_name, tool in contract["tool_contract"].items()
            if tool["safety"] != "read_only"
        ]
    )


def _realm_declaration_avoid_tools(contract: dict[str, Any], next_call_tools: set[str]) -> list[str]:
    """Fail closed against every tool outside the two canonical realm-description reads."""
    safe_route_tools = {"list_available_realms", "about_realm"}
    return _dedupe_strings(
        [
            tool_name
            for tool_name in contract["tool_contract"]
            if tool_name not in safe_route_tools and tool_name not in next_call_tools
        ]
    )


def _tool_required_ids_present(contract: dict[str, Any], tool_name: str, question: str) -> bool:
    known_ids = _known_id_names(contract)
    requirements = contract["tool_contract"][tool_name].get("required_inputs", [])
    id_requirements = [requirement for requirement in requirements if _requirement_tokens(requirement, known_ids)]
    return all(_requirement_present(requirement, question, known_ids) for requirement in id_requirements)


def _tools_for_safety(contract: dict[str, Any], family_names: list[str], safety: str) -> list[str]:
    tools: list[str] = []
    for family_name in family_names:
        for tool_name in contract["tool_families"][family_name]["tools"]:
            if contract["tool_contract"][tool_name]["safety"] == safety:
                tools.append(tool_name)
    return tools


def _requirement_present(required_id: str, question: str, known_ids: set[str]) -> bool:
    if not question:
        return False
    provided_names = _provided_requirement_names(question)
    alternatives = _requirement_alternatives(required_id, known_ids)
    if not alternatives:
        return False
    return any(all(_requirement_token_present(token, provided_names) for token in alternative) for alternative in alternatives)


def _provided_requirement_names(question: str) -> set[str]:
    provided: set[str] = set()
    for match in _NAMED_REQUIREMENT_VALUE_RE.finditer(question):
        name = match.group("name").lower()
        value = match.group("value").strip().strip(".,;")
        if not value or _CONFIRMATION_RE.fullmatch(value):
            continue
        provided.add(name)
    return provided


def _requirement_alternatives(required_id: str, known_ids: set[str]) -> list[list[str]]:
    requirement = required_id.lower()
    alternatives: list[list[str]] = []
    for raw_alternative in re.split(r"\s+or\s+", requirement):
        tokens = _requirement_tokens(raw_alternative, known_ids)
        if tokens:
            alternatives.append(tokens)
    return alternatives


def _requirement_tokens(requirement: str, known_ids: set[str]) -> list[str]:
    tokens = [token.lower() for token in _REQUIREMENT_TOKEN_RE.findall(requirement)]
    if tokens:
        return _dedupe_strings(tokens)
    return _dedupe_strings([known_id for known_id in known_ids if known_id in requirement])


def _requirement_token_present(token: str, provided_names: set[str]) -> bool:
    if token in provided_names:
        return True
    if token.endswith("_ids") and f"{token[:-4]}_id" in provided_names:
        return True
    if token.endswith("_id") and f"{token[:-3]}_ids" in provided_names:
        return True
    return False


def _known_id_names(contract: dict[str, Any]) -> set[str]:
    return set(contract["id_dependency_graph"]["ids"])


def _dedupe_strings(items: list[str]) -> list[str]:
    deduped: list[str] = []
    seen: set[str] = set()
    for item in items:
        if item in seen:
            continue
        seen.add(item)
        deduped.append(item)
    return deduped
