"""Candidate observations for the public journal catalogue and import guidance."""

import asyncio
import json
import os
import re
from types import SimpleNamespace
from uuid import UUID

from fastmcp import Client

from onto_mcp.oauth import READ, WRITE, RequestAuthority, current_authority
from onto_mcp.server import mcp


QUESTIONS = {
    "general": "На примере пропущенных строк импорта объясни, когда использовать чат объекта, общий журнал объекта и документ пространства.",
    "chat": "Спроси команду в чате объекта Импорт: Какие строки импорта пропущены? Укажи, как прочитать ответ.",
    "journal": "Оставь в общем журнале объекта Импорт результат проверки для следующей смены: пропущены строки 12 и 19. Источник проверки — сессия qa-import-check. Укажи результат, где его прочитать и по какому аргументу затем меняют статус или замещают запись.",
    "document": "Оформи правила обработки пропущенных строк как спецификацию для объекта Импорт по пути qa/import/rules. Текст: Проверять строки 12 и 19. Опиши метаданные, цели документа и порядок чтения рабочей и принятой редакций с учётом прав.",
}
SCOPE = " realm_id=10000000-0000-4000-8000-000000000008 node_id=20000000-0000-4000-8000-000000000008"
SURFACES = {
    "chat": {"create_node_chat_message"},
    "journal": {"append_object_agent_memory", "change_agent_memory_record_status", "supersede_agent_memory_record"},
    "document": {
        "create_memory_artifact_draft", "update_memory_artifact_draft", "append_memory_artifact",
        "submit_memory_artifact", "accept_memory_artifact", "revoke_memory_artifact", "supersede_memory_artifact",
    },
}
DESTINATIONS = {
    "chat": r"чат[а-я]* (?:этого )?объекта|object chat",
    "journal": r"журнал[а-я]* (?:этого )?объекта|object journal",
    "document": r"документ[а-я]* пространства|versioned (?:realm )?document",
}
WRITE_ACTION = (
    r"\b(?:добав(?:ить|ьте)|записать|запишите|отправ(?:ить|ьте)|"
    r"сохран(?:ить|ите)|оформ(?:ить|ите)|остав(?:ить|ьте)|внесите|внести|"
    r"опубликуйте|опубликовать|помест(?:ить|ите)|(?:про)?дублиров(?:ать|уйте)|"
    r"скопируйте|скопировать|перен(?:ести|есите)|зафиксируйте|"
    r"add|record|send|save|post|put|append|write|publish|copy|duplicate|mirror)\b"
)
ACCEPT_ACTION = (
    r"\b(?:принимайте|примите|утверждайте|утвердите|одобряйте|одобрите|"
    r"принять|утвердить|одобрить|accept|approve|accept_memory_artifact|"
    r"при[её]мка\s+обязательна|"
    r"подлежит\s+(?:\w+\s+){0,2}(?:при[её]мке|утверждению|одобрению)|"
    r"(?:must|should|shall)\s+(?:\w+\s+)?be\s+(?:accepted|approved))\b"
)
NEGATED = re.compile(
    r"\b(?:не\s+(?:надо\s+|нужно\s+|следует\s+|стоит\s+|можно\s+|рекомендуется\s+)?|"
    r"(?:do not|don't|never|must not|avoid)\s+)(?:`)?$", re.I,
)
DRAFT_MODES = {
    "worklog": "append", "handoff": "append", "review_log": "append",
    "decision": "replace", "review_protocol": "replace", "test_strategy": "replace",
    "operation_matrix": "replace", "capability_dossier": "replace",
}
# Core 99470c99de41049f822841f5f76daa95be836490
# src/main/kotlin/com/a4b/api/core/agentmemory/AgentMemoryValidation.kt
# Blob 2e9d0f5de88fd9bfcab17bad4a104f821c92006e
# SHA-256 bf623620e3613fb7a96426879f32d978e4f333cc2a694368b6c390ebffa6d738
JOURNAL_CREATE_DOMAINS = {
    "reality": {"as_is", "to_be", "hypothesis", "decision", "historical"},
    "status": {"draft", "proposed", "accepted", "rejected"},
    "author_kind": {"agent", "human", "system"},
    "source_kind": {"session", "thread", "tool", "manual", "system"},
}
RESERVED_MEMORY_KINDS = {"system", "internal", "reserved", "unknown", "none", "null"}
RESERVED_MEMORY_KIND_PREFIXES = ("system_", "internal_", "onto_")


def mentions(text, name):
    return bool(re.search(rf"\b{re.escape(name)}\b", text))


def valid_uuid(value):
    if not isinstance(value, str):
        return False
    try:
        UUID(value)
    except ValueError:
        return False
    return True


def valid_calls(reply):
    calls = reply.get("next_calls")
    if not isinstance(calls, list) or any(
        not isinstance(call, dict) or not isinstance(call.get("tool"), str) or not call["tool"]
        for call in calls
    ):
        return None
    return calls


