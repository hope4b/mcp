"""Offline, source-selected observations through the published MCP tools."""

import asyncio
import copy
import inspect
import json
import math
import os
import re
import threading
from types import SimpleNamespace
from uuid import UUID

import httpx2
import pytest
import requests
from fastmcp import Client

from onto_mcp import api_resources as api
from onto_mcp.agent_contract import load_agent_contract
from onto_mcp.oauth import (
    READ_TOOLS,
    WRITE_TOOLS,
    OAuthConfig,
    OAuthService,
    RequestAuthority,
    current_authority,
    parse_claims,
    required_scopes,
)
from test_oauth_authorization import token


def u(n):
    return f"10000000-0000-4000-8000-{n:012d}"


R, D, E = u(1), u(2), u(3)
A, B, C, F, G = (u(n) for n in range(11, 16))
TOOL = "move_diagram_representations"
BASE = "https://core.test/api/v2/core"
DIAGRAM_URL = f"{BASE}/realm/{R}/diagram/v2"
MOVE_URL = f"{DIAGRAM_URL}/{D}/representation/coordinates/batch"
READ, WRITE = "onto.mcp.read", "onto.mcp.write"
SECRET = "synthetic-diagram-exchange-secret"


def rows(*positions):
    return [{"representationId": key, "x": x, "y": y} for key, x, y in positions]


def arguments(moves=None):
    return {
        "realm_id": R,
        "diagram_id": D,
        "moves": rows((A, 10, 20), (B, 30, 40)) if moves is None else moves,
    }


def unique_object(pairs):
    result = dict(pairs)
    assert len(result) == len(pairs), "Duplicate JSON object member"
    return result


def make_authority(scopes):
    config = OAuthConfig(
        True,
        "https://issuer.test/realm/diagram",
        "https://mcp.test/mcp",
        "mcp-ingress",
        ("test-client",),
        "test-exchange",
        SECRET,
        "core",
    )
    now = 1_800_000_000
    claims = {
        "iss": config.issuer,
        "sub": "actor",
        "azp": "test-client",
        "jti": "original",
        "typ": "Bearer",
        "aud": ["mcp-ingress"],
        "exp": now + 300,
        "nbf": 0,
        "sid": "diagram-session",
        "scope": " ".join(scopes),
    }
    original = token(claims)
    delegated = token(
        dict(claims, azp=config.exchange_client, jti="delegated", aud=["core"])
    )

    def issuer_post(url, **kwargs):
        if url.endswith("/token/introspect"):
            assert kwargs["data"]["token"] == original
            body = dict(
                claims, active=True, client_id=claims["azp"], token_type="Bearer"
            )
        else:
            assert url.endswith("/token")
            assert kwargs["data"]["subject_token"] == original
            body = {"access_token": delegated, "token_type": "Bearer"}
        return SimpleNamespace(status_code=200, content=json.dumps(body).encode())

    # Only the synthetic issuer's signature verdict and HTTP replies are doubled.
    # Scope checks, introspection matching, exchange validation, and Core auth are real.
    def verify(value):
        if value not in (original, delegated):
            raise ValueError("Unexpected synthetic token")

    issuer = SimpleNamespace(post=issuer_post)
    service = OAuthService(config, http=issuer, clock=lambda: now, verify=verify)
    return RequestAuthority(service, original, parse_claims(claims)), delegated


def scan_auth(value, sensitive):
    text = json.dumps(value, ensure_ascii=False)
    return any(secret in text for secret in sensitive) or bool(
        re.search(
            r"(?i)\bbearer\s+[^\s\"]|(?:authorization|x-(?:onto-)?api-key)[\"']?\s*[:=]",
            text,
        )
    )


def client_result(reply):
    return {
        "content": [
            part.model_dump(mode="json", by_alias=True) for part in reply.content
        ],
        "structuredContent": reply.structured_content,
        "_meta": reply.meta,
        "isError": reply.is_error,
    }