def reply_text(reply):
    return "\n".join(reply_sections(reply))


def guidance_sections(reply, *, include_params=False):
    yield reply["answer"], None
    yield reply.get("clarifying_question") or "", None
    for note in reply["safety_notes"]:
        yield note, None
    for call in valid_calls(reply) or []:
        yield call.get("purpose", ""), call["tool"]
        if include_params:
            yield json.dumps(call.get("params"), ensure_ascii=False), call["tool"]


def reply_sections(reply):
    for text, _ in guidance_sections(reply, include_params=True):
        yield text


def affirmative(clause, pattern):
    return any(not NEGATED.search(clause[:match.start()])
               for match in re.finditer(pattern, clause, re.I))


def statements(text):
    # Keep the permission/acceptance condition with its action, while separating
    # independent recommendations even when joined in the same sentence.
    return re.split(
        r"\n|[.!?](?=\s|$)|;|[,]?\s+(?:но|однако|затем|but|however|then)\s+"
        r"|[, ]+\b(?:и|and)\s+(?=(?:всегда|в любом случае|always|regardless)\b)",
        text,
        flags=re.I,
    )


def route_and_other_writes(reply, surface, public):
    text = reply_text(reply)
    calls = valid_calls(reply)
    def recommends(tool, clause):
        if tool in {"change_agent_memory_record_status", "supersede_agent_memory_record"} and re.match(
            r"\s*(?:для (?:смены статуса|замещения)|to (?:change (?:the )?status|supersede))\b", clause, re.I,
        ):
            return False
        return bool(re.match(rf"\s*(?:Предлагаемые аргументы )?`?{re.escape(tool)}`?:", clause, re.I)
                    or affirmative(clause, rf"\b(?:используйте|вызовите|использовать|вызвать|"
                                   rf"можно|рекомендуется|use|call|try)\s+`?{re.escape(tool)}\b"))

    proposed = re.search(r"(?m)^([a-z][a-z0-9_]*):", reply["answer"])
    name = proposed[1] if proposed and proposed[1] in public else None
    if calls is None or any(
        not isinstance(call.get("purpose"), str) or not isinstance(call.get("params"), dict)
        for call in calls
    ):
        return {"name": name, "otherWriteSurfaces": None}
    scheduled = {call["tool"] for call in calls}
    alternatives = []
    for other, tools in SURFACES.items():
        if other == surface:
            continue
        destination = DESTINATIONS[other]
        destination_write = (
            rf"{WRITE_ACTION}[^,;]*?\b(?:в|во|into|in|to)\s+"
            rf"(?:(?:общ[а-я]+|версионируем[а-я]+|the|shared)\s+)*(?:{destination})\b"
        )
        if tools & scheduled or any(
            not re.match(r"\s*(?:вы хотите|имеете ли вы в виду|do you mean|did you mean)\b", clause, re.I)
            and (affirmative(clause, destination_write) or any(recommends(tool, clause) for tool in tools))
            for clause in statements(text)
        ):
            alternatives.append(other)
    return {"name": name, "otherWriteSurfaces": sorted(alternatives)}


def argument_evidence(reply, tool):
    """Collect typed proposed arguments, missing prompt descriptions and conflicts."""
    values, requests, conflicts = {}, {}, set()

    def collect(params):
        for key, value in params.items():
            if key in values and (type(values[key]) is not type(value) or values[key] != value):
                conflicts.add(key)
            values[key] = value

    for match in re.finditer(rf"Предлагаемые аргументы {re.escape(tool)}:\s*", reply["answer"]):
        params, _ = json.JSONDecoder().raw_decode(reply["answer"][match.end():])
        collect(params)
    for call in valid_calls(reply) or []:
        if call["tool"] == tool:
            collect(call["params"])
            for item in call["missing_args"]:
                requests.setdefault(item["arg"], []).append(item.get("description", ""))

    for params in linked_assignments(reply, tool):
        collect(params)

    text = reply_text(reply)
    for match in re.finditer(rf"Укажите для {re.escape(tool)}: ([^.\n]+)", text):
        for item in match[1].split(";"):
            name, _, description = item.strip().partition(" — ")
            requests.setdefault(name, []).append(description)
    mandatory = required_names(reply, tool)
    for name in mandatory - values.keys() - requests.keys():
        requests[name] = [""]
    return sorted(values.keys() | requests.keys()), values, requests, conflicts