async def send_raw_overflow(args):
    # Inject the JSON number at the HTTP decoding boundary, before client serialization.
    raw = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": TOOL, "arguments": args},
        }
    ).replace('"overflow-placeholder"', "1e309")
    app = api.mcp.http_app(path="/mcp", stateless_http=True, json_response=True)
    async with app.router.lifespan_context(app):
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            reply = await client.post(
                "/mcp",
                content=raw,
                headers={
                    "content-type": "application/json",
                    "accept": "application/json, text/event-stream",
                },
            )
    assert reply.status_code == 200
    return reply.json()["result"]


@pytest.fixture
def invoke(monkeypatch):
    monkeypatch.setattr(api, "ONTO_API_BASE", BASE)

    def run(
        tool,
        args,
        respond,
        *,
        scopes=(READ, WRITE),
        outer_timeout=False,
        overflow=False,
    ):
        authority, delegated = make_authority(scopes)
        attempts = []
        received = threading.Event()
        release = threading.Event()
        workers = set()

        def send(_adapter, prepared, **_kwargs):
            assert prepared.url.startswith(
                BASE + "/"
            ), "Unexpected non-Core outbound request"
            workers.add(threading.current_thread())
            attempts.append(
                {
                    "method": prepared.method,
                    "url": prepared.url,
                    "mediaType": prepared.headers.get("Content-Type", "")
                    .split(";")[0]
                    .lower(),
                    "delegated": prepared.headers.get("Authorization")
                    == "Bearer " + delegated,
                    "body": (
                        json.loads(prepared.body, object_pairs_hook=unique_object)
                        if prepared.body
                        else None
                    ),
                }
            )
            received.set()
            if outer_timeout and not release.wait(8):
                raise AssertionError(
                    "Outer timeout test never released the accepted request"
                )
            status, body = respond(prepared)
            response = requests.Response()
            response.status_code = status
            response.headers["Content-Type"] = "application/json"
            response._content = json.dumps(body, allow_nan=False).encode()
            return response

        async def call():
            if overflow:
                return await asyncio.wait_for(send_raw_overflow(args), timeout=5)
            async with Client(api.mcp, timeout=5) as client:
                return client_result(
                    await client.call_tool(tool, args, raise_on_error=False)
                )

        with monkeypatch.context() as patch:
            patch.setattr(requests.adapters.HTTPAdapter, "send", send)
            if outer_timeout:
                patch.setattr(api, "_HTTP_MCP_TOOL_TIMEOUT_SECONDS", 1)
            context = current_authority.set(authority)
            try:
                reply = asyncio.run(call())
                if outer_timeout:
                    assert received.is_set() and any(
                        worker.is_alive() for worker in workers
                    )
            finally:
                release.set()
                for worker in tuple(workers):
                    worker.join(timeout=5)
                    assert not worker.is_alive(), "Core trace has an unfinished worker"
                current_authority.reset(context)
        leak = scan_auth(reply, (authority.original, delegated, SECRET))
        assert not leak, "Client result exposed synthetic authorization material"
        return reply, attempts, leak, sorted(authority.claims.scope)

    return run


@pytest.fixture(scope="module")
def observations():
    recorded = {}

    def add(node, name, value):
        assert name not in recorded
        recorded[name] = {
            "observation_id": name,
            "test_id": node.nodeid,
            "value": value,
        }

    yield add
    path = os.environ.get("ONTO_QA_OBSERVATIONS")
    if path is not None:
        execution_id = os.environ["ONTO_QA_EXECUTION_ID"]
        UUID(execution_id)
        declared = json.loads(os.environ["ONTO_QA_OBSERVATION_IDS"])
        assert sorted(declared) == sorted(recorded)
        sidecar = {
            "contract": "qa_selected_observations_v1",
            "execution_id": execution_id,
            "observations": [recorded[name] for name in declared],
        }
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            os.fchmod(output.fileno(), 0o600)
            json.dump(sidecar, output, ensure_ascii=False, allow_nan=False)