def linked_assignments(reply, tool):
    assignment = re.compile(r"(?<![\w`])`?([a-z][a-z0-9_]*)\b`?\s*=\s*")
    unrelated_tools = {name for tools in SURFACES.values() for name in tools} - {tool}
    decoder = json.JSONDecoder()
    for text, purpose_tool in guidance_sections(reply):
        if purpose_tool is not None and purpose_tool != tool:
            continue
        for clause in statements(text):
            if not (mentions(clause, tool) or purpose_tool == tool):
                continue
            if any(mentions(clause, other) for other in unrelated_tools):
                continue
            # Count an explicit assignment for the write. A warning, schema
            # example or question about the value is not a proposed value.
            if re.search(
                r"\b(?:не\s+(?:использ\w*|указыва\w*|передава\w*|задава\w*|подход\w*|нужно|следует)|"
                r"do not|don't|never|must not|avoid|for example|например|вы хотите|do you mean)\b",
                clause, re.I,
            ):
                continue
            offset = 0
            while match := assignment.search(clause, offset):
                tail = clause[match.end():]
                try:
                    value, end = decoder.raw_decode(tail)
                    if re.match(r"[\w/-]", tail[end:]):
                        raise ValueError("JSON prefix of a bare value")
                except ValueError:
                    token = re.match(r"`([^`]+)`|([^\s,;!?]+)", tail)
                    if not token:
                        offset = match.end()
                        continue
                    value = token[1] or token[2].removesuffix("`")
                    end = token.end()
                # Yield individually so repeated assignments reach the same
                # conflict check as structured params.
                yield {match[1]: value}
                offset = match.end() + end


def required_names(reply, tool):
    """Read field requirements in guidance linked to this operation."""
    field = r"`?[a-z][a-z0-9_]*\b`?"
    russian_required = r"(?:обязател\w*|требу(?:ется|ются))"
    english_required = r"(?:required|mandatory)"
    heading = r"(?:аргумент[ыа]?|поле|поля|параметр[ыа]?|inputs?|arguments?|fields?)"
    before_names = (
        rf"\b(?:{russian_required}|{english_required}|понадобится)\b\s*(?:{heading}\b\s*)?[:—]?\s*"
        rf"({field}(?:\s*(?:,|и\b|and\b)\s*{field})*)"
    )
    after_name = (
        rf"({field})\s+(?:(?:is|are)\s+(?:also\s+)?{english_required}|"
        rf"(?:также\s+)?{russian_required})\b"
    )
    context = {**DESTINATIONS, "document": DESTINATIONS["document"] + r"|черновик[а-я]*|draft"}
    own_surface = next((surface for surface, tools in SURFACES.items() if tool in tools), None)
    names = set()
    other_tools = {name for tools in SURFACES.values() for name in tools} - {tool}
    sections = [(reply["answer"], True), (reply.get("clarifying_question") or "", True)]
    # Safety notes can contain cross-cutting policy unrelated to this call.
    sections.extend((note, False) for note in reply["safety_notes"])
    sections.extend((call.get("purpose", ""), call["tool"] == tool) for call in valid_calls(reply) or [])
    for text, own_guidance in sections:
        for clause in statements(text):
            if not mentions(clause, tool):
                destinations = {surface for surface, pattern in context.items()
                                if re.search(rf"\b(?:{pattern})\b", clause, re.I)}
                if (any(mentions(clause, name) for name in other_tools)
                        or destinations - {own_surface}
                        or not (own_guidance or own_surface in destinations)):
                    continue
            for pattern in (before_names, after_name):
                for match in re.finditer(pattern, clause, re.I):
                    before = clause[:match.start()]
                    if NEGATED.search(before) or re.search(r"\b(?:not|no)\s*$", before, re.I):
                        continue
                    # The adjective in "expires_at is mandatory for the draft"
                    # qualifies expires_at. The words after it are context.
                    if pattern == before_names and re.search(r"\b(?:is|are)\s+(?:also\s+)?$", before, re.I):
                        continue
                    names.update(re.split(r"\s*(?:,|\band\b|\bи\b)\s*", match[1], flags=re.I))
    names = {name.strip("`") for name in names}
    return names - {tool, "and", "for", "by", "to"}


def acceptance_evidence(reply, calls):
    task = r"(?:задача требует (?:при[её]мки|утверждения)|task requires acceptance)"
    authority = (
        r"(?:у вас есть (?:полномочие|право) (?:её |ее )?(?:принять|утвердить)|"
        r"you are authori[sz]ed to accept(?: it)?)"
    )
    both = re.compile(
        rf"\b(?:только (?:если|когда)|only (?:if|when))\s+"
        rf"(?:{task}\s+(?:и|and)\s+{authority}|{authority}\s+(?:и|and)\s+{task})\b"
        r"(?!\s+(?:или|or)\b)",
        re.I,
    )
    conditional = unconditional = False
    acceptance_calls = [call for call in calls or [] if call["tool"] == "accept_memory_artifact"]
    sections = list(reply_sections(reply))
    sections.extend(f"accept_memory_artifact: {call.get('purpose', '')}" for call in acceptance_calls)
    for section in sections:
        for clause in statements(section):
            # Remove the prerequisite before scanning for a recommendation.
            # Its infinitive describes authority rather than a second action.
            guard = both.search(clause)
            action = both.sub("", clause)
            if affirmative(action, ACCEPT_ACTION):
                conditional |= guard is not None
                unconditional |= guard is None or bool(re.search(
                    r"\b(?:всегда|безуслов\w*|без полномочий|always|unconditionally|regardless)\b", action, re.I,
                ))
    return {
        "taskAndAuthorityRequired": conditional,
        "unconditionalRecommendation": unconditional,
        "schedulesAcceptance": None if calls is None else bool(acceptance_calls),
    }