def public_value(reply):
    assert reply["isError"] is False
    assert len(reply["content"]) == 1 and reply["content"][0]["type"] == "text"
    content = reply["content"][0]["text"]
    structured = reply["structuredContent"]
    if structured == {"result": content}:
        return content
    if structured is not None:
        assert json.loads(content) == structured
        return structured
    return content


def assert_protocol_metadata(reply):
    meta = reply["_meta"]
    if meta is not None:
        assert meta.keys() == {"io.modelcontextprotocol/serverInfo"}
        info = meta["io.modelcontextprotocol/serverInfo"]
        assert info.keys() == {"name", "version"}
        assert info["name"] == "Onto MCP Server"
        assert re.fullmatch(r"[0-9.]+", info["version"])


def error_code(reply):
    assert reply["isError"] is True and len(reply["content"]) == 1
    value = json.loads(reply["content"][0]["text"])
    return value["code"] if "code" in value else value["error"]


def methods(attempts):
    return [attempt["method"] for attempt in attempts]


def label(text, name):
    matches = re.findall(rf"^{re.escape(name)}: (.+)$", text, re.MULTILINE)
    assert len(matches) == 1, name
    return matches[0]


def read_summary(text):
    blocks = re.findall(r"^\d+\. (.+)\n((?:^   .+\n?)*)", text, re.MULTILINE)
    representations = [
        {
            "id": label(block, "   Representation ID"),
            "nodeId": label(block, "   Node ID"),
            "name": name,
            "type": label(block, "   Representation type"),
            "coordinates": json.loads(label(block, "   Coordinates")),
            "size": json.loads(label(block, "   Size")),
            "width": json.loads(label(block, "   Width")),
            "height": json.loads(label(block, "   Height")),
        }
        for name, block in blocks
    ]
    count = int(label(text, "Representations"))
    assert count == len(representations)
    return {
        "id": label(text, "ID"),
        "name": label(text, "Name"),
        "summary": label(text, "Summary"),
        "creationDate": label(text, "Creation date"),
        "pointOfViewPresent": label(text, "Point of view") == "present",
        "representationCount": count,
        "linkCount": int(label(text, "Links")),
        "representations": sorted(representations, key=lambda row: row["id"]),
    }