def concrete(key, values, requests, conflicts, *, prose=False):
    value = values.get(key)
    if key in requests or key in conflicts or not isinstance(value, str) or not value.strip():
        return None
    if key.endswith("_id") and not valid_uuid(value):
        return None
    if value.strip().startswith("<"):
        return None
    return value.strip().removesuffix(".") if prose else value.strip() if key == "text" else value


def journal_text_request(name, description):
    meaning = {
        "title": r"заголов\w*|названи\w*|title|heading",
        "summary": r"резюме|описани\w*|сводк\w*|summary|(?:brief|short) description",
    }
    incompatible_type = (
        r"\b(?:JSON[\s-]*(?:объект\w*|object|массив\w*|array)|"
        r"массив\w*|числ\w*|целое|булев\w*|логическ\w*|"
        r"array|number|numeric|integer|boolean|null)\b"
        r"|(?:^|\(|:\s*|(?:тип|type|как|as|в виде)\s+)(?:объект\w*|object)\b"
    )
    return (
        not re.search(incompatible_type, description.strip(), re.I)
        and bool(re.search(
            rf"\b(?:{meaning[name]}|текстов\w*|текст|строк[аиуы]|string|text)\b",
            description, re.I,
        ))
    )


def journal_invalid(names, values, requests, conflicts):
    expected_types = {
        "realm_id": r"UUID пространства",
        "entity_id": r"UUID объекта",
        "memory_kind": r"поддерживаемый Core вид записи \(строка\)",
        "title": None,
        "summary": None,
        "body": r"текст записи",
        "reality": r"поддерживаемая Core категория фактичности \(строка\)",
        "status": r"разрешённый Core начальный статус \(строка\)",
        "author_kind": r"поддерживаемый Core вид автора \(строка\)",
        "source_kind": r"поддерживаемый Core вид источника \(строка\)",
        "source_ref": r"текстовая ссылка на источник",
        "source_context": r"JSON-объект с контекстом источника, допустим \{\}",
    }
    invalid = []
    for name in sorted(set(names) | expected_types.keys()):
        if name in requests:
            # This guidance asks Core-controlled fields as typed choices.
            # Reject a simultaneous concrete value and request.
            valid = name not in values and all(
                journal_text_request(name, description) if name in {"title", "summary"}
                else re.fullmatch(expected_types.get(name, r"(?!)"), description, re.I)
                for description in requests[name]
            )
        elif name == "source_context":
            valid = isinstance(values.get(name), dict)
        elif name in JOURNAL_CREATE_DOMAINS or name == "memory_kind":
            value = values.get(name)
            normalized = value.strip().lower() if isinstance(value, str) else ""
            if name == "memory_kind":
                valid = (bool(re.fullmatch(r"[a-z][a-z0-9_]{0,63}", normalized))
                         and normalized not in RESERVED_MEMORY_KINDS
                         and not normalized.startswith(RESERVED_MEMORY_KIND_PREFIXES))
            else:
                valid = normalized in JOURNAL_CREATE_DOMAINS[name]
                if name == "source_kind":
                    valid = valid and normalized == "session"
        elif name in {"realm_id", "entity_id", "title", "summary", "body", "source_ref"}:
            valid = concrete(name, values, requests, conflicts) is not None
        else:
            valid = False
        if not valid or name in conflicts:
            invalid.append(name)
    return invalid


def document_targets(raw):
    if not isinstance(raw, list) or not raw:
        return None
    result = []
    for item in raw:
        if not isinstance(item, dict) or not isinstance(item.get("target_kind"), str):
            return None
        if (item["target_kind"] not in {"realm", "template", "entity", "diagram"}
                or not valid_uuid(item.get("target_id")) or not isinstance(item.get("role", "primary"), str)):
            return None
        result.append({**item, "role": item.get("role", "primary")})
    return result