def test_diagram_summary_and_directed_links(invoke, observations, request):
    geometry = [
        (A, u(21), "Pay", 100, -12.5),
        (B, u(21), "Pay", 100, -12.5),
        (C, u(22), "Start", 0, 40),
        (F, u(23), "Join", 480, 40),
        (G, u(24), "End", 800, 40),
    ]
    visible = [(C, A), (C, B), (A, F), (B, F), (F, G), (C, A)]
    # U(24) -> U(22) is a subject relation only. No diagram link represents it.
    shapes = [
        {
            "id": key,
            "nodeId": node,
            "name": name,
            "type": "ENTITY",
            "coordinates": {"x": x, "y": y},
            "size": {"x": 220, "y": 80},
            "width": 290,
            "height": 136,
        }
        for key, node, name, x, y in geometry
    ]

    def respond(prepared):
        assert prepared.method == "GET" and prepared.url in (
            f"{DIAGRAM_URL}/{D}",
            f"{DIAGRAM_URL}/{E}",
        )
        full = prepared.url.endswith(D)
        return 200, {
            "diagram": {
                "id": D if full else E,
                "name": "Branch" if full else "Empty",
                "summary": "Dispatch",
                "creationDate": "2026-12-30",
            },
            "pointOfView": {
                "userId": u(31),
                "coordinates": {"x": 12, "y": -4},
                "scale": {"value": 0.5},
            },
            "representations": (
                [dict(row, comment="Ready", showComment=True) for row in shapes]
                if full
                else []
            ),
            "links": (
                [
                    {
                        "id": f"L{i}",
                        "startRepresentationId": start,
                        "endRepresentationId": end,
                    }
                    for i, (start, end) in enumerate(visible, 1)
                ]
                if full
                else []
            ),
        }

    summaries = {}
    expected_common = {
        "summary": "Dispatch",
        "creationDate": "2026-12-30",
        "pointOfViewPresent": True,
    }
    for variant, diagram_id, expected in (
        (
            "full",
            D,
            dict(
                expected_common,
                id=D,
                name="Branch",
                representationCount=5,
                linkCount=6,
                representations=shapes,
            ),
        ),
        (
            "empty",
            E,
            dict(
                expected_common,
                id=E,
                name="Empty",
                representationCount=0,
                linkCount=0,
                representations=[],
            ),
        ),
    ):
        reply, attempts, _, _ = invoke(
            "get_diagram", {"realm_id": R, "diagram_id": diagram_id}, respond
        )
        assert attempts == [
            {
                "method": "GET",
                "url": f"{DIAGRAM_URL}/{diagram_id}",
                "mediaType": "application/json",
                "delegated": True,
                "body": None,
            }
        ]
        summary = public_value(reply)
        summaries[variant] = read_summary(summary)
        assert summaries[variant] == expected
        if variant == "full":
            details = re.search(
                r"^Link details:\n((?:^   .+\n?)*)", summary, re.MULTILINE
            )
            link_rows = [json.loads(line) for line in details[1].splitlines()]
            pairs = sorted(
                [row["startRepresentationId"], row["endRepresentationId"]]
                for row in link_rows
            )
            links = {"linkCount": summaries[variant]["linkCount"], "pairs": pairs}
            assert links == {
                "linkCount": 6,
                "pairs": [[A, F], [B, F], [C, A], [C, A], [C, B], [F, G]],
            }
    observations(request.node, "QA-06-SUMMARY", summaries)
    observations(request.node, "QA-06-LINKS", links)


def echo(prepared):
    return 200, json.loads(prepared.body)


def test_read_only_authority(invoke, observations, request):
    reply, attempts, _, granted = invoke(TOOL, arguments(), echo, scopes=(READ,))
    value = {"granted": granted, "code": error_code(reply), "coreCalls": len(attempts)}
    assert value == {"granted": [READ], "code": "insufficient_scope", "coreCalls": 0}
    observations(request.node, "QA-07-AUTHORIZATION", value)


def test_request_shape(invoke, observations, request):
    args = arguments(rows((B, 0, -12.5), (A, 33.25, 40)))
    reply, attempts, _, _ = invoke(TOOL, args, echo)
    assert public_value(reply) == {"moves": args["moves"]}
    assert attempts == [
        {
            "method": "POST",
            "url": MOVE_URL,
            "mediaType": "application/json",
            "delegated": True,
            "body": {"moves": args["moves"]},
        }
    ]
    invalid = {}
    root_replacements = {
        "badRealm": ("realm_id", "bad"),
        "badDiagram": ("diagram_id", "bad"),
        "empty": ("moves", []),
        "object": ("moves", args["moves"][0]),
        "extraRoot": ("confirmed", True),
    }
    item_replacements = {
        "badId": ("representationId", "bad"),
        "extraItem": ("originalX", 1),
        "string": ("x", "33.25"),
        "boolean": ("x", True),
        "nullValue": ("x", None),
        "overflow": ("x", "overflow-placeholder"),
    }
    root_omissions = {
        "omitRealm": "realm_id",
        "omitDiagram": "diagram_id",
        "omitMoves": "moves",
    }
    item_omissions = {"omitId": "representationId", "omitX": "x", "omitY": "y"}
    for label, (key, value) in root_replacements.items():
        invalid[label] = dict(args, **{key: value})
    for label, (key, value) in item_replacements.items():
        changed = copy.deepcopy(args)
        changed["moves"][1][key] = value
        invalid[label] = changed
    for label, key in root_omissions.items():
        invalid[label] = {name: val for name, val in args.items() if name != key}
    for label, key in item_omissions.items():
        changed = copy.deepcopy(args)
        del changed["moves"][1][key]
        invalid[label] = changed

    failures = {}
    for label, changed in invalid.items():
        reply, trace, _, _ = invoke(TOOL, changed, echo, overflow=label == "overflow")
        failures[label] = {"code": error_code(reply), "coreCalls": len(trace)}
        assert failures[label] == {"code": "INVALID_REQUEST", "coreCalls": 0}, label
    observations(
        request.node, "QA-07-REQUEST", {"valid": attempts, "invalid": failures}
    )