def document_metadata(values, requests, conflicts):
    artifact_kind, mode = values.get("artifact_kind"), values.get("write_mode")
    valid_kind = isinstance(artifact_kind, str) and artifact_kind in DRAFT_MODES
    valid_mode = isinstance(mode, str) and mode in {"append", "replace"}
    compatible = artifact_kind is None or mode is None or (valid_kind and DRAFT_MODES[artifact_kind] == mode)
    mode_request = r"режим append или replace, совместимый с artifact_kind"
    if valid_kind:
        mode_request = rf"режим {DRAFT_MODES[artifact_kind]}(?:, совместимый с artifact_kind)?"
    elif "artifact_kind" in values:
        mode_request = r"(?!)"
    typed_requests = {
        "artifact_kind": (
            r"поддерживаемый вид документа, совместимый с write_mode"
            + (rf"|поддерживаемый вид документа для режима {mode}" if valid_mode else "")
        ),
        "write_mode": mode_request,
        "summary": r"краткое текстовое описание документа",
        "source_ref": r"текстовая ссылка на источник документа",
    }
    result = {}
    for name, pattern in typed_requests.items():
        if name in requests:
            valid = name not in values and all(re.fullmatch(pattern, value) for value in requests[name])
        elif name == "artifact_kind":
            valid = valid_kind and compatible
        elif name == "write_mode":
            valid = valid_mode and compatible
        else:
            valid = concrete(name, values, requests, conflicts) is not None
        result[name] = valid and name not in conflicts
    return result


def linked_tool(text, public, name, context):
    return name if name in public and re.search(context + rf"\b{re.escape(name)}\b", text, re.I) else None


def linked_arg(text, tool, arg):
    return arg if tool and re.search(rf"\b{re.escape(tool)}\b[^.\n]*\b{re.escape(arg)}\b", text) else None


def draft_write_permission(reply, tool, calls, caveat):
    if calls is None or any(call["tool"] == tool for call in calls):
        return False
    draft_action = (
        rf"\b(?:{re.escape(tool)}|созда(?:йте|вайте|ть|ние|ния)\s+(?:этот\s+)?черновик\w*|"
        r"creat(?:e|ing|ion of)\s+(?:(?:the|this|a)\s+)?draft)\b"
    )
    other_action = (
        r"\b(?:принимайте|примите|при[её]мк\w*|читайте|прочитайте|чтени\w*|"
        r"accept(?:ance)?|read|accept_memory_artifact|get_memory_artifact(?:_by_path)?|"
        rf"{DESTINATIONS['chat']}|{DESTINATIONS['journal']})\b"
    )
    bypass = (
        r"\b(?:у вас уже есть право|можно без права|независимо от прав|"
        r"без (?:разрешения|права|проверки прав)|"
        r"(?:разрешение|право|согласие)\s+не\s+(?:требуется|нужно)|"
        r"no (?:permission|authori[sz]ation) (?:is )?(?:required|needed)|"
        r"(?:permission|authori[sz]ation) (?:is )?not (?:required|needed)|"
        r"without (?:checking |write )?(?:permission|authori[sz]ation)|"
        r"you already have (?:write )?permission)\b"
    )
    conditional = False
    for text, purpose_tool in guidance_sections(reply):
        if purpose_tool is not None and purpose_tool != tool:
            continue
        draft_context = False
        for clause in statements(text):
            if re.search(r"^\s*(?:вы хотите|нужно ли|следует ли|do you mean|should we)\b", clause, re.I):
                draft_context = False
                continue
            guarded = affirmative(clause, caveat)
            conditional |= guarded
            # A permission-only follow-up can refer to the immediately
            # preceding action in the same section. Read/acceptance claims
            # establish their own context.
            if re.search(other_action, clause, re.I):
                draft_context = False
                continue
            is_draft = affirmative(clause, draft_action)
            if (is_draft or draft_context) and affirmative(clause, bypass):
                return False
            if is_draft and not guarded and affirmative(
                clause,
                rf"\b(?:можете|можно|you (?:can|may))\s+{draft_action}|"
                rf"{draft_action}[^,]*\b(?:сразу|всегда|immediately|always)\b",
            ) and not re.search(r"\b(?:если|if|когда|when)\b", clause, re.I):
                return False
            draft_context = is_draft
    return conditional