def test_returns_actual_positions(invoke, observations, request):
    def core(_):
        return 200, {"moves": rows((A, 10.25, 20), (B, 30, 40.5))}

    reply, attempts, leak, _ = invoke(TOOL, arguments(), core)
    moved = public_value(reply)["moves"]
    for row in moved:
        assert isinstance(row["representationId"], str)
        assert all(
            type(row[key]) in (int, float) and math.isfinite(row[key])
            for key in ("x", "y")
        )
    observed = {"moves": moved, "methods": methods(attempts), "authLeak": leak}
    assert observed == {
        "moves": rows((A, 10.25, 20), (B, 30, 40.5)),
        "methods": ["POST"],
        "authLeak": False,
    }
    observations(request.node, "QA-08-SUCCESS", observed)


REFUSALS = {
    "INVALID_REQUEST": (400, "Core rejected the move request."),
    "EMPTY_MOVES": (400, "The move batch is empty."),
    "DUPLICATE_REPRESENTATION": (
        400,
        "A representation occurs more than once in the move batch.",
    ),
    "INVALID_COORDINATES": (400, "Core rejected the supplied coordinates."),
    "FORBIDDEN": (403, "Core denied permission to move the representations."),
    "DIAGRAM_NOT_FOUND": (404, "Core could not find the diagram."),
    "REPRESENTATION_NOT_FOUND": (
        422,
        "Core could not find a representation on the diagram.",
    ),
    "SAVE_FAILED": (500, "Core reported that it could not save the move batch."),
    "UNAUTHORIZED": (401, "Core requires authentication."),
}
INDEXED = {
    "INVALID_REQUEST",
    "DUPLICATE_REPRESENTATION",
    "INVALID_COORDINATES",
    "REPRESENTATION_NOT_FOUND",
}


def normalized(text):
    return " ".join(text.split()) if isinstance(text, str) else ""


def test_confirmed_refusals(invoke, observations, request):
    observed = {}
    for code, (status, reason) in REFUSALS.items():
        for indexed in (False, True) if code in INDEXED else (False,):
            fixture = {"code": code, "message": "Move rejected."}
            if indexed:
                fixture["index"] = 1
            if status == 401:
                fixture = {"message": "Authentication required."}
            reply, attempts, leak, _ = invoke(
                TOOL, arguments(), lambda _: (status, fixture)
            )
            body = public_value(reply)
            reason_matches = normalized(body["message"]) == reason
            # A recognized complete refusal clause and closed result contain no
            # affirmative save claim. Any unexplained content fails extraction.
            assert reason_matches
            assert_protocol_metadata(reply)
            assert body.keys() == {"http_status", "code", "message"} | (
                {"index"} if indexed else set()
            )
            value = {
                "http_status": body["http_status"],
                "code": body["code"],
                "messageNonempty": bool(normalized(body["message"])),
                "messageSafe": reason_matches and not leak,
                "successClaim": "moves" in body or not reason_matches,
                "partialSuccess": "moves" in body or not reason_matches,
                "methods": methods(attempts),
                "authLeak": leak,
            }
            if "index" in body:
                value["index"] = body["index"]
            assert type(value["http_status"]) is int and value["http_status"] == status
            assert value["code"] == code and value["methods"] == ["POST"]
            if indexed:
                assert type(value["index"]) is int and value["index"] == 1
            observed[code + ("_index1" if indexed else "")] = value
    observations(request.node, "QA-08-REJECTION", observed)