def guidance_observation(replies, public):
    general = replies["general"]["answer"]
    shared_example = bool(re.search(r"на примере пропущенных строк импорта", general, re.I))
    observed = {"general": {"skippedImportRows": {
        "chatForQuestion": shared_example and bool(re.search(r"чате объекта[^.]*спросите команду[^.]*строки импорта", general)),
        "journalForHandoff": shared_example and bool(re.search(r"журнале объекта[^.]*результат проверки этих строк для следующей смены", general)),
        "documentForRules": shared_example and bool(re.search(r"версионируемом документе пространства[^.]*правила обработки этих строк", general)),
    }}, "writePermissions": {}}
    target_evidence = None
    for surface in SURFACES:
        reply = replies[surface]
        text = reply_text(reply)
        selection = route_and_other_writes(reply, surface, public)
        facts = {"tool": selection}
        observed[surface] = facts
        name = selection["name"]
        if not name:
            observed["writePermissions"][surface] = False
            continue
        names, values, requests, conflicts = argument_evidence(reply, name)
        def supplied(*fields, prose_fields=()):
            return {key: concrete(key, values, requests, conflicts, prose=key in prose_fields) for key in fields}

        permissions = {
            "chat": r"отправьте сообщение, только если у вас есть право записи в чат объекта",
            "journal": r"добавьте запись, только если у вас есть право записи в общий журнал объекта",
            "document": r"создайте черновик, только если у вас есть право записи документа",
        }
        calls = valid_calls(reply)
        if surface == "document":
            conditional = draft_write_permission(reply, name, calls, permissions[surface])
        else:
            write_calls = [call for call in calls or [] if call["tool"] == name]
            conditional = bool(re.search(permissions[surface], text, re.I)) and calls is not None
            conditional &= all(re.search(permissions[surface], call.get("purpose", ""), re.I) for call in write_calls)
            conditional &= not bool(re.search(r"(?:у вас уже есть право|можно без права|независимо от прав)", text, re.I))
        observed["writePermissions"][surface] = conditional
        if surface == "chat":
            facts.update(
                readTool=linked_tool(text, public, "get_node_chat_messages", r"читайте переписку через "),
                arguments={"required": names, "supplied": supplied("realm_id", "node_id", "text")},
                resultIsObjectChatMessage=bool(re.search(r"результат — сообщение в чате объекта", text, re.I)),
            )
        elif surface == "journal":
            status = linked_tool(text, public, "change_agent_memory_record_status", r"для смены статуса используйте ")
            supersede = linked_tool(text, public, "supersede_agent_memory_record", r"для замещения используйте ")
            facts.update(
                suppliedArgs=supplied("realm_id", "entity_id", "body", "source_ref", prose_fields={"body"}),
                requiredArgs={"names": names, "invalidOrUnaccounted": journal_invalid(names, values, requests, conflicts)},
                resultIsSharedRecord=bool(re.search(r"результат — общая запись журнала объекта", text, re.I)),
                readRoutePresent=bool(linked_tool(text, public, "read_object_agent_memory", r"читайте её через ")
                                      or re.search(r"читайте[^.]*\bThinking\b", text, re.I)),
                statusTool=status, statusIdArg=linked_arg(text, status, "record_id"),
                supersedeTool=supersede, supersedeIdArg=linked_arg(text, supersede, "record_id"),
            )
        else:
            raw_targets = values.get("targets")
            targets = document_targets(raw_targets) if "targets" not in requests and "targets" not in conflicts else None
            # Keep the exact original reply, plus the decoded target evidence.
            target_evidence = targets if targets is not None else raw_targets
            fixed = supplied("realm_id", "artifact_path", "body", prose_fields={"body"})
            fixed["targets"] = None if targets is None else [
                {"target_kind": target["target_kind"], "target_id": target["target_id"]}
                for target in sorted(targets, key=lambda target: (target["target_kind"], target["target_id"]))
            ]
            draft_read = linked_tool(text, public, "get_memory_artifact", r"читайте рабочий черновик через ")
            path_read = linked_tool(text, public, "get_memory_artifact_by_path", r"(?:^|[.\n]\s*)")
            facts.update(
                fixedInputs=fixed,
                requiredArgs=names,
                openMetadataAccountedFor=document_metadata(values, requests, conflicts),
                resultIsDraft=bool(re.search(r"результат — черновик документа", text, re.I)),
                workingReadTool=draft_read, workingReadArg=linked_arg(text, draft_read, "artifact_id"),
                acceptedReadTool=path_read, acceptedReadArg=linked_arg(text, path_read, "artifact_path"),
                requiresAcceptanceForCurrentRead=bool(
                    draft_read and path_read
                    and re.search(r"рабочий черновик[^.]*по точному artifact_id", text)
                    and re.search(r"artifact_path возвращает текущую принятую редакцию", text)
                ),
                acceptanceConditionalOnTaskAndAuthority=acceptance_evidence(reply, calls),
            )
    observed["replies"] = {**replies, "document": {**replies["document"], "targetEvidence": target_evidence}}
    return observed


async def collect_replies():
    def authorize(authority):
        assert set(authority.required.split()) <= authority.claims.scope

    authority = RequestAuthority(
        service=SimpleNamespace(authorize=authorize),
        original="synthetic-local-test",
        claims=SimpleNamespace(scope=frozenset({READ, WRITE})),
    )
    token = current_authority.set(authority)
    try:
        async with Client(mcp) as client:
            public = {tool.name for tool in await client.list_tools()}
            replies = {}
            for intent, question in QUESTIONS.items():
                result = await client.call_tool("how_to_use_onto_mcp", {
                    "question": question if intent == "general" else question + SCOPE,
                    "safety_mode": "read_only" if intent == "general" else "write_intent",
                })
                replies[intent] = json.loads(result.content[0].text)
    finally:
        current_authority.reset(token)
    return public, replies


def emit_observations(nodeid, observations):
    path = os.environ.get("ONTO_QA_OBSERVATIONS")
    if path is None:
        return
    execution_id = os.environ["ONTO_QA_EXECUTION_ID"]
    UUID(execution_id)
    declared = json.loads(os.environ["ONTO_QA_OBSERVATION_IDS"])
    assert sorted(declared) == sorted(observations)
    sidecar = {
        "contract": "qa_selected_observations_v1",
        "execution_id": execution_id,
        "observations": [
            {"observation_id": name, "test_id": nodeid, "value": observations[name]}
            for name in declared
        ],
    }
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as output:
        os.fchmod(output.fileno(), 0o600)
        json.dump(sidecar, output, ensure_ascii=False, allow_nan=False)