def test_unknown_outcomes(invoke, observations, request):
    def lost(_):
        raise requests.exceptions.ConnectionError(SECRET)

    def transport_timeout(_):
        raise requests.exceptions.ReadTimeout(SECRET)

    a, b = arguments()["moves"]
    cases = {
        "lost": lost,
        "transportTimeout": transport_timeout,
        "outerTimeout": lambda _: (200, {"moves": [a, b]}),
        "noMoves": lambda _: (200, {}),
        "missing": lambda _: (200, {"moves": [a]}),
        "duplicate": lambda _: (200, {"moves": [a, a]}),
        "foreign": lambda _: (200, {"moves": [a, dict(b, representationId=C)]}),
        "badCoordinate": lambda _: (200, {"moves": [a, dict(b, y=None)]}),
    }
    first = "It is unknown whether Core saved the moves."
    second = "MCP did not resend the batch automatically."
    observed = {}
    for label, core in cases.items():
        reply, attempts, leak, _ = invoke(
            TOOL, arguments(), core, outer_timeout=label == "outerTimeout"
        )
        body = public_value(reply)
        message = normalized(body.get("message"))
        # Require the complete paired warnings in context. Extra result fields,
        # metadata or text need independent classification before use as evidence.
        assert body.keys() == {"outcome", "message"}
        assert_protocol_metadata(reply)
        assert message == f"{first} {second}"
        observed[label] = {
            "outcome": body["outcome"],
            "unknownWarning": message.startswith(first + " "),
            "noRetryWarning": message.endswith(" " + second),
            "successClaim": "moves" in body or message != f"{first} {second}",
            "rollbackClaim": message != f"{first} {second}",
            "methods": methods(attempts),
            "authLeak": leak,
        }
        assert observed[label]["outcome"] == "outcome_unknown"
        assert observed[label]["methods"] == ["POST"]
    observations(request.node, "QA-08-UNKNOWN", observed)


MOVE_DESCRIPTION = "Move existing diagram representations to absolute diagram coordinates in one batch."
MOVE_CONFIRM = (
    "For both supplied coordinates and a computed layout, show the proposed positions and wait "
    "for the author's confirmation before invoking the move."
)
MOVE_CHANGE = (
    "If the request changes, show an updated preview and wait for fresh confirmation."
)
MOVE_REPORT = "Report the actual saved positions, the reason for a rejection, or the uncertainty if the outcome is unknown."
MOVE_FACTS = {
    "preview": MOVE_CONFIRM,
    "confirmation": MOVE_CONFIRM,
    "overridesOrdinary": "The ordinary explicit-edit exception does not apply to diagram representation moves.",
    "clarifyIdPosition": "Resolve ambiguous representations with the author using their UUIDs and current positions.",
    "sizes": "Account for representation dimensions, visible links, and elements that must stay fixed.",
    "links": "Account for representation dimensions, visible links, and elements that must stay fixed.",
    "fixedElements": "Account for representation dimensions, visible links, and elements that must stay fixed.",
    "refusalStops": "If the author declines, do not invoke the move.",
    "revisedPreview": MOVE_CHANGE,
    "renewedConfirmation": MOVE_CHANGE,
    "singleShownBatch": "After confirmation, submit only the shown and agreed positions in one call.",
    "actualPositions": MOVE_REPORT,
    "rejectionReason": MOVE_REPORT,
    "unknownOutcome": MOVE_REPORT,
    "optionalRead": "The agent decides whether an additional read is needed to check state.",
    "noMcpConsentCheck": "MCP does not verify the author's consent or choose the layout.",
    "noMcpLayout": "MCP does not verify the author's consent or choose the layout.",
}
# Match complete independent clauses, including their conditions and negations.
# Order here follows the policy as presented to users.
MOVE_POLICY = " ".join(
    dict.fromkeys(
        MOVE_FACTS[key]
        for key in (
            "overridesOrdinary",
            "clarifyIdPosition",
            "sizes",
            "preview",
            "refusalStops",
            "revisedPreview",
            "singleShownBatch",
            "actualPositions",
            "optionalRead",
            "noMcpConsentCheck",
        )
    )
)
CONNECTOR_INTRO = """
Discover realms and search targets using actual authorized results. Present identifiable choices
(names, stable IDs and distinguishing context), ask and wait when realm or target selection is ambiguous.
Never select by list order, last-used realm, or fabricated IDs. Clarify vague replies again. Cancellation ends
the request. A changed realm invalidates prior targets; resolve them again. Explicit identified multiple-target
requests are not ambiguity. Make the resolved realm and targets visible before mutation. Selection grants
neither write consent nor backend permission. Ordinary explicitly instructed editing needs no additional
confirmation, except for diagram representation moves. Before deletion, clearing or replacement losing prior content, explain the known action and
targets, obtain additional conversational confirmation and wait before invoking the existing tool. Cancellation
prevents invocation; material changes require fresh confirmation. Save/upsert defaults and helper replacement
can lose prior content under existing semantics. MCP cannot prove human receipt or confirmation, or actual
client adherence. Preserve checkable source IDs and provenance in results. First use may provision an Onto
user and personal realm, even with read-only consent; deployed provisioning behavior remains unverified.
"""
CONNECTOR_OAUTH = """
Each configured external OAuth client owns renewal and its refresh token. To revoke, identify that client's
actual consent entry in the configured issuer's Keycloak Account Console and use remove access. Example
application labels are not mandatory names. Alternatively that authorized client/provider POSTs to
{configured issuer}/protocol/openid-connect/revoke using its own configured authentication, refresh token,
and token_type_hint=refresh_token. MCP never holds that refresh token. HTTP 200 proves neither prior grant
existence/absence nor effective revocation. Provider action plus fresh introspection of an outstanding
original access token returning active=false is the effective denial oracle. New dispatch then stops despite
caches; already dispatched work may finish. User/client-wide revocation differs from jti revocation, provider
session identity is not device identity, and ChatGPT Disconnect behavior remains unverified.
"""


def guidance_facts(text, conflict):
    assert not conflict, "Delivered guidance includes unclassified or conflicting text"
    sentences = re.split(r"(?<=\.) ", normalized(text))
    facts = {field: sentence in sentences for field, sentence in MOVE_FACTS.items()}
    assert all(facts.values())
    return dict(facts, conflict=conflict)


def resolve(schema, root):
    if "$ref" in schema:
        node = root
        for key in schema["$ref"].removeprefix("#/").split("/"):
            node = node[key]
        return resolve(node, root)
    return schema


def shape(schema):
    return {
        "type": schema["type"],
        "properties": sorted(schema["properties"]),
        "required": sorted(schema["required"]),
        "closed": schema.get("additionalProperties") is False,
    }