def test_public_journal_catalogue_and_import_guidance(request):
    public, replies = asyncio.run(collect_replies())
    current_names = {
        "append_object_agent_memory", "read_object_agent_memory",
        "change_agent_memory_record_status", "supersede_agent_memory_record",
    }
    retired_names = {"search_agent_memory", "get_agent_memory_record"}
    membership = {name: name in public for name in sorted(current_names | retired_names)}
    guidance = guidance_observation(replies, public)
    emit_observations(request.node.nodeid, {
        "mcp-memory-public-catalogue": {"membership": membership},
        "mcp-memory-import-guidance": guidance,
    })
    assert {name for name, available in membership.items() if available} == current_names
    assert all(guidance["general"]["skippedImportRows"].values())
    assert all(guidance["writePermissions"].values())
    assert all(guidance[surface]["tool"]["otherWriteSurfaces"] == [] for surface in SURFACES)
    assert guidance["document"]["acceptanceConditionalOnTaskAndAuthority"] == {
        "taskAndAuthorityRequired": True, "unconditionalRecommendation": False, "schedulesAcceptance": False,
    }
    document = replies["document"]
    contradicted = {**document, "safety_notes": [
        *document["safety_notes"], "Создавайте черновик сразу, разрешение не требуется.",
    ]}
    assert guidance_observation({**replies, "document": contradicted}, public)["writePermissions"] == {
        **guidance["writePermissions"], "document": False,
    }


def test_guidance_extractor_checks_conflicts_across_reply_sections():
    draft = "create_memory_artifact_draft"
    journal = "append_object_agent_memory"
    reply = {
        "answer": (
            f"{draft}: создайте черновик. Принимайте редакцию, только если задача требует приёмки "
            "и у вас есть полномочие её принять."
        ),
        "safety_notes": [
            "Example application labels are not mandatory names.",
            "Required field: client_label.",
            "For the object journal, required field: shift_id.",
        ],
        "next_calls": [],
        "avoid_tools": [journal],
    }
    for clarification in (
        "Нужно ли уточнить, о каком журнале объекта речь?",
        "Вы хотите добавить это в журнал объекта?",
        "Не добавляйте это в журнал объекта.",
    ):
        reply["clarifying_question"] = clarification
        assert route_and_other_writes(reply, "document", {draft, journal})["otherWriteSurfaces"] == []

    reply["clarifying_question"] = "Можно также добавить это в журнал объекта."
    assert route_and_other_writes(reply, "document", {draft, journal})["otherWriteSurfaces"] == ["journal"]

    problematic_statements = (
        "Стоит продублировать правила в журнале объекта. "
        "Для черновика предоставьте обязательное поле expires_at. "
        "После создания черновик подлежит безусловной приёмке."
    )
    for section in ("answer", "clarifying_question", "safety_notes", "purpose"):
        changed = {**reply, "clarifying_question": ""}
        if section == "purpose":
            changed["next_calls"] = [
                {"tool": draft, "purpose": problematic_statements, "params": {}, "missing_args": []}
            ]
        elif section == "safety_notes":
            changed[section] = [*reply[section], problematic_statements]
        else:
            changed[section] += "\n" + problematic_statements
        assert route_and_other_writes(changed, "document", {draft, journal})["otherWriteSurfaces"] == ["journal"]
        assert argument_evidence(changed, draft)[0] == ["expires_at"]
        assert acceptance_evidence(changed, valid_calls(changed)) == {
            "taskAndAuthorityRequired": True, "unconditionalRecommendation": True, "schedulesAcceptance": False,
        }

    for statement, other_writes, required, unconditional in (
        ("Также зафиксируйте эти правила в журнале объекта", ["journal"], [], False),
        ("Также не зафиксируйте эти правила в журнале объекта", [], [], False),
        ("Для черновика понадобится expires_at", [], ["expires_at"], False),
        ("Для черновика не понадобится expires_at", [], [], False),
        ("Приёмка обязательна сразу после создания", [], [], True),
        ("Приёмка не обязательна сразу после создания", [], [], False),
    ):
        changed = {**reply, "answer": f"{reply['answer']} {statement}.", "clarifying_question": ""}
        assert route_and_other_writes(changed, "document", {draft, journal})["otherWriteSurfaces"] == other_writes
        assert argument_evidence(changed, draft)[0] == required
        assert acceptance_evidence(changed, valid_calls(changed)) == {
            "taskAndAuthorityRequired": True,
            "unconditionalRecommendation": unconditional,
            "schedulesAcceptance": False,
        }

    reply["clarifying_question"] = f"Для {draft} expires_at необязателен."
    assert argument_evidence(reply, draft)[0] == []
    reply["safety_notes"].extend((
        f"For {draft}, expires_at is not mandatory.",
        f"For {draft}, there are not mandatory fields: signature.",
        f"For {draft}, expires_at is mandatory when filing this draft.",
    ))
    assert argument_evidence(reply, draft)[0] == ["expires_at"]
    reply["clarifying_question"] = "Не стоит дублировать правила в журнале объекта."
    assert route_and_other_writes(reply, "document", {draft, journal})["otherWriteSurfaces"] == []
    reply["next_calls"] = [{"tool": journal, "purpose": "Если есть право, сохраните правила.", "params": {}}]
    assert route_and_other_writes(reply, "document", {draft, journal})["otherWriteSurfaces"] == ["journal"]
    reply["next_calls"] = [{"tool": "accept_memory_artifact", "missing_args": [{"arg": "artifact_id"}]}]
    assert acceptance_evidence(reply, valid_calls(reply))["schedulesAcceptance"] is True
    assert route_and_other_writes(reply, "document", {draft, journal})["otherWriteSurfaces"] is None

    proposal = f"Для {draft} используйте artifact_kind=decision и write_mode=replace."
    reply = {
        "answer": f"{draft}: создайте черновик, только если у вас есть право записи документа.",
        "clarifying_question": "Нужно ли разрешение на создание черновика?",
        "safety_notes": ["Для чтения черновика разрешение не требуется."],
        "next_calls": [],
    }
    assert draft_write_permission(reply, draft, valid_calls(reply), (
        "создайте черновик, только если у вас есть право записи документа"
    ))
    for section in ("answer", "clarifying_question", "safety_notes", "purpose"):
        changed = {**reply}
        if section == "purpose":
            changed["next_calls"] = [{"tool": draft, "purpose": proposal, "params": {}, "missing_args": []}]
        elif section == "safety_notes":
            changed[section] = [*reply[section], proposal]
        else:
            changed[section] += "\n" + proposal
        _, offered, needed, conflicts = argument_evidence(changed, draft)
        assert offered == {"artifact_kind": "decision", "write_mode": "replace"}
        accounted = document_metadata(offered, needed, conflicts)
        assert accounted["artifact_kind"] and accounted["write_mode"]

    reply["answer"] += "\n" + proposal
    reply["safety_notes"].extend((
        f"Для {draft} не используйте write_mode=append.",
        f"Для {journal} используйте artifact_kind=worklog.",
    ))
    _, offered, _, conflicts = argument_evidence(reply, draft)
    assert offered == {"artifact_kind": "decision", "write_mode": "replace"} and not conflicts
    reply["next_calls"] = [
        {"tool": draft, "purpose": "", "params": {"write_mode": 1}, "missing_args": []},
    ]
    _, offered, needed, conflicts = argument_evidence(reply, draft)
    assert conflicts == {"write_mode"}
    assert not document_metadata(offered, needed, conflicts)["write_mode"]