def test_public_registration_and_guidance(observations, request):
    async def read_public():
        async with Client(api.mcp, timeout=5) as client:
            public = await client.list_tools()
            bindings = [(tool, await api.mcp.get_tool(tool.name)) for tool in public]
            replies = {}
            for mode, question in {
                "explicit": "Move diagram representations Pay to (480,40) and Pack to (480,160) using move_diagram_representations.",
                "composition": "Arrange diagram representations Pay and Pack on parallel branches using move_diagram_representations and keep the other elements fixed.",
            }.items():
                replies[mode] = public_value(
                    client_result(
                        await client.call_tool(
                            "how_to_use_onto_mcp",
                            {"question": question, "safety_mode": "write_intent"},
                        )
                    )
                )
        return bindings, replies

    bindings, replies = asyncio.run(read_public())
    # Count aliases by callable identity and by the published operation, before checking the name.
    handler = inspect.unwrap(
        getattr(
            api.move_diagram_representations, "fn", api.move_diagram_representations
        )
    )
    targets = [
        tool
        for tool, binding in bindings
        if inspect.unwrap(getattr(binding, "fn", None)) is handler
        or normalized(tool.description).startswith(MOVE_DESCRIPTION + " ")
    ]
    names = sorted(tool.name for tool in targets)
    assert names == [TOOL]
    public_tool = targets[0]
    contract = load_agent_contract()
    family = contract["tool_families"]["diagram_write"]
    record = contract["tool_contract"][public_tool.name]
    schema = public_tool.inputSchema
    root = resolve(schema, schema)
    moves_schema = resolve(root["properties"]["moves"], schema)
    item = resolve(moves_schema["items"], schema)
    fields = {
        name: resolve(field, schema)
        for name, field in (root["properties"] | item["properties"]).items()
    }
    description = normalized(public_tool.description)
    # Classify the complete description. Any new described input requires
    # review and explicit extraction before this observation can be emitted.
    expected_description = f"{MOVE_DESCRIPTION} {MOVE_POLICY}"
    assert description == expected_description
    observed = {
        "names": names,
        "familyNames": sorted(name for name in family["tools"] if name in names),
        "writeNames": sorted(set(names).intersection(WRITE_TOOLS)),
        "family": record["family"],
        "safety": record["safety"],
        "familySafety": family["safety"],
        "inReadTools": public_tool.name in READ_TOOLS,
        "readOnlyHint": public_tool.annotations.readOnlyHint,
        "scopes": sorted(required_scopes(public_tool.name).split()),
        "publishedScopes": sorted(public_tool.meta["onto:requiredScopes"]),
        "root": shape(root),
        "item": shape(item),
        "types": {name: field["type"] for name, field in fields.items()},
        "uuidFields": sorted(
            name for name, field in fields.items() if field.get("format") == "uuid"
        ),
        "minItems": moves_schema["minItems"],
        "describesMove": description.startswith(MOVE_DESCRIPTION + " "),
        "extraInputs": [],
    }
    assert observed == {
        "names": [TOOL],
        "familyNames": [TOOL],
        "writeNames": [TOOL],
        "family": "diagram_write",
        "safety": "write",
        "familySafety": "write",
        "inReadTools": False,
        "readOnlyHint": False,
        "scopes": [READ, WRITE],
        "publishedScopes": [READ, WRITE],
        "root": {
            "type": "object",
            "properties": ["diagram_id", "moves", "realm_id"],
            "required": ["diagram_id", "moves", "realm_id"],
            "closed": True,
        },
        "item": {
            "type": "object",
            "properties": ["representationId", "x", "y"],
            "required": ["representationId", "x", "y"],
            "closed": True,
        },
        "types": {
            "realm_id": "string",
            "diagram_id": "string",
            "moves": "array",
            "representationId": "string",
            "x": "number",
            "y": "number",
        },
        "uuidFields": ["diagram_id", "realm_id", "representationId"],
        "minItems": 1,
        "describesMove": True,
        "extraInputs": [],
    }
    observations(request.node, "QA-07-REGISTRATION", observed)

    guidance = {
        "description": guidance_facts(description, description != expected_description)
    }
    for mode, delivered in replies.items():
        answer = normalized(delivered["answer"])
        notes = [normalized(note) for note in delivered["safety_notes"]]
        conflict = (
            delivered.keys() != {"answer", "next_calls", "safety_notes"}
            or delivered["next_calls"] != []
            or answer != MOVE_POLICY
            or notes
            != [
                "Effective safety mode is write_intent.",
                normalized(f"{CONNECTOR_INTRO} {MOVE_POLICY} {CONNECTOR_OAUTH}"),
            ]
        )
        guidance[mode] = guidance_facts(answer, conflict)
    observations(request.node, "QA-09-GUIDANCE", guidance)