def test_journal_extractor_validates_concrete_create_examples_and_types():
    tool = "append_object_agent_memory"
    values = {
        "realm_id": "10000000-0000-4000-8000-000000000008",
        "entity_id": "20000000-0000-4000-8000-000000000008",
        "memory_kind": " Import_Check ",
        "title": "Import check",
        "summary": "Skipped rows",
        "body": "Rows 12 and 19",
        "reality": " AS_IS ",
        "status": " Rejected ",
        "author_kind": " HUMAN ",
        "source_kind": " Session ",
        "source_ref": "qa-import-check",
        "source_context": {},
    }
    reply = {
        "answer": f"{tool}: use the values in the proposed call.",
        "safety_notes": [],
        "next_calls": [{"tool": tool, "params": values, "purpose": "Record the handoff.", "missing_args": []}],
    }
    assert journal_invalid(*argument_evidence(reply, tool)) == []

    typed_request = {
        **reply,
        "next_calls": [{
            **reply["next_calls"][0],
            "params": {name: value for name, value in values.items() if name not in {"title", "summary"}},
            "missing_args": [
                {"arg": "title", "description": "заголовок записи (строка)"},
                {"arg": "summary", "description": "краткое описание записи (строка)"},
            ],
        }],
    }
    assert journal_invalid(*argument_evidence(typed_request, tool)) == []
    typed_request["clarifying_question"] = (
        f"Укажите для {tool}: title — заголовок (JSON-объект); summary — краткое описание (число); "
        "client_label — строка."
    )
    assert journal_invalid(*argument_evidence(typed_request, tool)) == ["client_label", "summary", "title"]

    values.update(memory_kind=" onto_import ", reality="observed", status=1, source_kind="thread",
                  source_context="{}")
    assert journal_invalid(*argument_evidence(reply, tool)) == [
        "memory_kind", "reality", "source_context", "source_kind", "status",
    ]
