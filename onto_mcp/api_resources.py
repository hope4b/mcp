from __future__ import annotations

import contextvars
import functools
import hashlib
import inspect
import json
import re
import uuid
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from typing import Annotated, Any, Literal
from urllib.parse import quote

import requests
from fastmcp import FastMCP
from fastmcp.server.context import Context
from pydantic import Field
from typing_extensions import NotRequired, TypedDict

from .about_content import ABOUT_ONTO_FULL, ABOUT_ONTO_TOPICS
from .agent_contract import build_how_to_response
from .memory_artifact_contract import WRITE_MODE_BY_KIND
from .connector_guidance import CONNECTOR_GUIDANCE, DIAGRAM_MOVE_GUIDANCE
from .diagram_moves import (
    DiagramMoves,
    DiagramUUID,
    move_result,
    unknown_outcome as diagram_move_unknown_outcome,
    valid_arguments as valid_diagram_move_arguments,
)
from .http_auth import get_http_api_key
from .oauth import (
    READ_TOOLS,
    OAuthError,
    authorize_registered,
    current_authority,
    required_scopes,
    strict_json,
    tool_error,
)
from .realm_agent_admission import (
    RealmAgentAdmissionCandidateV1,
    RealmAgentAdmissionResponse,
    admit_realm_agent_result,
    outcome_unknown_error,
)
from .realm_agents import (
    CONSTITUTION_PATH,
    GovernancePreflightArtifactMissing,
    GovernancePreflightDependencyFailure,
    RealmAgentDependencyFailure,
    RealmAgentPathMissing,
    format_realm_agent_tool_timeout,
    get_realm_agent_result,
    list_realm_agents_result,
    preflight_realm_agent_governance_proposal_result,
)
from .realm_declaration import (
    RealmDeclarationError,
    RealmDeclarationSuccess,
    is_canonical_realm_id,
    resolve_realm_declaration,
)
from .realm_object_clone import (
    CloneObjectToRealmLookupResult,
    CloneObjectToRealmResult,
    CloneToolError,
    clone_object_to_realm_request,
    clone_tool_error,
    get_clone_object_to_realm_result_request,
)
from .relation_batch import (
    BatchCancellationBoundary,
    BatchInvocation,
    BatchResult,
    invocation_context as batch_invocation_context,
    request_batch,
    tool_error as batch_tool_error,
    valid_realm_id,
)
from .session_state_client import (
    SessionStateError,
    get_session_state,
    is_session_state_configured,
    merge_session_state,
)
from .settings import (
    IS_HTTP_TRANSPORT,
    ONTO_API_BASE,
    ONTO_API_KEY,
)
from .utils import safe_print

mcp = FastMCP(name="Onto MCP Server", instructions=CONNECTOR_GUIDANCE)


def _realm_declaration_tool_error(
    code: str,
    *,
    correlation_id: str | None = None,
    retryable: bool = False,
) -> Exception:
    from fastmcp.exceptions import ToolError

    error = RealmDeclarationError(
        code,
        correlation_id=correlation_id or str(uuid.uuid4()),
        retryable=retryable,
    )
    return ToolError(error.serialized())


class _AboutRealmInputBoundary:
    async def __call__(self, context, call_next):
        if (
            context.method == "tools/call"
            and getattr(context.message, "name", None) == "about_realm"
        ):
            arguments = getattr(context.message, "arguments", None)
            if (
                not isinstance(arguments, dict)
                or set(arguments) != {"realm_id"}
                or not is_canonical_realm_id(arguments.get("realm_id"))
            ):
                raise _realm_declaration_tool_error("invalid_request")
        return await call_next(context)


class _DiagramMoveInputBoundary:
    async def __call__(self, context, call_next):
        if (
            context.method == "tools/call"
            and getattr(context.message, "name", None) == "move_diagram_representations"
            and not valid_diagram_move_arguments(
                getattr(context.message, "arguments", None)
            )
        ):
            from fastmcp.exceptions import ToolError

            raise ToolError(
                '{"code":"INVALID_REQUEST","message":"Expected realm and diagram UUIDs '
                'and a nonempty batch of representation UUIDs with finite numeric coordinates."}'
            )
        return await call_next(context)


if hasattr(mcp, "add_middleware"):
    mcp.add_middleware(_AboutRealmInputBoundary())
    mcp.add_middleware(_DiagramMoveInputBoundary())
    mcp.add_middleware(BatchCancellationBoundary())


class _AgentMemoryTarget(TypedDict):
    target_kind: Literal["realm", "template", "entity", "diagram"]
    target_id: str
    role: Literal["primary", "related", "evidence", "handoff_target"]


_AgentMemoryText = Annotated[str, Field(min_length=1)]
_AgentMemoryTargets = Annotated[list[_AgentMemoryTarget], Field(min_length=1)]


class _MemoryArtifactTarget(TypedDict):
    target_kind: Annotated[
        Literal["realm", "template", "entity", "diagram"],
        Field(description="Onto target kind supported by the MemoryArtifact contract."),
    ]
    target_id: Annotated[str, Field(description="UUID of the target realm, template, entity, or diagram.")]
    role: NotRequired[
        Annotated[str, Field(default="primary", description="Target role; defaults to primary when omitted.")]
    ]


_MemoryArtifactTargets = Annotated[
    list[_MemoryArtifactTarget],
    Field(min_length=1, description="Non-empty array of structured MemoryArtifact target objects."),
]

_HTTP_MCP_TOOL_TIMEOUT_SECONDS = 60
_TOOL_OBSERVABILITY: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
    "tool_observability",
    default=None,
)


def _current_tool_name() -> str:
    observability = _TOOL_OBSERVABILITY.get()
    if observability and observability.get("tool_name"):
        return str(observability["tool_name"])
    for frame in inspect.stack()[2:8]:
        function_name = frame.function
        if function_name and not function_name.startswith("_"):
            return function_name
    return "unknown"


def _wrap_tool_with_timeout(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        authority = current_authority.get()
        observability = {
            "tool_name": fn.__name__,
            "correlation_id": str(uuid.uuid4()),
            "backend_request_sent": False,
            "backend_response_received": False,
        }

        if fn.__name__ == "create_relations_batch":
            observability["batch_state"] = (
                batch_invocation_context.get() or BatchInvocation()
            )

        def run_tool():
            token = _TOOL_OBSERVABILITY.set(observability)
            try:
                authorize_registered(fn.__name__)
                result = fn(*args, **kwargs)
                if authority and authority.failure:
                    raise authority.failure
                return result
            except OAuthError as exc:
                raise tool_error(exc) from None
            finally:
                _TOOL_OBSERVABILITY.reset(token)

        request_context = contextvars.copy_context()
        executor = ThreadPoolExecutor(max_workers=1)
        future = executor.submit(request_context.run, run_tool)
        try:
            return future.result(timeout=_HTTP_MCP_TOOL_TIMEOUT_SECONDS)
        except TimeoutError:
            if authority:
                authority.cancelled.set()
            if fn.__name__ == "move_diagram_representations":
                return diagram_move_unknown_outcome()
            if fn.__name__ == "create_relations_batch":
                observability["batch_state"].cancel()
                raise batch_tool_error()
            if fn.__name__ == "clone_object_to_realm":
                from fastmcp.exceptions import ToolError

                raise ToolError(
                    clone_tool_error(
                        "outcome_unknown",
                        str(observability["correlation_id"]),
                    ).serialized()
                )
            if fn.__name__ == "get_clone_object_to_realm_result":
                from fastmcp.exceptions import ToolError

                raise ToolError(
                    clone_tool_error(
                        "result_dependency_unavailable",
                        str(observability["correlation_id"]),
                    ).serialized()
                )
            if fn.__name__ == "admit_realm_agent":
                return outcome_unknown_error(str(observability["correlation_id"]))
            if fn.__name__ == "about_realm":
                raise _realm_declaration_tool_error(
                    "dependency_unavailable",
                    correlation_id=str(observability["correlation_id"]),
                    retryable=True,
                )
            if fn.__name__ in {
                "list_realm_agents",
                "get_realm_agent",
                "preflight_realm_agent_governance_proposal",
            }:
                observability["cancelled"] = True
                realm_id = kwargs.get("realm_id", args[0] if args else "")
                slug = kwargs.get("slug", args[1] if len(args) > 1 else "")
                proposal_artifact_id = kwargs.get(
                    "proposal_artifact_id",
                    args[1] if len(args) > 1 else "",
                )
                return format_realm_agent_tool_timeout(
                    fn.__name__,
                    str(realm_id or ""),
                    str(slug or ""),
                    str(observability.get("artifact_path") or CONSTITUTION_PATH),
                    str(proposal_artifact_id or ""),
                    str(
                        observability.get("dependency_operation")
                        or "read_accepted_constitution"
                    ),
                    (
                        str(observability["dependency_artifact_id"])
                        if observability.get("dependency_artifact_id")
                        else None
                    ),
                )
            return _format_mcp_timeout_error(
                tool_name=fn.__name__,
                timeout_ms=int(_HTTP_MCP_TOOL_TIMEOUT_SECONDS * 1000),
                backend_request_sent=bool(observability["backend_request_sent"]),
                backend_response_received=bool(observability["backend_response_received"]),
                correlation_id=str(observability["correlation_id"]),
            )
        finally:
            executor.shutdown(wait=False, cancel_futures=True)

    wrapper.__signature__ = inspect.signature(fn)
    return wrapper


_raw_mcp_tool = mcp.tool


def _mcp_tool_with_timeout(fn=None, *args, **kwargs):
    def decorator(inner_fn):
        name = kwargs.get("name") or inner_fn.__name__
        options = dict(kwargs)
        options.setdefault(
            "meta", {"onto:requiredScopes": required_scopes(name).split()}
        )
        options.setdefault(
            "annotations",
            {
                "readOnlyHint": name in READ_TOOLS,
                "destructiveHint": name not in READ_TOOLS,
            },
        )
        description = options.get("description") or inspect.getdoc(inner_fn) or ""
        if name == "move_diagram_representations":
            description += " " + DIAGRAM_MOVE_GUIDANCE
        elif name not in READ_TOOLS:
            description += " " + MUTATION_GUIDANCE
        options["description"] = description
        return _raw_mcp_tool(*args, **options)(_wrap_tool_with_timeout(inner_fn))

    return decorator if fn is None else decorator(fn)


MUTATION_GUIDANCE = (
    "Use the grounded, resolved realm and targets. Ordinary explicitly instructed editing needs no extra "
    "confirmation. Before deletion, clearing, or replacement losing prior content, explain the known action "
    "and targets, ask for additional conversational confirmation, and wait before invoking this tool. "
    "Cancellation stops invocation; material changes require fresh confirmation. Save/upsert defaults and "
    "helper replacement can lose prior content under existing semantics. MCP cannot prove human receipt "
    "or confirmation, or that a client followed these instructions."
)

mcp.tool = _mcp_tool_with_timeout
_raw_mcp_resource = mcp.resource


def _authorized_resource(uri, **options):
    options.setdefault("meta", {"onto:requiredScopes": required_scopes(uri).split()})

    def decorate(fn):
        @functools.wraps(fn)
        def guarded(*args, **kwargs):
            try:
                authorize_registered(uri)
                result = fn(*args, **kwargs)
                authority = current_authority.get()
                if authority and authority.failure:
                    raise authority.failure
                return result
            except OAuthError as exc:
                raise tool_error(exc) from None

        return _raw_mcp_resource(uri, **options)(guarded)

    return decorate


mcp.resource = _authorized_resource


def _onto_headers() -> dict[str, str]:
    if current_authority.get() is not None:
        # Exchange only at the final Core boundary, never for local guidance/helpers.
        return {"Content-Type": "application/json", "Accept": "application/json"}
    if IS_HTTP_TRANSPORT:
        api_key = get_http_api_key()
    else:
        api_key = ONTO_API_KEY

    if not api_key:
        if IS_HTTP_TRANSPORT:
            raise RuntimeError("No validated HTTP API key is available.")
        raise RuntimeError("ONTO_API_KEY is not configured.")

    return {
        "X-API-Key": api_key,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


class _AuthenticationUnavailableError(RuntimeError):
    """Secret-free marker for failure to resolve the transport credential."""


def _safe_transport_exception(exc: Exception) -> Exception:
    """Preserve transport classification without retaining request credentials."""

    exception_types = requests.exceptions
    for name, message in (
        ("ConnectTimeout", "Core connection timed out."),
        ("ReadTimeout", "Core response timed out."),
        ("Timeout", "Core request timed out."),
        ("ConnectionError", "Core connection failed."),
        ("InvalidURL", "Core request URL is invalid."),
        ("InvalidSchema", "Core request URL scheme is invalid."),
        ("MissingSchema", "Core request URL scheme is missing."),
        ("RequestException", "Core request failed."),
    ):
        exception_type = getattr(exception_types, name, None)
        if exception_type is not None and isinstance(exc, exception_type):
            return exception_type(message)
    return RuntimeError("Core request failed.")


def _request_with_canonical_auth(method: str, url: str, **kwargs):
    try:
        return _canonical_request_impl(method, url, **kwargs)
    except OAuthError as exc:
        authority = current_authority.get()
        if authority:
            authority.failure = exc
        raise


def _canonical_request_impl(method: str, url: str, **kwargs):
    """Send one Core request without narrowing the accepted credential bytes.

    ``requests`` rejects a header value that starts with SP or HTAB while the
    public raw-header contract intentionally accepts such a value when it is
    not whitespace-only.  Prepare the otherwise ordinary request first, then
    attach that already-validated credential so urllib3 writes its bytes after
    the normal header delimiter.  The common path remains ``requests.request``
    to preserve the established request seam.
    """

    authority = current_authority.get()
    if authority:
        from urllib.parse import urlsplit
        from .oauth import dependency_error

        destination, base = urlsplit(url), urlsplit(ONTO_API_BASE)
        if (
            (destination.scheme, destination.netloc) != (base.scheme, base.netloc)
            or destination.username
            or destination.password
        ):
            raise dependency_error()
        authority.service.authorize(authority)
        delegated, delegated_until = authority.service.exchange(authority)
        authority.delegated_tokens.append(delegated)
        # Exchange and storage waits cannot carry authorization past revocation/expiry.
        if authority.state_store is not None:
            authority.state_store.require(
                authority.session_id, authority.claims.connection_key
            )
        authority.service.authorize(authority)
        if authority.cancelled.is_set():
            raise OAuthError()
        supplied = kwargs.pop("headers", None) or {}
        headers = {
            k: v
            for k, v in supplied.items()
            if k.lower() not in {"x-api-key", "x-onto-api-key", "authorization"}
        }
        headers.update(
            {
                "Authorization": "Bearer " + delegated,
                "Content-Type": "application/json",
                "Accept": "application/json",
            }
        )
        kwargs["allow_redirects"] = False
        if authority.service.clock() >= delegated_until:
            raise dependency_error()
        try:
            return requests.request(method, url, headers=headers, **kwargs)
        except Exception as exc:
            safe = _safe_transport_exception(exc)
        raise safe

    supplied_headers = kwargs.pop("headers", None) or {}
    headers = {
        name: value
        for name, value in dict(supplied_headers).items()
        if name.lower() not in {"x-api-key", "x-onto-api-key", "authorization"}
    }
    try:
        headers.update(_onto_headers())
    except RuntimeError:
        # Keep authentication failures distinguishable from transport failures
        # without retaining a potentially secret-bearing exception chain.
        raise _AuthenticationUnavailableError(
            "Core authentication is unavailable."
        ) from None
    api_key = headers["X-API-Key"]
    transport_error: Exception | None = None
    try:
        if not api_key.startswith((" ", "\t")):
            return requests.request(method, url, headers=headers, **kwargs)

        send_options = {
            name: kwargs.pop(name)
            for name in (
                "stream",
                "timeout",
                "verify",
                "cert",
                "proxies",
                "allow_redirects",
            )
            if name in kwargs
        }
        request = requests.Request(
            method,
            url,
            headers={
                name: value for name, value in headers.items() if name != "X-API-Key"
            },
            **kwargs,
        )
        prepared = request.prepare()
        prepared.headers["X-API-Key"] = api_key
        with requests.Session() as session:
            environment = session.merge_environment_settings(
                prepared.url,
                proxies=send_options.pop("proxies", {}),
                stream=send_options.pop("stream", None),
                verify=send_options.pop("verify", None),
                cert=send_options.pop("cert", None),
            )
            environment.update(send_options)
            return session.send(prepared, **environment)
    except Exception as exc:
        transport_error = _safe_transport_exception(exc)

    # Raise outside the handler so the sanitized exception does not retain the
    # dependency exception through ``__context__`` or ``__cause__``.
    if transport_error is not None:
        raise transport_error
    raise RuntimeError("Core request failed.")


def _request_json(
    method: str,
    url: str,
    *,
    json_payload: dict[str, Any] | None = None,
    query_params: dict[str, Any] | None = None,
    timeout: int = 30,
) -> Any:
    tool_name = _current_tool_name()
    timeout_seconds = timeout
    observability = _TOOL_OBSERVABILITY.get()
    correlation_id = str(observability["correlation_id"]) if observability else str(uuid.uuid4())
    backend_request_sent = False
    backend_response_received = False
    try:
        backend_request_sent = True
        if observability is not None:
            observability["backend_request_sent"] = True
        response = _request_with_canonical_auth(
            method,
            url,
            json=json_payload,
            params=query_params,
            timeout=timeout_seconds,
        )
        backend_response_received = True
        if observability is not None:
            observability["backend_response_received"] = True
        response.raise_for_status()
    except OAuthError:
        raise
    except requests.exceptions.HTTPError as exc:
        status = exc.response.status_code
        raise RuntimeError(
            _format_onto_api_error(
                status,
                _credential_safe_text(
                    exc.response.text if exc.response is not None else ""
                ),
                tool_name=tool_name,
                correlation_id=correlation_id,
                backend_request_sent=backend_request_sent,
                backend_response_received=backend_response_received,
            )
        ) from None
    except Exception as exc:
        timeout_error_type = getattr(requests.exceptions, "Timeout", None)
        if timeout_error_type is not None and isinstance(exc, timeout_error_type):
            raise RuntimeError(
                _format_mcp_timeout_error(
                    tool_name=tool_name,
                    timeout_ms=timeout_seconds * 1000,
                    backend_request_sent=backend_request_sent,
                    backend_response_received=backend_response_received,
                    correlation_id=correlation_id,
                )
            ) from None
        # Dependency exception text is not a public contract and may contain
        # request headers, URLs, or other credential-bearing diagnostics.
        raise RuntimeError("Onto API request failed.") from None

    if not response.content:
        return {}

    try:
        return response.json()
    except ValueError:
        # Do not reflect a malformed dependency response into the MCP result.
        raise RuntimeError("Invalid JSON response from Onto API.") from None


def _credential_safe_text(text: str) -> str:
    """Remove the active credential from dependency-controlled error text."""

    safe = text
    for credential in _active_credentials():
        if credential:
            safe = safe.replace(credential, "[credential redacted]")
    return safe


def _active_credentials() -> tuple[str, ...]:
    credentials = [ONTO_API_KEY]
    authority = current_authority.get()
    if authority:
        credentials.extend(authority.service.credentials())
    if IS_HTTP_TRANSPORT:
        credentials.append(get_http_api_key() or "")
    return tuple(credential for credential in credentials if credential)


def _credential_safe_value(value: Any) -> Any:
    """Recursively redact credentials after dependency JSON decoding.

    Sanitizing the serialized response alone is insufficient because JSON can
    escape quotes, backslashes, and non-ASCII characters from a reflected
    credential. Parsed dependency-controlled keys and values must therefore be
    sanitized before they are serialized into an MCP-visible error.
    """

    if isinstance(value, str):
        safe = value
        for credential in _active_credentials():
            safe = safe.replace(credential, "[credential redacted]")
        return safe
    if isinstance(value, list):
        return [_credential_safe_value(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_credential_safe_value(item) for item in value)
    if isinstance(value, dict):
        return {
            _credential_safe_value(key): _credential_safe_value(item)
            for key, item in value.items()
        }
    return value


def _read_accepted_memory_artifact_data(realm_id: str, artifact_path: str) -> dict[str, Any]:
    """Read one accepted/current artifact while retaining closed failure classification."""
    observability = _TOOL_OBSERVABILITY.get()
    if observability is not None:
        observability["artifact_path"] = artifact_path
        if observability.get("cancelled"):
            raise RealmAgentDependencyFailure("timeout", artifact_path, None)

    try:
        if observability is not None:
            observability["backend_request_sent"] = True
        response = _request_with_canonical_auth(
            "POST",
            f"{ONTO_API_BASE}/realm/{realm_id}/agent-memory/artifact/path",
            json={"artifact_path": artifact_path},
            timeout=30,
        )
        if observability is not None:
            observability["backend_response_received"] = True
    except RuntimeError as exc:
        if isinstance(exc, _AuthenticationUnavailableError):
            raise RealmAgentDependencyFailure("authentication", artifact_path, None) from exc
        raise RealmAgentDependencyFailure("network", artifact_path, None) from exc
    except Exception as exc:
        timeout_type = getattr(requests.exceptions, "Timeout", None)
        if timeout_type is not None and isinstance(exc, timeout_type):
            raise RealmAgentDependencyFailure("timeout", artifact_path, None) from exc
        raise RealmAgentDependencyFailure("network", artifact_path, None) from exc

    status = int(getattr(response, "status_code", 0) or 0)
    if status == 404:
        raise RealmAgentPathMissing(artifact_path)
    if status == 401:
        raise RealmAgentDependencyFailure("authentication", artifact_path, status)
    if status == 403:
        raise RealmAgentDependencyFailure("authorization", artifact_path, status)
    if status >= 400:
        raise RealmAgentDependencyFailure("backend_error", artifact_path, status)

    try:
        data = response.json()
    except (TypeError, ValueError) as exc:
        raise RealmAgentDependencyFailure("invalid_response", artifact_path, status or None) from exc

    required_fields = {
        "artifact_id": str,
        "realm_id": str,
        "artifact_path": str,
        "status": str,
        "scope_kind": str,
        "scope_id": str,
        "body": str,
    }
    if not isinstance(data, dict) or any(
        not isinstance(data.get(field), expected_type) or not data.get(field)
        for field, expected_type in required_fields.items()
    ) or data.get("status") != "accepted":
        raise RealmAgentDependencyFailure("invalid_response", artifact_path, status or None)
    return data


def _read_preflight_artifact_by_id(
    realm_id: str,
    artifact_id: str,
    operation: str,
    *,
    artifact_path: str | None = None,
) -> dict[str, Any]:
    """Read one exact artifact without generic error text or response snippets."""
    observability = _TOOL_OBSERVABILITY.get()
    if observability is not None:
        observability["dependency_operation"] = operation
        observability["dependency_artifact_id"] = artifact_id
        observability["artifact_path"] = artifact_path
        if observability.get("cancelled"):
            raise GovernancePreflightDependencyFailure(
                "timeout",
                operation,
                artifact_path=artifact_path,
                artifact_id=artifact_id,
            )

    try:
        if observability is not None:
            observability["backend_request_sent"] = True
        response = _request_with_canonical_auth(
            "GET",
            f"{ONTO_API_BASE}/realm/{realm_id}/agent-memory/artifact/{artifact_id}",
            timeout=30,
        )
        if observability is not None:
            observability["backend_response_received"] = True
    except RuntimeError as exc:
        if isinstance(exc, _AuthenticationUnavailableError):
            raise GovernancePreflightDependencyFailure(
                "unauthenticated",
                operation,
                artifact_path=artifact_path,
                artifact_id=artifact_id,
            ) from exc
        raise GovernancePreflightDependencyFailure(
            "network",
            operation,
            artifact_path=artifact_path,
            artifact_id=artifact_id,
        ) from exc
    except Exception as exc:
        timeout_type = getattr(requests.exceptions, "Timeout", None)
        if timeout_type is not None and isinstance(exc, timeout_type):
            raise GovernancePreflightDependencyFailure(
                "timeout",
                operation,
                artifact_path=artifact_path,
                artifact_id=artifact_id,
            ) from exc
        raise GovernancePreflightDependencyFailure(
            "network",
            operation,
            artifact_path=artifact_path,
            artifact_id=artifact_id,
        ) from exc

    status = int(getattr(response, "status_code", 0) or 0)
    if status == 404:
        raise GovernancePreflightArtifactMissing(
            operation,
            artifact_path=artifact_path,
            artifact_id=artifact_id,
        )
    if status == 401:
        raise GovernancePreflightDependencyFailure(
            "unauthenticated",
            operation,
            artifact_path=artifact_path,
            artifact_id=artifact_id,
            http_status=status,
        )
    if status == 403:
        raise GovernancePreflightDependencyFailure(
            "forbidden",
            operation,
            artifact_path=artifact_path,
            artifact_id=artifact_id,
            http_status=status,
        )
    if status >= 400:
        raise GovernancePreflightDependencyFailure(
            "backend_error",
            operation,
            artifact_path=artifact_path,
            artifact_id=artifact_id,
            http_status=status,
        )
    try:
        data = response.json()
    except (TypeError, ValueError) as exc:
        raise GovernancePreflightDependencyFailure(
            "invalid_response",
            operation,
            artifact_path=artifact_path,
            artifact_id=artifact_id,
            http_status=status or None,
        ) from exc
    if not isinstance(data, dict):
        raise GovernancePreflightDependencyFailure(
            "invalid_response",
            operation,
            artifact_path=artifact_path,
            artifact_id=artifact_id,
            http_status=status or None,
        )
    return data


def _read_preflight_accepted_artifact(
    realm_id: str,
    artifact_path: str,
) -> dict[str, Any]:
    operation = (
        "read_accepted_constitution"
        if artifact_path == "realm/agents/constitution"
        else (
            "read_accepted_registry"
            if artifact_path == "realm/agents/registry"
            else "read_accepted_charter"
        )
    )
    observability = _TOOL_OBSERVABILITY.get()
    if observability is not None:
        observability["dependency_operation"] = operation
        observability["dependency_artifact_id"] = None
        observability["artifact_path"] = artifact_path
        if observability.get("cancelled"):
            raise GovernancePreflightDependencyFailure(
                "timeout",
                operation,
                artifact_path=artifact_path,
            )

    try:
        if observability is not None:
            observability["backend_request_sent"] = True
        response = _request_with_canonical_auth(
            "POST",
            f"{ONTO_API_BASE}/realm/{realm_id}/agent-memory/artifact/path",
            json={"artifact_path": artifact_path},
            timeout=30,
        )
        if observability is not None:
            observability["backend_response_received"] = True
    except RuntimeError as exc:
        if isinstance(exc, _AuthenticationUnavailableError):
            raise GovernancePreflightDependencyFailure(
                "unauthenticated",
                operation,
                artifact_path=artifact_path,
            ) from exc
        raise GovernancePreflightDependencyFailure(
            "network",
            operation,
            artifact_path=artifact_path,
        ) from exc
    except Exception as exc:
        timeout_type = getattr(requests.exceptions, "Timeout", None)
        if timeout_type is not None and isinstance(exc, timeout_type):
            raise GovernancePreflightDependencyFailure(
                "timeout",
                operation,
                artifact_path=artifact_path,
            ) from exc
        raise GovernancePreflightDependencyFailure(
            "network",
            operation,
            artifact_path=artifact_path,
        ) from exc

    status = int(getattr(response, "status_code", 0) or 0)
    if status == 404:
        raise GovernancePreflightArtifactMissing(
            operation,
            artifact_path=artifact_path,
        )
    if status == 401:
        raise GovernancePreflightDependencyFailure(
            "unauthenticated",
            operation,
            artifact_path=artifact_path,
            http_status=status,
        )
    if status == 403:
        raise GovernancePreflightDependencyFailure(
            "forbidden",
            operation,
            artifact_path=artifact_path,
            http_status=status,
        )
    if status >= 400:
        raise GovernancePreflightDependencyFailure(
            "backend_error",
            operation,
            artifact_path=artifact_path,
            http_status=status,
        )
    try:
        data = response.json()
    except (TypeError, ValueError) as exc:
        raise GovernancePreflightDependencyFailure(
            "invalid_response",
            operation,
            artifact_path=artifact_path,
            http_status=status or None,
        ) from exc
    if not isinstance(data, dict):
        raise GovernancePreflightDependencyFailure(
            "invalid_response",
            operation,
            artifact_path=artifact_path,
            http_status=status or None,
        )
    return data


def _format_onto_api_error(
    status: int,
    text: str,
    *,
    tool_name: str,
    correlation_id: str,
    backend_request_sent: bool,
    backend_response_received: bool,
) -> str:
    payload = _credential_safe_value(_parse_json_object(text))
    if payload.get("code") == "UNKNOWN_AGENT_PRINCIPAL" and not (
        status == 409 and tool_name == "change_agent_memory_record_status"
    ):
        error = {
            "type": "validation_error",
            "tool_name": tool_name,
            "http_status": status,
            "code": payload.get("code"),
            "field": payload.get("field"),
            "value": payload.get("value"),
            "message": payload.get("message"),
            "backend_request_sent": backend_request_sent,
            "backend_response_received": backend_response_received,
            "correlation_id": correlation_id,
        }
        return "Onto API validation error: " + json.dumps(error, ensure_ascii=False, sort_keys=True)

    # Arbitrary Core response text is dependency-controlled and can reflect
    # request credentials. Keep the public failure bounded and non-reflective.
    return f"Onto API error {status}."


def _parse_json_object(text: str) -> dict[str, Any]:
    if not text:
        return {}
    try:
        data = json.loads(text)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _format_mcp_timeout_error(
    *,
    tool_name: str,
    timeout_ms: int,
    backend_request_sent: bool,
    backend_response_received: bool,
    correlation_id: str,
) -> str:
    payload = {
        "type": "timeout",
        "tool_name": tool_name,
        "timeout_ms": timeout_ms,
        "backend_request_sent": backend_request_sent,
        "backend_response_received": backend_response_received,
        "correlation_id": correlation_id,
    }
    return "MCP tool timeout: " + json.dumps(payload, ensure_ascii=False, sort_keys=True)


def _get_current_user_data() -> dict[str, Any]:
    data = _request_json("GET", f"{ONTO_API_BASE}/user/v2/current", timeout=10)
    if not isinstance(data, dict):
        raise RuntimeError(f"Unexpected user payload type: {type(data)}")
    return data


def _get_user_spaces_data() -> list[dict]:
    try:
        data = _get_current_user_data()
    except RuntimeError as exc:
        return [{"error": str(exc)}]

    roles = data.get("userRealmsRoles", [])
    if not isinstance(roles, list):
        return [{"error": "Unexpected Onto API response: userRealmsRoles is not a list."}]

    return [
        {"id": role.get("realmId", "N/A"), "name": role.get("realmName", "N/A")}
        for role in roles
        if isinstance(role, dict)
    ]


def _resolve_realm_id(realm_id: str | None) -> str:
    if realm_id and realm_id.strip():
        return realm_id.strip()

    spaces = _get_user_spaces_data()
    if not spaces or "error" in spaces[0]:
        raise RuntimeError("Failed to resolve a default realm from the configured API key.")
    return str(spaces[0]["id"])


def _format_status_response(action: str, data: Any) -> str:
    if isinstance(data, dict):
        message = data.get("message")
        status = data.get("status")
        lines = [action]
        if status:
            lines.append(f"Status: {status}")
        if message:
            lines.append(f"Message: {message}")
        return "\n".join(lines)
    return action


def _format_template_summary(
    prefix: str,
    template: dict[str, Any],
    fallback_name: str = "",
) -> str:
    template_id = _extract_uuid_from_message(template.get("message"))
    if template_id == "N/A":
        template_id = template.get("uuid") or template.get("id") or "N/A"
    template_name = template.get("name") or fallback_name or "N/A"
    result = [
        prefix,
        f"ID: {template_id}",
        f"Name: {template_name}",
    ]
    comment = template.get("comment")
    if comment:
        result.append(f"Comment: {comment}")
    return "\n".join(result)


def _extract_uuid_from_message(message: Any) -> str:
    if not isinstance(message, str):
        return "N/A"
    match = re.search(
        r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b",
        message,
    )
    if not match:
        return "N/A"
    return match.group(0)


def _build_entity_payload(
    *,
    name: str,
    comment: str = "",
    entity_id: str = "",
    meta_entity_id: str = "",
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "name": name.strip(),
        "comment": comment or "",
    }
    if entity_id.strip():
        payload["id"] = entity_id.strip()
    if meta_entity_id.strip():
        payload["metaEntityId"] = meta_entity_id.strip()
    return payload


def _format_entity_summary(prefix: str, entity: dict[str, Any], fallback_name: str = "") -> str:
    entity_id = _extract_uuid_from_message(entity.get("message"))
    if entity_id == "N/A":
        entity_id = entity.get("uuid") or entity.get("id") or "N/A"
    entity_name = entity.get("name") or fallback_name or "N/A"
    result = [
        prefix,
        f"ID: {entity_id}",
        f"Name: {entity_name}",
    ]
    comment = entity.get("comment")
    if comment:
        result.append(f"Comment: {comment}")

    meta_entity = entity.get("metaEntity") or {}
    if isinstance(meta_entity, dict) and (meta_entity.get("name") or meta_entity.get("id") or meta_entity.get("uuid")):
        result.append(
            "Template: "
            f"{meta_entity.get('name', 'N/A')} "
            f"({meta_entity.get('id', meta_entity.get('uuid', 'N/A'))})"
        )
    return "\n".join(result)


def _format_related_entities(related_entities: list[Any]) -> list[str]:
    lines = [f"Related entities: {len(related_entities)}"]
    for index, relation in enumerate(related_entities, start=1):
        if not isinstance(relation, dict):
            lines.append(f"{index}. Unexpected related entity format: {type(relation)}")
            continue

        entity = relation.get("entity")
        if not isinstance(entity, dict):
            lines.append(f"{index}. Missing related entity payload")
            continue

        entity_id = entity.get("uuid") or entity.get("id") or "N/A"
        entity_name = entity.get("name") or "N/A"
        details = []

        relation_name = relation.get("relationName") or relation.get("relation_name")
        if relation_name:
            details.append(f"relation={relation_name}")

        direction = relation.get("direction")
        if direction:
            details.append(f"direction={direction}")

        incoming_role = relation.get("incomingRole") or relation.get("incoming_role")
        if incoming_role:
            details.append(f"incomingRole={incoming_role}")

        outgoing_role = relation.get("outgoingRole") or relation.get("outgoing_role")
        if outgoing_role:
            details.append(f"outgoingRole={outgoing_role}")

        meta_entity = entity.get("metaEntity")
        if isinstance(meta_entity, dict):
            meta_name = meta_entity.get("name")
            meta_id = meta_entity.get("uuid") or meta_entity.get("id")
            if meta_name or meta_id:
                details.append(f"template={meta_name or 'N/A'} ({meta_id or 'N/A'})")

        suffix = f" [{'; '.join(details)}]" if details else ""
        lines.append(f"{index}. {entity_name} ({entity_id}){suffix}")
    return lines


def _normalize_field_filters(field_filters: list[dict[str, Any]]) -> list[dict[str, str]]:
    if not isinstance(field_filters, list) or not field_filters:
        raise RuntimeError("Parameter 'field_filters' must be a non-empty list.")

    normalized_filters: list[dict[str, str]] = []
    for index, field_filter in enumerate(field_filters, 1):
        if not isinstance(field_filter, dict):
            raise RuntimeError(f"Field filter #{index} must be an object.")

        field_id = str(field_filter.get("field_id") or field_filter.get("uuid") or "").strip()
        if not field_id:
            raise RuntimeError(f"Field filter #{index} is missing required 'field_id'.")
        if "value" not in field_filter:
            raise RuntimeError(f"Field filter #{index} is missing required 'value'.")

        value = str(field_filter.get("value")).strip()
        if not value:
            raise RuntimeError(f"Field filter #{index} field 'value' must be non-empty.")
        normalized_filters.append({"uuid": field_id, "value": value})
    return normalized_filters


def _format_entity_field_values(fields: Any) -> list[str]:
    if isinstance(fields, dict):
        field_items = list(fields.values())
    elif isinstance(fields, list):
        field_items = fields
    else:
        return []

    lines = [f"Fields: {len(field_items)}"]
    for index, field in enumerate(field_items, 1):
        if not isinstance(field, dict):
            lines.append(f"{index}. {field}")
            continue

        field_id = field.get("id") or field.get("uuid") or "N/A"
        meta_field_id = field.get("metaFieldId") or field.get("meta_field_id") or "N/A"
        field_value = field.get("value")
        field_type = field.get("type", field.get("fieldTypeName", "N/A"))
        if isinstance(field_type, dict):
            field_type = field_type.get("class") or field_type.get("name") or field_type.get("code") or field_type

        lines.append(f"{index}. {field.get('name', 'N/A')}")
        lines.append(f"   ID: {field_id}")
        lines.append(f"   Meta field ID: {meta_field_id}")
        lines.append(f"   Value: {field_value}")
        lines.append(f"   Type: {field_type}")
    return lines


def _format_entities_with_field_values(prefix: str, realm_id: str, entities: list[dict[str, Any]]) -> str:
    if not entities:
        return f"No entities found in realm {realm_id}."

    lines = [f"{prefix} {len(entities)} entit{'y' if len(entities) == 1 else 'ies'} in realm {realm_id}:", ""]
    for index, entity in enumerate(entities[:50], 1):
        lines.append(f"{index}. {entity.get('name', 'N/A')}")
        lines.append(f"   UUID: {entity.get('id', entity.get('uuid', 'N/A'))}")
        meta_entity = entity.get("metaEntity") or {}
        if isinstance(meta_entity, dict) and meta_entity.get("name"):
            lines.append(
                f"   Template: {meta_entity.get('name')} ({meta_entity.get('id', meta_entity.get('uuid', 'N/A'))})"
            )
        comment = entity.get("comment")
        if comment:
            display_comment = comment[:100] + "..." if len(comment) > 100 else comment
            lines.append(f"   Comment: {display_comment}")

        field_lines = _format_entity_field_values(entity.get("fields"))
        for field_line in field_lines:
            lines.append(f"   {field_line}" if field_line.startswith("Fields:") else f"      {field_line}")
        lines.append("")

    if len(entities) > 50:
        lines.append(f"... and {len(entities) - 50} more entities.")
    return "\n".join(lines)


def _unwrap_search_response(data: Any) -> Any:
    if isinstance(data, dict) and "result" in data:
        return data["result"]
    return data


def _extract_entities_from_search_response(data: Any) -> list[dict[str, Any]]:
    data = _unwrap_search_response(data)
    if isinstance(data, dict) and isinstance(data.get("items"), list):
        data = data["items"]

    if not isinstance(data, list):
        raise RuntimeError(f"Expected list response, got: {type(data)}")

    entities: list[dict[str, Any]] = []
    for item in data:
        if isinstance(item, dict) and isinstance(item.get("entities"), list):
            entities.extend([entity for entity in item["entities"] if isinstance(entity, dict)])
        elif isinstance(item, dict):
            entities.append(item)
    return entities


def _extract_entity_search_page_metadata(data: Any) -> dict[str, Any]:
    data = _unwrap_search_response(data)
    if not isinstance(data, dict):
        return {}
    if not isinstance(data.get("items"), list):
        return {}
    return {
        key: data[key]
        for key in ("total", "first", "offset")
        if isinstance(data.get(key), int)
    }


def _format_entities_summary(
    prefix: str,
    realm_id: str,
    entities: list[dict[str, Any]],
    page_metadata: dict[str, Any] | None = None,
) -> str:
    if not entities:
        if page_metadata:
            total = page_metadata.get("total")
            return f"No entities found in realm {realm_id}. Total: {total if total is not None else 0}."
        return f"No entities found in realm {realm_id}."

    header = f"{prefix} {len(entities)} entities in realm {realm_id}:"
    if page_metadata:
        metadata_parts = [
            f"{key}: {page_metadata[key]}"
            for key in ("total", "first", "offset")
            if key in page_metadata
        ]
        if metadata_parts:
            header = f"{header[:-1]} ({', '.join(metadata_parts)}):"

    result_lines = [header, ""]
    for index, entity in enumerate(entities[:50], 1):
        result_lines.append(f"{index}. {entity.get('name', 'N/A')}")
        result_lines.append(f"   UUID: {entity.get('id', entity.get('uuid', 'N/A'))}")
        meta_entity = entity.get("metaEntity") or {}
        if isinstance(meta_entity, dict) and meta_entity.get("name"):
            result_lines.append(
                f"   Template: {meta_entity.get('name')} ({meta_entity.get('id', meta_entity.get('uuid', 'N/A'))})"
            )
        comment = entity.get("comment")
        if comment:
            display_comment = comment[:100] + "..." if len(comment) > 100 else comment
            result_lines.append(f"   Comment: {display_comment}")
        result_lines.append("")

    if len(entities) > 50:
        result_lines.append(f"... and {len(entities) - 50} more entities.")
    return "\n".join(result_lines)


def _unwrap_result_dict(data: Any) -> Any:
    if isinstance(data, dict) and isinstance(data.get("result"), dict):
        return data["result"]
    return data


def _project_entity_provenance(data: Any) -> dict[str, Any]:
    from fastmcp.exceptions import ToolError

    invalid_response = "Onto API returned an invalid provenance response."
    if not isinstance(data, dict) or not isinstance(data.get("result"), dict):
        raise ToolError(invalid_response)
    provenance = data["result"].get("provenance")
    if not isinstance(provenance, dict) or "source" not in provenance or "directCopies" not in provenance:
        raise ToolError(invalid_response)

    def project_record(record: Any) -> dict[str, str]:
        required_fields = ("objectId", "objectName", "realmId", "realmName")
        if not isinstance(record, dict) or any(field not in record for field in required_fields):
            raise ToolError(invalid_response)
        object_id = record["objectId"]
        object_name = record["objectName"]
        realm_id = record["realmId"]
        realm_name = record["realmName"]
        if not all(isinstance(value, str) for value in (object_id, object_name, realm_id, realm_name)):
            raise ToolError(invalid_response)
        try:
            uuid.UUID(object_id)
            uuid.UUID(realm_id)
        except (ValueError, AttributeError, TypeError):
            raise ToolError(invalid_response) from None
        return {
            "objectId": object_id,
            "objectName": object_name,
            "realmId": realm_id,
            "realmName": realm_name,
        }

    source = provenance["source"]
    direct_copies = provenance["directCopies"]
    if source is not None and not isinstance(source, dict):
        raise ToolError(invalid_response)
    if not isinstance(direct_copies, list):
        raise ToolError(invalid_response)
    return {
        "source": None if source is None else project_record(source),
        "directCopies": [project_record(record) for record in direct_copies],
    }


def _build_entity_relation_payload(
    *,
    start_entity_id: str,
    end_entity_id: str,
    relation_type_name: str,
    start_role: str = "",
    end_role: str = "",
    additional_properties: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "startRelatedEntity": {"id": start_entity_id.strip(), "role": start_role or ""},
        "endRelatedEntity": {"id": end_entity_id.strip(), "role": end_role or ""},
        "type": relation_type_name.strip(),
    }
    if additional_properties:
        payload["additionalProperties"] = additional_properties
    return payload


def _build_meta_relation_payload(
    *,
    start_meta_id: str,
    end_meta_id: str,
    relation_type_name: str,
    start_min: int = 0,
    start_max: int = 1,
    end_min: int = 0,
    end_max: int = 1,
    equal: bool = False,
) -> dict[str, Any]:
    return {
        "startMeta": {"id": start_meta_id.strip(), "min": start_min, "max": start_max},
        "endMeta": {"id": end_meta_id.strip(), "min": end_min, "max": end_max},
        "type": {"name": relation_type_name.strip(), "equal": equal},
    }


def _normalize_relation_template_meta_ids(meta_ids: list[str] | None) -> list[str]:
    if meta_ids is None:
        return []
    if not isinstance(meta_ids, list):
        raise RuntimeError("Parameter 'meta_ids' must be a list of 1 or 2 non-empty IDs.")

    normalized_ids = [str(meta_id).strip() for meta_id in meta_ids if str(meta_id).strip()]
    if len(normalized_ids) != len(meta_ids):
        raise RuntimeError("Parameter 'meta_ids' must contain only non-empty IDs.")
    if len(normalized_ids) not in {1, 2}:
        raise RuntimeError("Parameter 'meta_ids' must contain exactly 1 or 2 IDs.")
    return normalized_ids


def _extract_relation_template_name(relation_template: dict[str, Any]) -> str:
    relation_type = relation_template.get("type")
    if isinstance(relation_type, dict) and relation_type.get("name"):
        return str(relation_type["name"])
    if isinstance(relation_type, str) and relation_type.strip():
        return relation_type.strip()

    relation_name = relation_template.get("name")
    if isinstance(relation_name, str) and relation_name.strip():
        return relation_name.strip()

    relation_type_name = relation_template.get("relationTypeName")
    if isinstance(relation_type_name, str) and relation_type_name.strip():
        return relation_type_name.strip()

    return "N/A"


def _extract_relation_template_meta_participants(relation_template: dict[str, Any]) -> list[str]:
    participants: list[str] = []

    def add_participant(value: Any) -> None:
        if not value:
            return
        participant_id = str(value).strip()
        if participant_id and participant_id not in participants:
            participants.append(participant_id)

    for key in ("metaIds", "meta_ids"):
        raw_ids = relation_template.get(key)
        if isinstance(raw_ids, list):
            for raw_id in raw_ids:
                add_participant(raw_id)

    for key in ("startMeta", "endMeta", "start_meta", "end_meta"):
        raw_meta = relation_template.get(key)
        if isinstance(raw_meta, dict):
            add_participant(raw_meta.get("id") or raw_meta.get("uuid"))

    for key in ("startMetaId", "endMetaId", "start_meta_id", "end_meta_id"):
        add_participant(relation_template.get(key))

    return participants


def _save_template_impl(realm_id: str, name: str, comment: str = "", template_id: str = "") -> str:
    if not realm_id or not realm_id.strip():
        return "Parameter 'realm_id' is required and cannot be empty."
    if not name or not name.strip():
        return "Parameter 'name' is required and cannot be empty."

    payload = {
        "id": template_id.strip() or str(uuid.uuid4()),
        "name": name.strip(),
        "comment": comment or "",
    }
    try:
        saved = _request_json(
            "POST",
            f"{ONTO_API_BASE}/realm/{realm_id}/meta",
            json_payload=payload,
            timeout=30,
        )
    except RuntimeError as exc:
        return str(exc)

    if not isinstance(saved, dict):
        return f"Template saved, but response format is unexpected: {type(saved)}"

    action = "Template updated successfully." if template_id.strip() else "Template created successfully."
    return _format_template_summary(
        action,
        saved,
        fallback_name=name.strip(),
    )


def _save_entities_batch_impl(realm_id: str, entities: list[dict]) -> str:
    if not realm_id or not realm_id.strip():
        return "Parameter 'realm_id' is required and cannot be empty."
    if not entities or not isinstance(entities, list):
        return "Parameter 'entities' must be a non-empty list."

    for index, entity in enumerate(entities, 1):
        if not isinstance(entity, dict):
            return f"Entity #{index} is not a dict."
        if not entity.get("name") or not str(entity["name"]).strip():
            return f"Entity #{index} is missing required 'name'."
        if entity.get("meta_entity_id") is not None and entity.get("metaEntityId") is not None:
            snake = str(entity.get("meta_entity_id", "")).strip()
            camel = str(entity.get("metaEntityId", "")).strip()
            if snake != camel:
                return (
                    f"Entity #{index} provides both 'meta_entity_id' and 'metaEntityId' "
                    "with different values."
                )

    payload_entities = [
        _build_entity_payload(
            name=str(entity["name"]).strip(),
            comment=str(entity.get("comment", "")),
            entity_id="" if entity.get("id") is None else str(entity.get("id", "")).strip(),
            meta_entity_id=(
                ""
                if entity.get("meta_entity_id") is None and entity.get("metaEntityId") is None
                else str(
                    entity.get("meta_entity_id")
                    if entity.get("meta_entity_id") is not None
                    else entity.get("metaEntityId", "")
                ).strip()
            ),
        )
        for entity in entities
    ]

    try:
        data = _request_json(
            "POST",
            f"{ONTO_API_BASE}/realm/{realm_id}/entity/batch",
            json_payload={"entities": payload_entities},
            timeout=60,
        )
    except RuntimeError as exc:
        return str(exc)

    saved = data.get("createdEntities", []) if isinstance(data, dict) else []
    result_lines = [f"Successfully saved {len(saved)} entities in realm {realm_id}.", ""]
    for index, entity in enumerate(saved, 1):
        if not isinstance(entity, dict):
            result_lines.append(f"{index}. {entity}")
            result_lines.append("")
            continue
        result_lines.append(f"{index}. {entity.get('name', 'N/A')}")
        result_lines.append(f"   UUID: {entity.get('uuid', entity.get('id', 'N/A'))}")
        comment = entity.get("comment")
        if comment:
            result_lines.append(f"   Comment: {comment}")
        meta = entity.get("metaEntity") or {}
        if isinstance(meta, dict) and meta.get("name"):
            result_lines.append(
                f"   Template: {meta.get('name')} ({meta.get('uuid', meta.get('id', 'N/A'))})"
            )
        result_lines.append("")
    return "\n".join(result_lines)


def _build_entity_fields_payload(fields: list[dict[str, Any]]) -> list[dict[str, Any]]:
    normalized_fields: list[dict[str, Any]] = []
    for index, field in enumerate(fields, 1):
        if not isinstance(field, dict):
            raise RuntimeError(f"Field #{index} is not a dict.")
        if not field.get("name") or not str(field["name"]).strip():
            raise RuntimeError(f"Field #{index} is missing required 'name'.")
        field_type_name = "" if field.get("fieldTypeName") is None else str(field.get("fieldTypeName", "")).strip()
        if field_type_name and field_type_name != "T_STRING":
            raise RuntimeError(
                f"Field #{index} has unsupported 'fieldTypeName'. "
                "The confirmed Onto contract currently accepts only 'T_STRING' for entity fields."
            )

        payload_field: dict[str, Any] = {
            "id": str(field.get("id", "")).strip() or str(uuid.uuid4()),
            "name": str(field["name"]).strip(),
            "value": "" if field.get("value") is None else str(field.get("value", "")),
            "comment": "" if field.get("comment") is None else str(field.get("comment", "")),
            "fieldTypeName": "T_STRING",
        }
        if field.get("metaFieldUuid"):
            payload_field["metaFieldUuid"] = str(field["metaFieldUuid"]).strip()
        normalized_fields.append(payload_field)
    return normalized_fields


def _build_template_fields_payload(fields: list[dict[str, Any]]) -> list[dict[str, Any]]:
    normalized_fields: list[dict[str, Any]] = []
    for index, field in enumerate(fields, 1):
        if not isinstance(field, dict):
            raise RuntimeError(f"Field #{index} is not a dict.")
        if not field.get("name") or not str(field["name"]).strip():
            raise RuntimeError(f"Field #{index} is missing required 'name'.")
        field_type_name = "" if field.get("fieldTypeName") is None else str(field.get("fieldTypeName", "")).strip()
        if field_type_name and field_type_name != "T_STRING":
            raise RuntimeError(
                f"Field #{index} has unsupported 'fieldTypeName'. "
                "The confirmed Onto contract currently accepts only 'T_STRING' for template fields."
            )

        payload_field: dict[str, Any] = {
            "uuid": str(field.get("uuid", "")).strip() or str(uuid.uuid4()),
            "name": str(field["name"]).strip(),
            "fieldTypeName": "T_STRING",
            "comment": "" if field.get("comment") is None else str(field.get("comment", "")),
            "usableAsReference": bool(field.get("usableAsReference", False)),
        }
        normalized_fields.append(payload_field)
    return normalized_fields


def _normalize_non_empty_ids(values: list[str], label: str) -> list[str]:
    if not values or not isinstance(values, list):
        raise RuntimeError(f"Parameter '{label}' must be a non-empty list.")

    normalized: list[str] = []
    for index, value in enumerate(values, 1):
        text = "" if value is None else str(value).strip()
        if not text:
            raise RuntimeError(f"Parameter '{label}' contains an empty item at index {index}.")
        normalized.append(text)
    return normalized


_RELATION_SEARCH_PREDICATE_KEYS = {
    "relation_type_names": "relationTypeNames",
    "related_meta_ids": "relatedMetaIds",
    "related_entity_ids": "relatedEntityIds",
}

_RELATION_SEARCH_FORBIDDEN_KEYS = {"direction", "operator", "and", "or", "predicates"}
_RELATION_SEARCH_MAX_SEARCHED_META_IDS = 20
_RELATION_SEARCH_MAX_PREDICATES = 10
_RELATION_SEARCH_MAX_SELECTOR_VALUES = 20
_RELATION_SEARCH_MAX_OFFSET = 500
_RELATION_SEARCH_SORT_FIELDS = {"name", "uuid"}
_RELATION_SEARCH_SORT_DIRECTIONS = {"asc", "desc"}


def _normalize_relation_search_predicates(predicates: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    if predicates is None:
        return []
    if not isinstance(predicates, list):
        raise RuntimeError("Parameter 'predicates' must be a flat array.")
    if len(predicates) > _RELATION_SEARCH_MAX_PREDICATES:
        raise RuntimeError(f"Parameter 'predicates' must contain at most {_RELATION_SEARCH_MAX_PREDICATES} items.")

    normalized_predicates: list[dict[str, Any]] = []
    for index, predicate in enumerate(predicates, 1):
        if not isinstance(predicate, dict):
            raise RuntimeError(f"Predicate #{index} must be an object.")

        unknown_keys = set(predicate) - set(_RELATION_SEARCH_PREDICATE_KEYS)
        forbidden_keys = unknown_keys & _RELATION_SEARCH_FORBIDDEN_KEYS
        if forbidden_keys:
            names = ", ".join(sorted(forbidden_keys))
            raise RuntimeError(f"Predicate #{index} contains unsupported structural key(s): {names}.")
        if unknown_keys:
            names = ", ".join(sorted(unknown_keys))
            raise RuntimeError(f"Predicate #{index} contains unsupported field(s): {names}.")

        normalized_predicate: dict[str, Any] = {}
        for public_key, backend_key in _RELATION_SEARCH_PREDICATE_KEYS.items():
            if public_key not in predicate:
                continue
            value = predicate[public_key]
            if not isinstance(value, list):
                raise RuntimeError(f"Predicate #{index} field '{public_key}' must be a list of non-empty strings.")
            normalized_values = [str(item).strip() for item in value if str(item).strip()]
            if len(normalized_values) != len(value):
                raise RuntimeError(f"Predicate #{index} field '{public_key}' must contain only non-empty values.")
            if not normalized_values:
                raise RuntimeError(f"Predicate #{index} field '{public_key}' must contain at least one non-empty value.")
            if len(normalized_values) > _RELATION_SEARCH_MAX_SELECTOR_VALUES:
                raise RuntimeError(
                    f"Predicate #{index} field '{public_key}' must contain at most "
                    f"{_RELATION_SEARCH_MAX_SELECTOR_VALUES} values."
                )
            normalized_predicate[backend_key] = normalized_values

        if not normalized_predicate:
            raise RuntimeError(f"Predicate #{index} must contain at least one supported selector field.")

        normalized_predicates.append(normalized_predicate)

    return normalized_predicates


def _normalize_relation_search_sort(sort: list[dict[str, Any]] | None) -> list[dict[str, str]]:
    if sort is None:
        return []
    if not isinstance(sort, list):
        raise RuntimeError("Parameter 'sort' must be a list.")

    normalized_sort: list[dict[str, str]] = []
    for index, sort_item in enumerate(sort, 1):
        if not isinstance(sort_item, dict):
            raise RuntimeError(f"Sort item #{index} must be an object.")

        unknown_keys = set(sort_item) - {"field", "direction"}
        if unknown_keys:
            names = ", ".join(sorted(unknown_keys))
            raise RuntimeError(f"Sort item #{index} contains unsupported field(s): {names}.")

        field = str(sort_item.get("field", "")).strip()
        direction = str(sort_item.get("direction", "asc")).strip().lower()
        if field not in _RELATION_SEARCH_SORT_FIELDS:
            raise RuntimeError(f"Sort item #{index} has unsupported field '{field}'.")
        if direction not in _RELATION_SEARCH_SORT_DIRECTIONS:
            raise RuntimeError(f"Sort item #{index} has unsupported direction '{direction}'.")

        normalized_sort.append({"field": field, "direction": direction})

    return normalized_sort


def _format_template_fields_summary(template_id: str, fields_data: Any) -> str:
    if not isinstance(fields_data, list):
        return f"Saved template fields for template {template_id}."

    lines = [f"Saved {len(fields_data)} field(s) for template {template_id}.", ""]
    for index, field in enumerate(fields_data, 1):
        if not isinstance(field, dict):
            lines.append(f"{index}. {field}")
            lines.append("")
            continue
        lines.append(f"{index}. {field.get('name', 'N/A')}")
        lines.append(f"   ID: {field.get('id', field.get('uuid', 'N/A'))}")
        lines.append(f"   Type: {field.get('type', field.get('fieldTypeName', 'N/A'))}")
        comment = field.get("comment")
        if comment:
            lines.append(f"   Comment: {comment}")
        abilities = field.get("abilities")
        if isinstance(abilities, list):
            lines.append(f"   Abilities: {', '.join(str(item) for item in abilities) if abilities else 'none'}")
        lines.append("")
    return "\n".join(lines)


def _format_template_field_details(fields: list[Any]) -> list[str]:
    lines = [f"Fields: {len(fields)}"]
    for index, field in enumerate(fields, 1):
        if not isinstance(field, dict):
            lines.append(f"{index}. {field}")
            continue

        field_id = field.get("id") or field.get("uuid") or "N/A"
        field_type = field.get("type", field.get("fieldTypeName", "N/A"))
        if isinstance(field_type, dict):
            field_type = field_type.get("name") or field_type.get("id") or json.dumps(field_type, ensure_ascii=False)

        lines.append(f"{index}. {field.get('name', 'N/A')}")
        lines.append(f"   ID: {field_id}")
        lines.append(f"   Type: {field_type}")

        comment = field.get("comment")
        if comment:
            lines.append(f"   Comment: {comment}")

        abilities = field.get("abilities")
        if isinstance(abilities, list):
            lines.append(f"   Abilities: {', '.join(str(item) for item in abilities) if abilities else 'none'}")

        if "usableAsReference" in field:
            lines.append(f"   Usable as reference: {field.get('usableAsReference')}")

    return lines


def _format_diagram_info_summary(prefix: str, diagram: Any) -> str:
    if not isinstance(diagram, dict):
        return prefix

    lines = [
        prefix,
        f"ID: {diagram.get('id', 'N/A')}",
        f"Name: {diagram.get('name', 'N/A')}",
    ]
    summary = diagram.get("summary")
    if summary:
        lines.append(f"Summary: {summary}")
    creation_date = diagram.get("creationDate")
    if creation_date:
        lines.append(f"Creation date: {creation_date}")
    if "stared" in diagram:
        lines.append(f"Starred: {diagram.get('stared')}")
    tags = diagram.get("tags")
    if isinstance(tags, list):
        lines.append(f"Tags: {len(tags)}")
    return "\n".join(lines)


def _first_present_value(data: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        value = data.get(key)
        if value not in (None, ""):
            return value
    return None


def _format_json_value(value: Any) -> str:
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value)


def _format_diagram_representation_details(representations: list[Any]) -> list[str]:
    lines = ["", "Representation details:"]
    for index, item in enumerate(representations, 1):
        if not isinstance(item, dict):
            lines.append(f"{index}. {item}")
            continue

        onto_node = item.get("ontoNode") if isinstance(item.get("ontoNode"), dict) else {}
        meta = onto_node.get("meta") if isinstance(onto_node.get("meta"), dict) else {}

        title = _first_present_value(item, "name", "nodeName") or _first_present_value(onto_node, "name") or "N/A"
        lines.append(f"{index}. {title}")

        representation_id = _first_present_value(item, "id", "representationId")
        if representation_id:
            lines.append(f"   Representation ID: {representation_id}")

        node_id = _first_present_value(item, "nodeId") or _first_present_value(onto_node, "id", "uuid")
        if node_id:
            lines.append(f"   Node ID: {node_id}")

        node_name = _first_present_value(item, "nodeName") or _first_present_value(onto_node, "name")
        if node_name:
            lines.append(f"   Object name: {node_name}")

        representation_type = _first_present_value(item, "type", "representationType")
        if representation_type:
            lines.append(f"   Representation type: {representation_type}")

        classification = _first_present_value(meta, "name", "id", "uuid")
        if classification:
            lines.append(f"   Classification: {classification}")

        coordinates = item.get("coordinates")
        if coordinates:
            lines.append(f"   Coordinates: {_format_json_value(coordinates)}")

        size = item.get("size")
        if size:
            lines.append(f"   Size: {_format_json_value(size)}")

        for dimension in ("width", "height"):
            if item.get(dimension) is not None:
                lines.append(f"   {dimension.capitalize()}: {item[dimension]}")

        representation_details = item.get("representationDetails")
        if representation_details:
            lines.append(f"   Placement details: {_format_json_value(representation_details)}")

    return lines


def _format_get_diagram_summary(diagram_id: str, data: Any) -> str:
    if not isinstance(data, dict):
        return f"Diagram loaded successfully.\nID: {diagram_id}"

    diagram = data.get("diagram") if isinstance(data.get("diagram"), dict) else {}
    lines = [
        "Diagram loaded successfully.",
        f"ID: {diagram.get('id', diagram_id)}",
        f"Name: {diagram.get('name', 'N/A')}",
    ]
    summary = diagram.get("summary")
    if summary:
        lines.append(f"Summary: {summary}")
    creation_date = diagram.get("creationDate")
    if creation_date:
        lines.append(f"Creation date: {creation_date}")
    representations = data.get("representations")
    if isinstance(representations, list):
        lines.append(f"Representations: {len(representations)}")
        if representations:
            lines.extend(_format_diagram_representation_details(representations))
    links = data.get("links")
    if isinstance(links, list):
        lines.append(f"Links: {len(links)}")
        link_details = [
            {key: link[key] for key in ("startRepresentationId", "endRepresentationId")}
            for link in links
            if isinstance(link, dict)
            and all(
                isinstance(link.get(key), str)
                for key in ("startRepresentationId", "endRepresentationId")
            )
        ]
        if link_details:
            lines.append("Link details:")
            lines.extend(f"   {_format_json_value(link)}" for link in link_details)
    point_of_view = data.get("pointOfView")
    if isinstance(point_of_view, dict):
        lines.append("Point of view: present")
    return "\n".join(lines)


def _normalize_positive_int(value: int, label: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise RuntimeError(f"Parameter '{label}' must be an integer.")
    if value <= 0:
        raise RuntimeError(f"Parameter '{label}' must be positive.")
    return value


def _normalize_non_negative_int(value: int, label: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise RuntimeError(f"Parameter '{label}' must be an integer.")
    if value < 0:
        raise RuntimeError(f"Parameter '{label}' must be non-negative.")
    return value


def _page_from_first_offset(first: int, offset: int) -> tuple[int, int]:
    normalized_first = _normalize_non_negative_int(first, "first")
    normalized_offset = _normalize_positive_int(offset, "offset")
    if normalized_first % normalized_offset != 0:
        raise RuntimeError(
            "Parameter 'first' must be a multiple of 'offset' for this page-based backend endpoint."
        )
    return (normalized_first // normalized_offset) + 1, normalized_offset


def _extract_id(value: dict[str, Any]) -> str:
    for key in ("id", "uuid", "tagId"):
        raw_value = value.get(key)
        if raw_value:
            return str(raw_value)
    return "N/A"


def _format_page_metadata(data: dict[str, Any]) -> str:
    return (
        f"totalResults: {data.get('totalResults', 'N/A')}, "
        f"totalPages: {data.get('totalPages', 'N/A')}, "
        f"page: {data.get('page', 'N/A')}, "
        f"size: {data.get('size', 'N/A')}"
    )


def _format_diagram_page(data: Any, realm_id: str) -> str:
    if not isinstance(data, dict):
        return f"Unexpected diagram page response format: {type(data)}"

    results = data.get("results")
    if not isinstance(results, list):
        return f"Unexpected diagram page results format: {type(results)}"

    if not results:
        return f"No diagrams found in realm {realm_id}. {_format_page_metadata(data)}."

    lines = [f"Found {len(results)} diagram(s) in realm {realm_id}.", _format_page_metadata(data), ""]
    for index, diagram in enumerate(results, 1):
        if not isinstance(diagram, dict):
            continue
        lines.append(f"{index}. {diagram.get('name', 'N/A')}")
        lines.append(f"   ID: {_extract_id(diagram)}")
        lines.append(f"   Summary: {diagram.get('summary', '')}")
        lines.append(f"   Creation date: {diagram.get('creationDate', 'N/A')}")
        lines.append(f"   Starred: {diagram.get('stared', 'N/A')}")
        tags = diagram.get("tags") if isinstance(diagram.get("tags"), list) else []
        lines.append(f"   Tags: {len(tags)}")
        for tag in tags:
            if isinstance(tag, dict):
                lines.append(f"   - {_extract_id(tag)}: {tag.get('name', tag.get('tagName', 'N/A'))}")
        lines.append("")

    lines.append("Page data:")
    lines.append(json.dumps(data, ensure_ascii=False, indent=2))
    return "\n".join(lines)


def _format_context_tag_page(data: Any, realm_id: str) -> str:
    if not isinstance(data, dict):
        return f"Unexpected context tag page response format: {type(data)}"

    results = data.get("results")
    if not isinstance(results, list):
        return f"Unexpected context tag page results format: {type(results)}"

    if not results:
        return f"No context tags found in realm {realm_id}. {_format_page_metadata(data)}."

    lines = [f"Found {len(results)} context tag(s) in realm {realm_id}.", _format_page_metadata(data), ""]
    for index, tag in enumerate(results, 1):
        if not isinstance(tag, dict):
            continue
        lines.append(f"{index}. {tag.get('name', tag.get('tagName', 'N/A'))}")
        lines.append(f"   ID: {_extract_id(tag)}")
        lines.append(f"   Color: {tag.get('color', 'N/A')}")
        lines.append(f"   Usage: {tag.get('usage', 'N/A')}")
        lines.append("")

    lines.append("Page data:")
    lines.append(json.dumps(data, ensure_ascii=False, indent=2))
    return "\n".join(lines)


def _extract_diagram_payload(data: Any) -> dict[str, Any]:
    if isinstance(data, dict) and isinstance(data.get("diagram"), dict):
        return data["diagram"]
    if isinstance(data, dict):
        return data
    raise RuntimeError(f"Unexpected diagram response format: {type(data)}")


def _extract_diagram_tag_ids(diagram: dict[str, Any]) -> list[str]:
    tags = diagram.get("tags") if isinstance(diagram.get("tags"), list) else []
    tag_ids: list[str] = []
    for tag in tags:
        if not isinstance(tag, dict):
            continue
        tag_id = _extract_id(tag)
        if tag_id != "N/A" and tag_id not in tag_ids:
            tag_ids.append(tag_id)
    return tag_ids


def _build_diagram_update_payload(diagram: dict[str, Any], tag_ids: list[str]) -> dict[str, Any]:
    name = str(diagram.get("name", "")).strip()
    if not name:
        raise RuntimeError("Cannot update diagram tags because existing diagram name is missing.")
    return {
        "name": name,
        "comment": "" if diagram.get("summary") is None else str(diagram.get("summary")),
        "tags": tag_ids,
    }


def _load_diagram_for_tag_update(realm_id: str, diagram_id: str) -> dict[str, Any]:
    data = _request_json(
        "GET",
        f"{ONTO_API_BASE}/realm/{realm_id}/diagram/v2/{diagram_id}",
        timeout=30,
    )
    return _extract_diagram_payload(data)


_DIAGRAM_REPRESENTATION_TYPES = {"ENTITY", "CLASS", "TEMPLATE", "TEMPLATE_ENTITY", "NOTE", "IMAGE"}


def _normalize_coordinate(value: Any, label: str, index: int) -> int | float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RuntimeError(f"Node #{index} field '{label}' must be numeric.")
    return value


def _build_existing_nodes_representations(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not isinstance(nodes, list) or not nodes:
        raise RuntimeError("Parameter 'nodes' must be a non-empty list.")
    if len(nodes) > 20:
        raise RuntimeError("Parameter 'nodes' must contain no more than 20 items.")

    representations: list[dict[str, Any]] = []
    for index, node in enumerate(nodes, 1):
        if not isinstance(node, dict):
            raise RuntimeError(f"Node #{index} must be a dict.")

        existing_node_id = str(node.get("existing_node_id", "")).strip()
        if not existing_node_id:
            raise RuntimeError(f"Node #{index} is missing required 'existing_node_id'.")

        if "x" not in node:
            raise RuntimeError(f"Node #{index} is missing required 'x'.")
        if "y" not in node:
            raise RuntimeError(f"Node #{index} is missing required 'y'.")

        representation_type = str(node.get("type", "ENTITY")).strip() or "ENTITY"
        if representation_type not in _DIAGRAM_REPRESENTATION_TYPES:
            supported = ", ".join(sorted(_DIAGRAM_REPRESENTATION_TYPES))
            raise RuntimeError(
                f"Node #{index} has unsupported type '{representation_type}'. Supported values: {supported}."
            )

        representations.append(
            {
                "existingNodeId": existing_node_id,
                "representation": {
                    "type": representation_type,
                    "coordinates": {
                        "x": _normalize_coordinate(node["x"], "x", index),
                        "y": _normalize_coordinate(node["y"], "y", index),
                    },
                },
            }
        )

    return representations


def _format_existing_nodes_batch_result(diagram_id: str, data: Any) -> str:
    if isinstance(data, dict) and isinstance(data.get("result"), dict):
        data = data["result"]
    if not isinstance(data, dict):
        return f"Added existing nodes to diagram {diagram_id}, but response format is unexpected: {type(data)}"

    successful = data.get("successful") if isinstance(data.get("successful"), list) else []
    failed = data.get("failed") if isinstance(data.get("failed"), list) else []
    lines = [
        f"Added existing nodes to diagram {diagram_id}.",
        f"Successful: {len(successful)}",
        f"Failed: {len(failed)}",
    ]
    message = data.get("message")
    if message:
        lines.append(f"Message: {message}")

    if successful:
        lines.extend(["", "Successful nodes:"])
        for index, item in enumerate(successful, 1):
            if not isinstance(item, dict):
                lines.append(f"{index}. {item}")
                continue
            lines.append(f"{index}. Node ID: {item.get('nodeId', 'N/A')}")
            lines.append(f"   Representation ID: {item.get('representationId', 'N/A')}")

    if failed:
        lines.extend(["", "Failed nodes:"])
        for index, item in enumerate(failed, 1):
            if not isinstance(item, dict):
                lines.append(f"{index}. {item}")
                continue
            lines.append(f"{index}. Existing node ID: {item.get('existingNodeId', 'N/A')}")
            lines.append(f"   Error: {item.get('error', 'N/A')}")

    lines.append("")
    lines.append("Response data:")
    lines.append(json.dumps(data, ensure_ascii=False, indent=2))
    return "\n".join(lines)


def _extract_node_chat_messages(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, dict) and "result" in data:
        data = data["result"]
    if not isinstance(data, list):
        raise RuntimeError(f"Expected node chat message list response, got: {type(data)}")
    return [message for message in data if isinstance(message, dict)]


def _format_node_chat_messages(realm_id: str, node_id: str, messages: list[dict[str, Any]]) -> str:
    if not messages:
        return f"No node chat messages found for node {node_id} in realm {realm_id}."

    lines = [f"Found {len(messages)} object/node chat message(s) for node {node_id} in realm {realm_id}:", ""]
    for index, message in enumerate(messages, 1):
        user = message.get("user") if isinstance(message.get("user"), dict) else {}
        lines.append(f"{index}. {message.get('text', '')}")
        lines.append(f"   ID: {message.get('id', 'N/A')}")
        lines.append(f"   timeStamp: {message.get('timeStamp', 'N/A')}")
        lines.append(f"   my: {message.get('my', 'N/A')}")
        lines.append(f"   user.userId: {user.get('userId', 'N/A')}")
        lines.append(f"   user.userName: {user.get('userName', 'N/A')}")
        lines.append(f"   user.comment: {user.get('comment', 'N/A')}")
        lines.append("")

    lines.append("Message data:")
    lines.append(json.dumps(messages, ensure_ascii=False, indent=2))
    return "\n".join(lines)


_AGENT_MEMORY_TARGET_KINDS = {"realm", "template", "entity", "diagram"}
_MEMORY_ARTIFACT_WRITE_MODES = frozenset(WRITE_MODE_BY_KIND.values())
_MEMORY_ARTIFACT_MAX_OFFSET = 500


def _normalize_agent_memory_target_kind(target_kind: str) -> str:
    normalized_target_kind = (target_kind or "").strip().lower()
    if not normalized_target_kind:
        raise RuntimeError("Parameter 'target_kind' is required and cannot be empty.")
    if normalized_target_kind not in _AGENT_MEMORY_TARGET_KINDS:
        supported = ", ".join(sorted(_AGENT_MEMORY_TARGET_KINDS))
        raise RuntimeError(f"Parameter 'target_kind' must be one of: {supported}.")
    return normalized_target_kind


def _normalize_uuid_text(value: str, label: str) -> str:
    normalized_value = (value or "").strip()
    if not normalized_value:
        raise RuntimeError(f"Parameter '{label}' is required and cannot be empty.")
    try:
        uuid.UUID(normalized_value)
    except ValueError as exc:
        raise RuntimeError(f"Parameter '{label}' must be a UUID.") from exc
    return normalized_value


def _add_optional_text_filter(payload: dict[str, Any], field_name: str, value: str) -> None:
    if value and value.strip():
        payload[field_name] = value.strip()


def _normalize_memory_artifact_kind(artifact_kind: str) -> str:
    normalized_artifact_kind = (artifact_kind or "").strip().lower()
    if not normalized_artifact_kind:
        raise RuntimeError("Parameter 'artifact_kind' is required and cannot be empty.")
    if normalized_artifact_kind not in WRITE_MODE_BY_KIND:
        supported = ", ".join(sorted(WRITE_MODE_BY_KIND))
        raise RuntimeError(f"Parameter 'artifact_kind' must be one of: {supported}.")
    return normalized_artifact_kind


def _normalize_memory_artifact_write_mode(write_mode: str) -> str:
    normalized_write_mode = (write_mode or "").strip().lower()
    if not normalized_write_mode:
        raise RuntimeError("Parameter 'write_mode' is required and cannot be empty.")
    if normalized_write_mode not in _MEMORY_ARTIFACT_WRITE_MODES:
        supported = ", ".join(sorted(_MEMORY_ARTIFACT_WRITE_MODES))
        raise RuntimeError(f"Parameter 'write_mode' must be one of: {supported}.")
    return normalized_write_mode


def _validate_memory_artifact_kind_write_mode(artifact_kind: str, write_mode: str) -> None:
    expected_write_mode = WRITE_MODE_BY_KIND[artifact_kind]
    if write_mode != expected_write_mode:
        raise RuntimeError(f"Parameter 'write_mode' for artifact kind '{artifact_kind}' must be '{expected_write_mode}'.")


def _normalize_memory_artifact_path(artifact_path: str) -> str:
    normalized_artifact_path = (artifact_path or "").strip()
    if not normalized_artifact_path:
        raise RuntimeError("Parameter 'artifact_path' is required and cannot be empty.")
    return normalized_artifact_path


def _normalize_required_text(value: str, label: str) -> str:
    normalized_value = (value or "").strip()
    if not normalized_value:
        raise RuntimeError(f"Parameter '{label}' is required and cannot be empty.")
    return normalized_value


def _require_memory_artifact_body(value: str | None) -> str:
    if not isinstance(value, str) or not value.strip():
        raise RuntimeError("Parameter 'body' is required and cannot be empty.")
    return value


def _normalize_optional_text(value: str | None) -> str | None:
    if value is None:
        return None
    normalized_value = str(value).strip()
    return normalized_value if normalized_value else None


def _normalize_source_context(source_context: dict[str, Any] | None) -> dict[str, Any]:
    if source_context is None:
        return {}
    if not isinstance(source_context, dict):
        raise RuntimeError("Parameter 'source_context' must be a JSON object.")
    return source_context


def _is_normative_governance_artifact_path(artifact_path: str) -> bool:
    return artifact_path in {"realm/agents/constitution", "realm/agents/registry"} or bool(
        re.fullmatch(r"realm/agents/[^/]+/charter", artifact_path)
    )


def _validate_memory_artifact_governance_body_hash(
    artifact_path: str,
    body: str,
    source_context: dict[str, Any],
) -> None:
    if not _is_normative_governance_artifact_path(artifact_path):
        return

    governance_document = source_context.get("governance_document")
    if not isinstance(governance_document, dict):
        raise RuntimeError(  # noqa: TRY004 - tool validation errors are returned from RuntimeError
            "Parameter 'source_context.governance_document' is required for governance artifact paths."
        )

    declared_hash = governance_document.get("body_sha256")
    if not isinstance(declared_hash, str) or re.fullmatch(r"[0-9a-f]{64}", declared_hash) is None:
        raise RuntimeError(
            "Parameter 'source_context.governance_document.body_sha256' must be a lowercase SHA-256 hash."
        )

    actual_hash = hashlib.sha256(body.encode("utf-8")).hexdigest()
    if declared_hash != actual_hash:
        raise RuntimeError(
            "Parameter 'source_context.governance_document.body_sha256' does not match the exact UTF-8 body."
        )


def _normalize_memory_artifact_targets(targets: list[dict[str, Any]] | None) -> list[dict[str, str]]:
    if not isinstance(targets, list) or not targets:
        raise RuntimeError("Parameter 'targets' must be a non-empty list.")

    normalized_targets: list[dict[str, str]] = []
    for index, target in enumerate(targets, 1):
        if not isinstance(target, dict):
            raise RuntimeError(f"Target #{index} must be an object.")

        target_kind = _normalize_agent_memory_target_kind(str(target.get("target_kind", "")))
        target_id = _normalize_uuid_text(str(target.get("target_id", "")), f"targets[{index}].target_id")
        role = str(target.get("role", "primary")).strip() or "primary"
        normalized_targets.append({"target_kind": target_kind, "target_id": target_id, "role": role})

    if len({(target["target_kind"], target["target_id"], target["role"]) for target in normalized_targets}) != len(
        normalized_targets
    ):
        raise RuntimeError("Parameter 'targets' contains duplicate target references.")
    return normalized_targets


def _validate_memory_artifact_pagination(first: int, offset: int) -> None:
    if not isinstance(first, int) or isinstance(first, bool):
        raise RuntimeError("Parameter 'first' must be an integer.")
    if first < 0:
        raise RuntimeError("Parameter 'first' must not be negative.")
    if not isinstance(offset, int) or isinstance(offset, bool):
        raise RuntimeError("Parameter 'offset' must be an integer.")
    if offset <= 0:
        raise RuntimeError("Parameter 'offset' must be greater than zero.")
    if offset > _MEMORY_ARTIFACT_MAX_OFFSET:
        raise RuntimeError(f"Parameter 'offset' must not exceed {_MEMORY_ARTIFACT_MAX_OFFSET}.")


def _build_memory_artifact_create_payload(
    *,
    artifact_path: str,
    artifact_kind: str,
    write_mode: str,
    body: str,
    summary: str,
    source_ref: str,
    source_context: dict[str, Any] | None,
    review_destination: str | None,
    agent_principal: str = "",
    targets: list[dict[str, Any]] | None,
    supersedes_artifact_id: str | None = None,
) -> dict[str, Any]:
    normalized_artifact_kind = _normalize_memory_artifact_kind(artifact_kind)
    normalized_write_mode = _normalize_memory_artifact_write_mode(write_mode)
    _validate_memory_artifact_kind_write_mode(normalized_artifact_kind, normalized_write_mode)

    normalized_artifact_path = _normalize_memory_artifact_path(artifact_path)
    validated_body = _require_memory_artifact_body(body)
    normalized_source_context = _normalize_source_context(source_context)
    _validate_memory_artifact_governance_body_hash(
        normalized_artifact_path,
        validated_body,
        normalized_source_context,
    )

    payload: dict[str, Any] = {
        "artifact_path": normalized_artifact_path,
        "artifact_kind": normalized_artifact_kind,
        "write_mode": normalized_write_mode,
        "body": validated_body,
        "summary": _normalize_required_text(summary, "summary"),
        "source_ref": _normalize_required_text(source_ref, "source_ref"),
        "source_context": normalized_source_context,
        "targets": _normalize_memory_artifact_targets(targets),
    }

    normalized_review_destination = _normalize_optional_text(review_destination)
    if normalized_review_destination is not None:
        payload["review_destination"] = normalized_review_destination
    if supersedes_artifact_id is not None:
        payload["supersedes_artifact_id"] = _normalize_uuid_text(
            supersedes_artifact_id,
            "supersedes_artifact_id",
        )
    _add_optional_text_filter(payload, "agent_principal", agent_principal)
    return payload


def _build_memory_artifact_update_payload(
    *,
    body: str | None,
    summary: str | None,
    review_destination: str | None,
    agent_principal: str = "",
    targets: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {}

    if body is not None:
        payload["body"] = _require_memory_artifact_body(body)

    normalized_summary = _normalize_optional_text(summary)
    if normalized_summary is not None:
        payload["summary"] = normalized_summary

    if review_destination is not None:
        payload["review_destination"] = str(review_destination).strip()

    if targets is not None:
        payload["targets"] = _normalize_memory_artifact_targets(targets)

    _add_optional_text_filter(payload, "agent_principal", agent_principal)
    if set(payload) <= {"agent_principal"}:
        raise RuntimeError("At least one of 'body', 'summary', 'review_destination', or 'targets' must be provided.")
    return payload


def _build_memory_artifact_append_payload(
    *,
    body: str,
    source_ref: str,
    summary: str = "",
    source_context: dict[str, Any] | None = None,
    agent_principal: str = "",
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "body": _require_memory_artifact_body(body),
        "source_ref": _normalize_required_text(source_ref, "source_ref"),
        "source_context": _normalize_source_context(source_context),
    }
    _add_optional_text_filter(payload, "summary", summary)
    _add_optional_text_filter(payload, "agent_principal", agent_principal)
    return payload


def _build_memory_artifact_path_payload(artifact_path: str, agent_principal: str = "") -> dict[str, Any]:
    payload = {"artifact_path": _normalize_memory_artifact_path(artifact_path)}
    _add_optional_text_filter(payload, "agent_principal", agent_principal)
    return payload


def _build_memory_artifact_search_payload(
    *,
    artifact_kind: str = "",
    write_mode: str = "",
    artifact_path: str = "",
    review_destination: str = "",
    target_kind: str = "",
    target_id: str = "",
    query: str = "",
    first: int = 0,
    offset: int = 100,
) -> dict[str, Any]:
    _validate_memory_artifact_pagination(first, offset)
    payload: dict[str, Any] = {"first": first, "offset": offset}

    if artifact_kind and artifact_kind.strip():
        payload["artifact_kind"] = _normalize_memory_artifact_kind(artifact_kind)
    if write_mode and write_mode.strip():
        payload["write_mode"] = _normalize_memory_artifact_write_mode(write_mode)
    if "artifact_kind" in payload and "write_mode" in payload:
        _validate_memory_artifact_kind_write_mode(payload["artifact_kind"], payload["write_mode"])

    _add_optional_text_filter(payload, "artifact_path", artifact_path)
    _add_optional_text_filter(payload, "review_destination", review_destination)
    _add_optional_text_filter(payload, "query", query)

    normalized_target_kind = (target_kind or "").strip()
    normalized_target_id = (target_id or "").strip()
    if normalized_target_id and not normalized_target_kind:
        raise RuntimeError("Parameter 'target_kind' is required when 'target_id' is supplied.")
    if normalized_target_kind:
        payload["target_kind"] = _normalize_agent_memory_target_kind(normalized_target_kind)
        if normalized_target_id:
            payload["target_id"] = _normalize_uuid_text(normalized_target_id, "target_id")
    return payload


def _extract_memory_artifact_search_page(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise RuntimeError(f"Expected memory artifact search response object, got: {type(data)}")
    items = data.get("items")
    if not isinstance(items, list):
        raise RuntimeError(f"Expected memory artifact search response items list, got: {type(items)}")
    return data


def _compact_memory_artifact_record(record: dict[str, Any]) -> dict[str, Any]:
    compact_record = dict(record)
    if "body" in compact_record:
        compact_record["body"] = None
    if "append_entries" in compact_record:
        compact_record["append_entries"] = None
    return compact_record


def _format_memory_artifact_search_results(realm_id: str, page: dict[str, Any]) -> str:
    items = [_compact_memory_artifact_record(item) for item in page["items"] if isinstance(item, dict)]
    total = page.get("total", len(items))
    first = page.get("first", "N/A")
    offset = page.get("offset", "N/A")

    if not items:
        if isinstance(total, int) and total > 0:
            return (
                f"No memory artifacts on the requested page in realm {realm_id}. "
                f"total: {total}, first: {first}, offset: {offset}. "
                "Use first=0 and offset=<page size> to read the first page."
            )
        return f"No memory artifacts found in realm {realm_id}. total: {total}, first: {first}, offset: {offset}."

    lines = [
        f"Found {len(items)} memory artifact(s) in realm {realm_id}.",
        f"total: {total}, first: {first}, offset: {offset}",
        "",
    ]
    for index, artifact in enumerate(items, 1):
        lines.append(f"{index}. {artifact.get('artifact_path', 'N/A')}")
        lines.append(f"   ID: {artifact.get('artifact_id', 'N/A')}")
        lines.append(f"   artifact_kind: {artifact.get('artifact_kind', 'N/A')}")
        lines.append(f"   write_mode: {artifact.get('write_mode', 'N/A')}")
        lines.append(f"   status: {artifact.get('status', 'N/A')}")
        lines.append(f"   summary: {artifact.get('summary', 'N/A')}")
        targets = artifact.get("targets")
        if isinstance(targets, list):
            lines.append(f"   targets: {len(targets)}")
        audit_summary = artifact.get("audit_summary")
        if isinstance(audit_summary, dict):
            lines.append(f"   last_audit_event: {audit_summary.get('last_event', 'N/A')}")
        lines.append("")

    lines.append("Memory artifact search data:")
    lines.append(json.dumps({**page, "items": items}, ensure_ascii=False, indent=2))
    return "\n".join(lines)


def _format_memory_artifact_record(prefix: str, artifact: Any) -> str:
    if not isinstance(artifact, dict):
        return f"Unexpected memory artifact response format: {type(artifact)}"

    lines = [
        prefix,
        f"ID: {artifact.get('artifact_id', 'N/A')}",
        f"realm_id: {artifact.get('realm_id', 'N/A')}",
        f"artifact_path: {artifact.get('artifact_path', 'N/A')}",
        f"artifact_kind: {artifact.get('artifact_kind', 'N/A')}",
        f"write_mode: {artifact.get('write_mode', 'N/A')}",
        f"status: {artifact.get('status', 'N/A')}",
        f"summary: {artifact.get('summary', 'N/A')}",
    ]
    review_destination = artifact.get("review_destination")
    if review_destination:
        lines.append(f"review_destination: {review_destination}")
    targets = artifact.get("targets")
    if isinstance(targets, list):
        lines.append(f"targets: {len(targets)}")
    append_entries = artifact.get("append_entries")
    if isinstance(append_entries, list):
        lines.append(f"append_entries: {len(append_entries)}")
    audit_summary = artifact.get("audit_summary")
    if isinstance(audit_summary, dict):
        lines.append(f"last_audit_event: {audit_summary.get('last_event', 'N/A')}")
        lines.append(f"last_audit_event_at: {audit_summary.get('last_event_at', 'N/A')}")

    lines.extend(["", "Memory artifact data:", json.dumps(artifact, ensure_ascii=False, indent=2)])
    return "\n".join(lines)


@mcp.tool
def about_onto(focus: str = "") -> str:
    """Return a domain description of Onto in the style of the canonical about text."""
    normalized_focus = (focus or "").strip().lower()
    if not normalized_focus:
        return ABOUT_ONTO_FULL

    if normalized_focus in ABOUT_ONTO_TOPICS:
        return ABOUT_ONTO_TOPICS[normalized_focus]

    available = ", ".join(sorted(ABOUT_ONTO_TOPICS.keys()))
    return (
        f"Unknown focus '{focus}'. "
        f"Available focus values: {available}. "
        "If focus is omitted, the tool returns the full Onto overview."
    )


@mcp.tool
def about_realm(realm_id: str) -> RealmDeclarationSuccess:
    """Return the exact accepted/current declaration for one concrete realm."""
    if not is_canonical_realm_id(realm_id):
        raise _realm_declaration_tool_error("invalid_request")
    try:
        headers = _onto_headers()
    except RuntimeError as exc:
        raise _realm_declaration_tool_error("realm_not_accessible") from exc
    try:
        return resolve_realm_declaration(
            realm_id,
            api_base=ONTO_API_BASE,
            headers=headers,
            request=_request_with_canonical_auth,
        )
    except RealmDeclarationError as exc:
        from fastmcp.exceptions import ToolError

        raise ToolError(exc.serialized()) from exc


@mcp.tool
def how_to_use_onto_mcp(question: str = "", safety_mode: str = "read_only") -> dict[str, Any]:
    """Call this first before other Onto MCP tools when you need to choose the correct Onto tool sequence for a user goal; pass the user goal and known inputs."""
    result = build_how_to_response(question=question, safety_mode=safety_mode)
    result.setdefault("safety_notes", []).append(CONNECTOR_GUIDANCE)
    return result


@mcp.tool
def saveOntoAIThreadID(thread_external_id: str, ctx: Context) -> dict[str, Any]:
    """Persist the threadExternalId for the active MCP session."""
    authority = current_authority.get()
    context_id = authority.session_id if authority else ctx.session_id
    thread_id = (thread_external_id or "").strip()
    if not thread_id:
        return {
            "contextId": context_id,
            "threadExternalId": None,
            "message": "thread_external_id is required.",
        }

    if authority:
        return authority.state_store.helper(context_id, authority.claims.connection_key, thread_id)

    if not is_session_state_configured():
        return {
            "contextId": context_id,
            "threadExternalId": None,
            "message": "Session-state service is not configured for this server.",
        }

    try:
        result = merge_session_state(
            context_id,
            lambda payload: {**payload, "threadExternalId": thread_id},
        )
    except SessionStateError as exc:
        safe_print(f"[session-state] save failed: {exc}")
        return {
            "contextId": context_id,
            "threadExternalId": None,
            "message": str(exc),
        }

    payload = result.get("payload") or {}
    if not isinstance(payload, dict):
        payload = {}

    return {
        "contextId": result.get("contextId", context_id),
        "threadExternalId": payload.get("threadExternalId", thread_id),
        "createdAt": result.get("createdAt"),
    }


@mcp.tool
def getOntoAIThreadID(ctx: Context) -> dict[str, Any]:
    """Return the stored threadExternalId for the active MCP session."""
    authority = current_authority.get()
    context_id = authority.session_id if authority else ctx.session_id
    if authority:
        return authority.state_store.helper(context_id, authority.claims.connection_key)


    if not is_session_state_configured():
        return {
            "contextId": context_id,
            "threadExternalId": None,
            "message": "Session-state service is not configured for this server.",
        }

    try:
        payload, meta = get_session_state(context_id)
    except SessionStateError as exc:
        safe_print(f"[session-state] get failed: {exc}")
        return {
            "contextId": context_id,
            "threadExternalId": None,
            "message": str(exc),
        }

    thread_id = payload.get("threadExternalId") if isinstance(payload, dict) else None
    if thread_id is None:
        return {
            "contextId": meta.get("contextId", context_id),
            "threadExternalId": None,
            "message": "No session state stored for this context.",
        }

    return {
        "contextId": meta.get("contextId", context_id),
        "threadExternalId": thread_id,
        "createdAt": meta.get("createdAt"),
    }


@mcp.resource("onto://spaces")
def get_user_spaces() -> list[dict]:
    """Return the list of Onto realms (spaces) visible to the configured API key."""
    return _get_user_spaces_data()


@mcp.resource("onto://user/info")
def get_user_info() -> dict[str, Any]:
    """Return current user information resolved through the configured Onto API key."""
    try:
        return _get_current_user_data()
    except RuntimeError as exc:
        return {"error": str(exc)}


@mcp.tool
def list_available_realms() -> str:
    """Get list of available realms (spaces) visible to the configured API key."""
    spaces = _get_user_spaces_data()
    if not spaces:
        return "No realms found."
    if "error" in spaces[0]:
        return str(spaces[0]["error"])

    result_lines = [f"Available realms ({len(spaces)}):", ""]
    for index, space in enumerate(spaces, 1):
        result_lines.append(f"{index}. {space.get('name', 'N/A')}")
        result_lines.append(f"   ID: {space.get('id', 'N/A')}")
        result_lines.append("")
    return "\n".join(result_lines)


@mcp.tool
def search_templates(
    name_part: str,
    realm_id: str | None = None,
    include_children: bool = False,
    include_parents: bool = False,
) -> str:
    """Search for templates (meta entities) in Onto by name."""
    try:
        realm_id = _resolve_realm_id(realm_id)
    except RuntimeError as exc:
        return str(exc)

    payload = {
        "namePart": name_part,
        "children": include_children,
        "parents": include_parents,
    }

    try:
        response_data = _request_json("POST", f"{ONTO_API_BASE}/realm/{realm_id}/meta/find", json_payload=payload, timeout=15)
    except RuntimeError as exc:
        return str(exc)

    templates = response_data.get("result") if isinstance(response_data, dict) else response_data
    if not isinstance(templates, list):
        return f"Unexpected response format: {type(templates)}"
    if not templates:
        return f"No templates found matching '{name_part}' in realm {realm_id}"

    result_lines = [f"Found {len(templates)} template(s) matching '{name_part}':", ""]
    for index, template in enumerate(templates, 1):
        if not isinstance(template, dict):
            result_lines.append(f"{index}. {template}")
            result_lines.append("")
            continue
        result_lines.append(f"{index}. {template.get('name', 'N/A')}")
        result_lines.append(f"   UUID: {template.get('uuid', template.get('id', 'N/A'))}")
        comment = template.get("comment")
        if comment:
            result_lines.append(f"   Comment: {comment}")
        result_lines.append("")
    return "\n".join(result_lines)


@mcp.tool
def search_relation_templates(
    realm_id: str,
    relation_type_name: str = "",
    meta_ids: list[str] | None = None,
) -> str:
    """Search for relation templates in Onto through the read-only discovery endpoint."""
    if not realm_id or not realm_id.strip():
        return "Parameter 'realm_id' is required and cannot be empty."

    normalized_relation_type_name = relation_type_name.strip()
    try:
        normalized_meta_ids = _normalize_relation_template_meta_ids(meta_ids)
    except RuntimeError as exc:
        return str(exc)

    if not normalized_relation_type_name and not normalized_meta_ids:
        return "At least one filter must be provided: 'relation_type_name' or 'meta_ids'."

    payload: dict[str, Any] = {}
    if normalized_relation_type_name:
        payload["relationTypeName"] = normalized_relation_type_name
    if normalized_meta_ids:
        payload["metaIds"] = normalized_meta_ids

    try:
        response_data = _request_json(
            "POST",
            f"{ONTO_API_BASE}/realm/{realm_id.strip()}/meta/relation/find",
            json_payload=payload,
            timeout=15,
        )
    except RuntimeError as exc:
        return str(exc)

    relation_templates = response_data.get("result") if isinstance(response_data, dict) else response_data
    if not isinstance(relation_templates, list):
        return f"Unexpected response format: {type(relation_templates)}"
    if not relation_templates:
        return "No relation templates found for the provided filters."

    applied_filters: list[str] = []
    if normalized_relation_type_name:
        applied_filters.append(f"relation_type_name='{normalized_relation_type_name}'")
    if normalized_meta_ids:
        applied_filters.append(f"meta_ids={normalized_meta_ids}")

    result_lines = [f"Found {len(relation_templates)} relation template(s) for {', '.join(applied_filters)}:", ""]
    for index, relation_template in enumerate(relation_templates, 1):
        if not isinstance(relation_template, dict):
            result_lines.append(f"{index}. {relation_template}")
            result_lines.append("")
            continue

        result_lines.append(f"{index}. {_extract_relation_template_name(relation_template)}")
        relation_template_id = relation_template.get("uuid") or relation_template.get("id") or "N/A"
        result_lines.append(f"   ID: {relation_template_id}")

        participants = _extract_relation_template_meta_participants(relation_template)
        if participants:
            result_lines.append(f"   Meta IDs: {', '.join(participants)}")

        comment = relation_template.get("comment")
        if comment:
            result_lines.append(f"   Comment: {comment}")
        result_lines.append("")

    return "\n".join(result_lines)


@mcp.tool
def search_entities_by_relations(
    realm_id: str,
    searched_meta_ids: list[str],
    predicates: list[dict[str, Any]] | None = None,
    include_descendants: bool = True,
    first: int = 0,
    offset: int = 100,
    sort: list[dict[str, Any]] | None = None,
) -> str:
    """
    Search entities using server-side one-hop relation-aware structural filters.

    Use this tool when entities of specific classifications must be constrained by
    direct relations to relation types, related classifications, or concrete
    related entity ids. Supports backend pagination (`first`, `offset`),
    descendant inclusion, and sort by `name` or `uuid`. This tool does not support name search, multi-hop
    traversal, boolean OR between predicates, nested predicates, direction, or
    business projections.
    """
    if not realm_id or not realm_id.strip():
        return "Parameter 'realm_id' is required and cannot be empty."

    try:
        normalized_searched_meta_ids = _normalize_non_empty_ids(searched_meta_ids, "searched_meta_ids")
        if len(normalized_searched_meta_ids) > _RELATION_SEARCH_MAX_SEARCHED_META_IDS:
            return (
                "Parameter 'searched_meta_ids' must contain at most "
                f"{_RELATION_SEARCH_MAX_SEARCHED_META_IDS} IDs."
            )
        if not isinstance(first, int):
            return "Parameter 'first' must be an integer."
        if first < 0:
            return "Parameter 'first' must not be negative."
        if not isinstance(offset, int):
            return "Parameter 'offset' must be an integer."
        if offset <= 0:
            return "Parameter 'offset' must be greater than zero."
        if offset > _RELATION_SEARCH_MAX_OFFSET:
            return f"Parameter 'offset' must be less than or equal to {_RELATION_SEARCH_MAX_OFFSET}."
        normalized_predicates = _normalize_relation_search_predicates(predicates)
        normalized_sort = _normalize_relation_search_sort(sort)
    except RuntimeError as exc:
        return str(exc)

    payload: dict[str, Any] = {
        "searchedMetaIds": normalized_searched_meta_ids,
        "includeDescendants": include_descendants,
        "first": first,
        "offset": offset,
    }
    if normalized_predicates:
        payload["predicates"] = normalized_predicates
    if normalized_sort:
        payload["sort"] = normalized_sort

    try:
        data = _request_json(
            "POST",
            f"{ONTO_API_BASE}/realm/{realm_id.strip()}/entity/search",
            json_payload=payload,
            timeout=30,
        )
        entities = _extract_entities_from_search_response(data)
        page_metadata = _extract_entity_search_page_metadata(data)
    except RuntimeError as exc:
        return str(exc)

    return _format_entities_summary("Found", realm_id.strip(), entities, page_metadata)


def _object_agent_memory_url(realm_id: str) -> str:
    realm = _normalize_uuid_text(realm_id, "realm_id")
    return f"{ONTO_API_BASE}/realm/{realm}/agent-memory"


def _agent_memory_create_payload(
    targets: list[_AgentMemoryTarget],
    optional: dict[str, Any],
    **fields: Any,
) -> dict[str, Any]:
    for key, value in fields.items():
        if isinstance(value, str) and not value.strip():
            raise RuntimeError(f"Parameter '{key}' is required and cannot be empty.")
    for target in targets:
        _normalize_uuid_text(target["target_id"], "target_id")
    for predecessor in optional.get("supersedes") or []:
        _normalize_uuid_text(predecessor, "supersedes")
    return {
        **fields,
        "targets": targets,
        **{key: value for key, value in optional.items() if value is not None},
    }


@mcp.tool
def read_object_agent_memory(
    realm_id: str,
    entity_id: str,
    first: Annotated[int, Field(strict=True, ge=0)] = 0,
    offset: Annotated[int, Field(strict=True, gt=0)] = 100,
) -> dict[str, Any] | str:
    """Read a page of full object journal records in Core order, with pagination metadata."""
    try:
        realm = _normalize_uuid_text(realm_id, "realm_id")
        entity = _normalize_uuid_text(entity_id, "entity_id")
        return _request_json(
            "GET",
            f"{ONTO_API_BASE}/realm/{realm}/entity/{entity}/agent-memory",
            query_params={"first": first, "offset": offset},
        )
    except RuntimeError as exc:
        return str(exc)


@mcp.tool
def append_object_agent_memory(
    realm_id: str,
    entity_id: str,
    memory_kind: _AgentMemoryText,
    title: _AgentMemoryText,
    summary: _AgentMemoryText,
    body: _AgentMemoryText,
    reality: _AgentMemoryText,
    status: _AgentMemoryText,
    author_kind: _AgentMemoryText,
    source_kind: _AgentMemoryText,
    source_ref: _AgentMemoryText,
    source_context: dict[str, Any],
    targets: list[_AgentMemoryTarget] | None = None,
    branch_id: str | None = None,
    expires_at: str | None = None,
    supersedes: list[str] | None = None,
    refs: list[str] | None = None,
    tags: list[str] | None = None,
) -> dict[str, Any] | str:
    """Append a shared journal record linked to the object and return the full Core record."""
    try:
        url = _object_agent_memory_url(realm_id)
        entity = uuid.UUID(_normalize_uuid_text(entity_id, "entity_id"))
        linked_targets = list(targets or ())
        if not any(
            target["target_kind"] == "entity"
            and uuid.UUID(_normalize_uuid_text(target["target_id"], "target_id")) == entity
            for target in linked_targets
        ):
            linked_targets.append({"target_kind": "entity", "target_id": str(entity), "role": "primary"})
        payload = _agent_memory_create_payload(
            linked_targets,
            dict(branch_id=branch_id, expires_at=expires_at, supersedes=supersedes, refs=refs, tags=tags),
            memory_kind=memory_kind, title=title, summary=summary, body=body, reality=reality,
            status=status, author_kind=author_kind, source_kind=source_kind,
            source_ref=source_ref, source_context=source_context,
        )
        return _request_json("POST", url, json_payload=payload)
    except RuntimeError as exc:
        return str(exc)


@mcp.tool
def change_agent_memory_record_status(
    realm_id: str,
    record_id: str,
    status: str,
) -> dict[str, Any] | str:
    """Request a Core journal status transition by record_id and return the updated record."""
    try:
        url = _object_agent_memory_url(realm_id)
        record = _normalize_uuid_text(record_id, "record_id")
        return _request_json("POST", f"{url}/{record}/status", json_payload={"status": status})
    except RuntimeError as exc:
        return str(exc)


@mcp.tool
def supersede_agent_memory_record(
    realm_id: str,
    record_id: str,
    memory_kind: _AgentMemoryText,
    title: _AgentMemoryText,
    summary: _AgentMemoryText,
    body: _AgentMemoryText,
    reality: _AgentMemoryText,
    status: Literal["accepted"],
    author_kind: _AgentMemoryText,
    source_kind: _AgentMemoryText,
    source_ref: _AgentMemoryText,
    source_context: dict[str, Any],
    targets: _AgentMemoryTargets,
    branch_id: str | None = None,
    expires_at: str | None = None,
    supersedes: list[str] | None = None,
    refs: list[str] | None = None,
    tags: list[str] | None = None,
) -> dict[str, Any] | str:
    """Supersede record_id in one Core operation. Explicitly link the successor to each target, including the object to keep it in that journal."""
    try:
        url = _object_agent_memory_url(realm_id)
        record = _normalize_uuid_text(record_id, "record_id")
        payload = _agent_memory_create_payload(
            targets,
            dict(branch_id=branch_id, expires_at=expires_at, supersedes=supersedes, refs=refs, tags=tags),
            memory_kind=memory_kind, title=title, summary=summary, body=body, reality=reality,
            status=status, author_kind=author_kind, source_kind=source_kind,
            source_ref=source_ref, source_context=source_context,
        )
        return _request_json("POST", f"{url}/{record}/supersede", json_payload=payload)
    except RuntimeError as exc:
        return str(exc)


@mcp.tool
def list_realm_agents(realm_id: str) -> str:
    """List and validate the current realm-agent registry through accepted/current artifacts."""
    return list_realm_agents_result(
        realm_id,
        lambda artifact_path: _read_accepted_memory_artifact_data(
            str(realm_id or "").lower(),
            artifact_path,
        ),
    )


@mcp.tool
def get_realm_agent(realm_id: str, slug: str) -> str:
    """Validate whether an exact realm-agent slug is a current resident that may boot."""
    return get_realm_agent_result(
        realm_id,
        slug,
        lambda artifact_path: _read_accepted_memory_artifact_data(
            str(realm_id or "").lower(),
            artifact_path,
        ),
    )


@mcp.tool
def preflight_realm_agent_governance_proposal(
    realm_id: str,
    proposal_artifact_id: str,
) -> str:
    """Read-only structural preflight for one exact proposed Constitution, charter, or registry."""
    normalized_realm = str(realm_id or "").lower()
    normalized_proposal = str(proposal_artifact_id or "").lower()

    def read_by_id(artifact_id: str) -> dict[str, Any]:
        is_proposal = artifact_id == normalized_proposal
        return _read_preflight_artifact_by_id(
            normalized_realm,
            artifact_id,
            (
                "read_proposal_by_id"
                if is_proposal
                else "read_submit_electorate_registry_by_id"
            ),
            artifact_path=None if is_proposal else "realm/agents/registry",
        )

    return preflight_realm_agent_governance_proposal_result(
        realm_id,
        proposal_artifact_id,
        read_by_id,
        lambda artifact_path: _read_preflight_accepted_artifact(
            normalized_realm,
            artifact_path,
        ),
    )


@mcp.tool
def admit_realm_agent(
    realm_id: str,
    candidate: RealmAgentAdmissionCandidateV1,
) -> RealmAgentAdmissionResponse:
    """Admit exactly one new realm agent through the OWNER-only atomic admission operation."""
    return admit_realm_agent_result(
        realm_id,
        candidate,
        api_base=ONTO_API_BASE,
        headers=_onto_headers,
        request=_request_with_canonical_auth,
        observability=_TOOL_OBSERVABILITY.get(),
    )


def _raise_clone_error(error: CloneToolError) -> None:
    from fastmcp.exceptions import ToolError

    raise ToolError(error.serialized())


@mcp.tool
def clone_object_to_realm(
    source_realm_id: str,
    source_object_id: str,
    target_realm_id: str,
    target_template_id: str,
) -> CloneObjectToRealmResult:
    """Clone one immediate source object into a target realm with no automatic write retry."""
    observability = _TOOL_OBSERVABILITY.get()
    correlation_id = str(observability["correlation_id"]) if observability else str(uuid.uuid4())
    try:
        headers = _onto_headers()
    except RuntimeError as exc:
        _raise_clone_error(clone_tool_error("unauthenticated", correlation_id))
        raise AssertionError from exc
    result = clone_object_to_realm_request(
        source_realm_id=source_realm_id,
        source_object_id=source_object_id,
        target_realm_id=target_realm_id,
        target_template_id=target_template_id,
        api_base=ONTO_API_BASE,
        headers=headers,
        invocation_correlation_id=correlation_id,
        request=_request_with_canonical_auth,
    )
    if isinstance(result, CloneToolError):
        _raise_clone_error(result)
    return result


@mcp.tool
def get_clone_object_to_realm_result(
    source_realm_id: str,
    source_object_id: str,
    target_realm_id: str,
) -> CloneObjectToRealmLookupResult:
    """Read the repeatable result of a prior cross-realm clone attempt without issuing a POST."""
    observability = _TOOL_OBSERVABILITY.get()
    correlation_id = str(observability["correlation_id"]) if observability else str(uuid.uuid4())
    try:
        headers = _onto_headers()
    except RuntimeError as exc:
        _raise_clone_error(clone_tool_error("unauthenticated", correlation_id))
        raise AssertionError from exc
    result = get_clone_object_to_realm_result_request(
        source_realm_id=source_realm_id,
        source_object_id=source_object_id,
        target_realm_id=target_realm_id,
        api_base=ONTO_API_BASE,
        headers=headers,
        invocation_correlation_id=correlation_id,
        request=_request_with_canonical_auth,
    )
    if isinstance(result, CloneToolError):
        _raise_clone_error(result)
    return result


@mcp.tool
def create_memory_artifact_draft(
    realm_id: str,
    artifact_path: str,
    artifact_kind: str,
    write_mode: str,
    body: str,
    summary: str,
    source_ref: str,
    targets: _MemoryArtifactTargets,
    supersedes_artifact_id: str | None = None,
    source_context: dict[str, Any] | None = None,
    review_destination: str | None = None,
    agent_principal: str = "",
) -> str:
    """Create a draft MemoryArtifact through the dedicated agent-memory artifact API."""
    if not realm_id or not realm_id.strip():
        return "Parameter 'realm_id' is required and cannot be empty."

    try:
        payload = _build_memory_artifact_create_payload(
            artifact_path=artifact_path,
            artifact_kind=artifact_kind,
            write_mode=write_mode,
            body=body,
            summary=summary,
            source_ref=source_ref,
            source_context=source_context,
            review_destination=review_destination,
            agent_principal=agent_principal,
            targets=targets,
            supersedes_artifact_id=supersedes_artifact_id,
        )
        data = _request_json(
            "POST",
            f"{ONTO_API_BASE}/realm/{realm_id.strip()}/agent-memory/artifact/draft",
            json_payload=payload,
            timeout=30,
        )
    except RuntimeError as exc:
        return str(exc)

    return _format_memory_artifact_record("Memory artifact draft created.", data)


@mcp.tool
def get_memory_artifact(realm_id: str, artifact_id: str) -> str:
    """Read one full MemoryArtifact by id through the dedicated artifact API."""
    if not realm_id or not realm_id.strip():
        return "Parameter 'realm_id' is required and cannot be empty."

    try:
        normalized_artifact_id = _normalize_uuid_text(artifact_id, "artifact_id")
        data = _request_json(
            "GET",
            f"{ONTO_API_BASE}/realm/{realm_id.strip()}/agent-memory/artifact/{normalized_artifact_id}",
            timeout=30,
        )
    except RuntimeError as exc:
        return str(exc)

    return _format_memory_artifact_record("Memory artifact loaded.", data)


@mcp.tool
def get_memory_artifact_by_path(realm_id: str, artifact_path: str) -> str:
    """Read the current accepted MemoryArtifact by realm-scoped artifact path."""
    if not realm_id or not realm_id.strip():
        return "Parameter 'realm_id' is required and cannot be empty."

    try:
        payload = _build_memory_artifact_path_payload(artifact_path)
        data = _request_json(
            "POST",
            f"{ONTO_API_BASE}/realm/{realm_id.strip()}/agent-memory/artifact/path",
            json_payload=payload,
            timeout=30,
        )
    except RuntimeError as exc:
        return str(exc)

    return _format_memory_artifact_record("Accepted memory artifact loaded by path.", data)


@mcp.tool
def get_own_memory_artifact_draft_by_path(realm_id: str, artifact_path: str, agent_principal: str) -> str:
    """Read the caller-owned draft/proposed MemoryArtifact by path using a selector-only principal."""
    if not realm_id or not realm_id.strip():
        return "Parameter 'realm_id' is required and cannot be empty."
    if not agent_principal or not agent_principal.strip():
        return "Parameter 'agent_principal' is required and cannot be empty for own draft/proposed path reads."

    try:
        payload = _build_memory_artifact_path_payload(artifact_path, agent_principal=agent_principal)
        data = _request_json(
            "POST",
            f"{ONTO_API_BASE}/realm/{realm_id.strip()}/agent-memory/artifact/own/path",
            json_payload=payload,
            timeout=30,
        )
    except RuntimeError as exc:
        return str(exc)

    return _format_memory_artifact_record("Own draft/proposed memory artifact loaded by path.", data)


@mcp.tool
def search_memory_artifacts(
    realm_id: str,
    artifact_kind: str = "",
    write_mode: str = "",
    artifact_path: str = "",
    review_destination: str = "",
    target_kind: str = "",
    target_id: str = "",
    query: str = "",
    first: int = 0,
    offset: int = 100,
) -> str:
    """Search accepted MemoryArtifacts with deterministic metadata and compact list output."""
    if not realm_id or not realm_id.strip():
        return "Parameter 'realm_id' is required and cannot be empty."

    try:
        payload = _build_memory_artifact_search_payload(
            artifact_kind=artifact_kind,
            write_mode=write_mode,
            artifact_path=artifact_path,
            review_destination=review_destination,
            target_kind=target_kind,
            target_id=target_id,
            query=query,
            first=first,
            offset=offset,
        )
        data = _request_json(
            "POST",
            f"{ONTO_API_BASE}/realm/{realm_id.strip()}/agent-memory/artifact/search",
            json_payload=payload,
            timeout=30,
        )
        page = _extract_memory_artifact_search_page(data)
    except RuntimeError as exc:
        return str(exc)

    return _format_memory_artifact_search_results(realm_id.strip(), page)


@mcp.tool
def update_memory_artifact_draft(
    realm_id: str,
    artifact_id: str,
    body: str | None = None,
    summary: str | None = None,
    review_destination: str | None = None,
    agent_principal: str = "",
    targets: _MemoryArtifactTargets | None = None,
) -> str:
    """Update a draft MemoryArtifact body, summary, review destination, or targets before acceptance."""
    if not realm_id or not realm_id.strip():
        return "Parameter 'realm_id' is required and cannot be empty."

    try:
        normalized_artifact_id = _normalize_uuid_text(artifact_id, "artifact_id")
        payload = _build_memory_artifact_update_payload(
            body=body,
            summary=summary,
            review_destination=review_destination,
            agent_principal=agent_principal,
            targets=targets,
        )
        data = _request_json(
            "POST",
            f"{ONTO_API_BASE}/realm/{realm_id.strip()}/agent-memory/artifact/{normalized_artifact_id}/draft",
            json_payload=payload,
            timeout=30,
        )
    except RuntimeError as exc:
        return str(exc)

    return _format_memory_artifact_record("Memory artifact draft updated.", data)


@mcp.tool
def append_memory_artifact(
    realm_id: str,
    artifact_id: str,
    body: str,
    source_ref: str,
    summary: str = "",
    source_context: dict[str, Any] | None = None,
    agent_principal: str = "",
) -> str:
    """Append an entry to an append-mode MemoryArtifact through the dedicated artifact API."""
    if not realm_id or not realm_id.strip():
        return "Parameter 'realm_id' is required and cannot be empty."

    try:
        normalized_artifact_id = _normalize_uuid_text(artifact_id, "artifact_id")
        payload = _build_memory_artifact_append_payload(
            body=body,
            source_ref=source_ref,
            summary=summary,
            source_context=source_context,
            agent_principal=agent_principal,
        )
        data = _request_json(
            "POST",
            f"{ONTO_API_BASE}/realm/{realm_id.strip()}/agent-memory/artifact/{normalized_artifact_id}/append",
            json_payload=payload,
            timeout=30,
        )
    except RuntimeError as exc:
        return str(exc)

    return _format_memory_artifact_record("Memory artifact appended.", data)


@mcp.tool
def submit_memory_artifact(realm_id: str, artifact_id: str) -> str:
    """Submit a draft MemoryArtifact to proposed status."""
    if not realm_id or not realm_id.strip():
        return "Parameter 'realm_id' is required and cannot be empty."

    try:
        normalized_artifact_id = _normalize_uuid_text(artifact_id, "artifact_id")
        data = _request_json(
            "POST",
            f"{ONTO_API_BASE}/realm/{realm_id.strip()}/agent-memory/artifact/{normalized_artifact_id}/submit",
            timeout=30,
        )
    except RuntimeError as exc:
        return str(exc)

    return _format_memory_artifact_record("Memory artifact submitted.", data)


@mcp.tool
def accept_memory_artifact(realm_id: str, artifact_id: str) -> str:
    """Accept a proposed MemoryArtifact, relying on backend authorization."""
    if not realm_id or not realm_id.strip():
        return "Parameter 'realm_id' is required and cannot be empty."

    try:
        normalized_artifact_id = _normalize_uuid_text(artifact_id, "artifact_id")
        data = _request_json(
            "POST",
            f"{ONTO_API_BASE}/realm/{realm_id.strip()}/agent-memory/artifact/{normalized_artifact_id}/accept",
            timeout=30,
        )
    except RuntimeError as exc:
        return str(exc)

    return _format_memory_artifact_record("Memory artifact accepted.", data)


@mcp.tool
def revoke_memory_artifact(realm_id: str, artifact_id: str) -> str:
    """Revoke a MemoryArtifact, relying on backend authorization and lifecycle rules."""
    if not realm_id or not realm_id.strip():
        return "Parameter 'realm_id' is required and cannot be empty."

    try:
        normalized_artifact_id = _normalize_uuid_text(artifact_id, "artifact_id")
        data = _request_json(
            "POST",
            f"{ONTO_API_BASE}/realm/{realm_id.strip()}/agent-memory/artifact/{normalized_artifact_id}/revoke",
            timeout=30,
        )
    except RuntimeError as exc:
        return str(exc)

    return _format_memory_artifact_record("Memory artifact revoked.", data)


@mcp.tool
def supersede_memory_artifact(
    realm_id: str,
    artifact_id: str,
    artifact_path: str,
    artifact_kind: str,
    write_mode: str,
    body: str,
    summary: str,
    source_ref: str,
    targets: _MemoryArtifactTargets,
    source_context: dict[str, Any] | None = None,
    review_destination: str | None = None,
    agent_principal: str = "",
) -> str:
    """Supersede an accepted replace-mode MemoryArtifact with a new accepted successor."""
    if not realm_id or not realm_id.strip():
        return "Parameter 'realm_id' is required and cannot be empty."

    try:
        normalized_artifact_id = _normalize_uuid_text(artifact_id, "artifact_id")
        payload = _build_memory_artifact_create_payload(
            artifact_path=artifact_path,
            artifact_kind=artifact_kind,
            write_mode=write_mode,
            body=body,
            summary=summary,
            source_ref=source_ref,
            source_context=source_context,
            review_destination=review_destination,
            agent_principal=agent_principal,
            targets=targets,
        )
        if payload["write_mode"] != "replace":
            raise RuntimeError("Parameter 'write_mode' for supersede must be 'replace'.")
        data = _request_json(
            "POST",
            f"{ONTO_API_BASE}/realm/{realm_id.strip()}/agent-memory/artifact/{normalized_artifact_id}/supersede",
            json_payload=payload,
            timeout=30,
        )
    except RuntimeError as exc:
        return str(exc)

    return _format_memory_artifact_record("Memory artifact superseded.", data)


@mcp.tool
def search_objects(
    realm_id: str | None = None,
    name_filter: str = "",
    template_uuid: str = "",
    comment_filter: str = "",
    load_all: bool = False,
    first: int = 0,
    offset: int = 100,
) -> str:
    """Search for objects in Onto by name, template, or comment with pagination support."""
    try:
        realm_id = _resolve_realm_id(realm_id)
        normalized_first = _normalize_non_negative_int(first, "first")
        normalized_offset = _normalize_positive_int(offset, "offset")
    except RuntimeError as exc:
        return str(exc)

    url = f"{ONTO_API_BASE}/realm/{realm_id}/entity/find/v2"

    def make_request(first: int, offset: int) -> tuple[list, bool]:
        payload: dict[str, Any] = {
            "name": name_filter,
            "comment": comment_filter,
            "metaFieldFilters": [],
            "pagination": {"first": first, "offset": offset},
        }
        if template_uuid:
            payload["metaEntityRequest"] = {"uuid": template_uuid}

        response_data = _request_json("POST", url, json_payload=payload, timeout=30)
        if not isinstance(response_data, list):
            raise RuntimeError(f"Expected list response, got: {type(response_data)}")

        flat_results: list = []
        for item in response_data:
            if isinstance(item, dict) and isinstance(item.get("entities"), list):
                flat_results.extend(item["entities"])
            else:
                flat_results.append(item)

        has_more = len(flat_results) == offset
        return flat_results, has_more

    all_objects: list = []
    current_first = normalized_first
    total_requests = 0
    max_requests = 100

    try:
        while total_requests < max_requests:
            total_requests += 1
            objects, has_more = make_request(current_first, normalized_offset)
            all_objects.extend(objects)
            safe_print(f"[objects] page first={current_first} count={len(objects)} total={len(all_objects)}")
            if not load_all or not has_more:
                break
            current_first += len(objects)
    except RuntimeError as exc:
        return str(exc)

    if not all_objects:
        return f"No objects found in realm {realm_id}."

    result_lines = [
        f"Found {len(all_objects)} objects matching the current filters in realm {realm_id}:",
        "",
    ]
    for index, obj in enumerate(all_objects[:50], 1):
        if not isinstance(obj, dict):
            result_lines.append(f"{index}. {obj}")
            result_lines.append("")
            continue
        result_lines.append(f"{index}. {obj.get('name', 'N/A')}")
        result_lines.append(f"   UUID: {obj.get('id', 'N/A')}")
        meta_entity = obj.get("metaEntity") or {}
        if isinstance(meta_entity, dict) and meta_entity.get("name"):
            result_lines.append(
                f"   Template: {meta_entity.get('name')} ({meta_entity.get('id', meta_entity.get('uuid', 'N/A'))})"
            )
        comment = obj.get("comment")
        if comment:
            display_comment = comment[:100] + "..." if len(comment) > 100 else comment
            result_lines.append(f"   Comment: {display_comment}")
        result_lines.append("")

    if len(all_objects) > 50:
        result_lines.append(f"... and {len(all_objects) - 50} more objects.")
    return "\n".join(result_lines)


@mcp.tool
def create_realm(name: str, comment: str = "") -> str:
    """Create a new workspace (realm)."""
    if not name or not name.strip():
        return "Parameter 'name' is required and cannot be empty."

    payload = {"name": name.strip(), "comment": comment or ""}
    try:
        data = _request_json("POST", f"{ONTO_API_BASE}/realm/", json_payload=payload, timeout=30)
    except RuntimeError as exc:
        return str(exc)

    result = [
        "Workspace created successfully.",
        f"ID: {data.get('id', 'N/A')}",
        f"Name: {data.get('name', 'N/A')}",
    ]
    if data.get("comment"):
        result.append(f"Comment: {data['comment']}")
    return "\n".join(result)


@mcp.tool
def update_realm(realm_id: str, name: str, comment: str = "") -> str:
    """Update an existing workspace (realm)."""
    if not realm_id or not realm_id.strip():
        return "Parameter 'realm_id' is required and cannot be empty."
    if not name or not name.strip():
        return "Parameter 'name' is required and cannot be empty."

    payload = {"id": realm_id.strip(), "name": name.strip(), "comment": comment or ""}
    try:
        data = _request_json("PUT", f"{ONTO_API_BASE}/realm", json_payload=payload, timeout=30)
    except RuntimeError as exc:
        return str(exc)

    return _format_status_response(f"Workspace {realm_id.strip()} updated.", data)


@mcp.tool
def delete_realm(realm_id: str) -> str:
    """Delete a workspace (realm) by ID."""
    if not realm_id or not realm_id.strip():
        return "Parameter 'realm_id' is required and cannot be empty."

    try:
        data = _request_json(
            "DELETE",
            f"{ONTO_API_BASE}/realm/{realm_id.strip()}",
            timeout=30,
        )
    except RuntimeError as exc:
        return str(exc)

    return _format_status_response(f"Workspace {realm_id.strip()} deleted.", data)


@mcp.tool
def save_template(realm_id: str, name: str, comment: str = "", template_id: str = "") -> str:
    """Create or update a template (meta entity) in a realm via saveMetaEntity upsert."""
    return _save_template_impl(realm_id=realm_id, name=name, comment=comment, template_id=template_id)


@mcp.tool
def create_template(realm_id: str, name: str, comment: str = "") -> str:
    """Create a new template (meta entity) in a specified realm."""
    return _save_template_impl(realm_id=realm_id, name=name, comment=comment)


@mcp.tool
def get_template(
    realm_id: str,
    template_id: str,
    include_children: bool = False,
    include_parents: bool = False,
    name: str = "",
) -> str:
    """Get a template (meta entity) by ID."""
    if not realm_id or not realm_id.strip():
        return "Parameter 'realm_id' is required and cannot be empty."
    if not template_id or not template_id.strip():
        return "Parameter 'template_id' is required and cannot be empty."

    query_params: dict[str, Any] = {
        "children": include_children,
        "parents": include_parents,
    }
    if name.strip():
        query_params["name"] = name.strip()

    try:
        data = _request_json(
            "GET",
            f"{ONTO_API_BASE}/realm/{realm_id.strip()}/meta/{template_id.strip()}",
            query_params=query_params,
            timeout=30,
        )
    except RuntimeError as exc:
        return str(exc)

    data = _unwrap_result_dict(data)
    if not isinstance(data, dict):
        return f"Unexpected response format: {type(data)}"

    lines = _format_template_summary("Template loaded successfully.", data).splitlines()
    describer_fields = data.get("describerFields")
    if isinstance(describer_fields, list):
        lines.append(f"Describer fields: {len(describer_fields)}")
    fields = data.get("fields")
    if isinstance(fields, list):
        lines.extend(_format_template_field_details(fields))
    return "\n".join(lines)


@mcp.tool
def delete_template(realm_id: str, template_id: str) -> str:
    """Delete a template (meta entity) by ID."""
    if not realm_id or not realm_id.strip():
        return "Parameter 'realm_id' is required and cannot be empty."
    if not template_id or not template_id.strip():
        return "Parameter 'template_id' is required and cannot be empty."

    try:
        data = _request_json(
            "DELETE",
            f"{ONTO_API_BASE}/realm/{realm_id.strip()}/meta",
            query_params={"id": template_id.strip()},
            timeout=30,
        )
    except RuntimeError as exc:
        return str(exc)

    return _format_status_response(f"Template {template_id.strip()} deleted.", data)


@mcp.tool
def link_template_to_parents(realm_id: str, child_template_id: str, parent_template_ids: list[str]) -> str:
    """Link a child template (meta entity) to one or more parent templates."""
    if not realm_id or not realm_id.strip():
        return "Parameter 'realm_id' is required and cannot be empty."
    if not child_template_id or not child_template_id.strip():
        return "Parameter 'child_template_id' is required and cannot be empty."
    if not parent_template_ids or not isinstance(parent_template_ids, list):
        return "Parameter 'parent_template_ids' must be a non-empty list."

    normalized_ids = [str(parent_id).strip() for parent_id in parent_template_ids if str(parent_id).strip()]
    if not normalized_ids:
        return "Parameter 'parent_template_ids' must contain at least one non-empty ID."

    try:
        data = _request_json(
            "PUT",
            f"{ONTO_API_BASE}/realm/{realm_id.strip()}/meta/child/{child_template_id.strip()}/parents/link",
            query_params={"parentsUuids": normalized_ids},
            timeout=30,
        )
    except RuntimeError as exc:
        return str(exc)

    return _format_status_response(
        f"Linked template {child_template_id.strip()} to {len(normalized_ids)} parent template(s).",
        data,
    )


@mcp.tool
def unlink_template_from_parents(realm_id: str, child_template_id: str, parent_template_ids: list[str]) -> str:
    """Unlink a child template (meta entity) from one or more parent templates."""
    if not realm_id or not realm_id.strip():
        return "Parameter 'realm_id' is required and cannot be empty."
    if not child_template_id or not child_template_id.strip():
        return "Parameter 'child_template_id' is required and cannot be empty."
    if not parent_template_ids or not isinstance(parent_template_ids, list):
        return "Parameter 'parent_template_ids' must be a non-empty list."

    normalized_ids = [str(parent_id).strip() for parent_id in parent_template_ids if str(parent_id).strip()]
    if not normalized_ids:
        return "Parameter 'parent_template_ids' must contain at least one non-empty ID."

    try:
        data = _request_json(
            "PUT",
            f"{ONTO_API_BASE}/realm/{realm_id.strip()}/meta/child/{child_template_id.strip()}/parents/unlink",
            query_params={"parentsUuids": normalized_ids},
            timeout=30,
        )
    except RuntimeError as exc:
        return str(exc)

    return _format_status_response(
        f"Unlinked template {child_template_id.strip()} from {len(normalized_ids)} parent template(s).",
        data,
    )


@mcp.tool
def create_entities_batch(realm_id: str, entities: list[dict]) -> str:
    """Create multiple entities in a realm in one batch."""
    return _save_entities_batch_impl(realm_id=realm_id, entities=entities)


@mcp.tool
def save_entity(
    realm_id: str,
    name: str,
    comment: str = "",
    entity_id: str = "",
    meta_entity_id: str = "",
) -> str:
    """Create or update an entity via saveEntity upsert semantics."""
    if not realm_id or not realm_id.strip():
        return "Parameter 'realm_id' is required and cannot be empty."
    if not name or not name.strip():
        return "Parameter 'name' is required and cannot be empty."

    payload = _build_entity_payload(
        name=name,
        comment=comment,
        entity_id=entity_id,
        meta_entity_id=meta_entity_id,
    )

    try:
        data = _request_json(
            "POST",
            f"{ONTO_API_BASE}/realm/{realm_id.strip()}/entity",
            json_payload=payload,
            timeout=30,
        )
    except RuntimeError as exc:
        return str(exc)

    if not isinstance(data, dict):
        return f"Entity saved, but response format is unexpected: {type(data)}"

    action = "Entity updated successfully." if entity_id.strip() else "Entity created successfully."
    lines = _format_entity_summary(action, data, fallback_name=name.strip()).splitlines()
    if not meta_entity_id.strip():
        lines.append("Meta entity: omitted from request; Onto may remove current classification.")
    return "\n".join(lines)


@mcp.tool
def save_entities_batch(realm_id: str, entities: list[dict]) -> str:
    """Create or update multiple entities in a realm in one batch."""
    return _save_entities_batch_impl(realm_id=realm_id, entities=entities)


@mcp.tool
def get_entity(
    realm_id: str,
    entity_id: str,
    related_diagrams: bool = False,
    related_entities: bool = False,
    with_empty_stickers: bool = False,
    name: str = "",
    provenance: bool = False,
) -> str:
    """Get an entity by ID, optionally with immediate provenance."""
    if not realm_id or not realm_id.strip():
        return "Parameter 'realm_id' is required and cannot be empty."
    if not entity_id or not entity_id.strip():
        return "Parameter 'entity_id' is required and cannot be empty."

    query_params: dict[str, Any] = {
        "relatedDiagrams": related_diagrams,
        "relatedEntities": related_entities,
        "withEmptyStickers": with_empty_stickers,
    }
    if name.strip():
        query_params["name"] = name.strip()
    if provenance:
        query_params["provenance"] = True

    try:
        data = _request_json(
            "GET",
            f"{ONTO_API_BASE}/realm/{realm_id.strip()}/entity/{entity_id.strip()}",
            query_params=query_params,
            timeout=30,
        )
    except RuntimeError as exc:
        return str(exc)

    provenance_output = _project_entity_provenance(data) if provenance else None
    entity_data = _unwrap_result_dict(data)
    if not isinstance(entity_data, dict):
        return f"Unexpected response format: {type(entity_data)}"

    lines = _format_entity_summary("Entity loaded successfully.", entity_data).splitlines()
    fields = entity_data.get("fields")
    field_lines = _format_entity_field_values(fields)
    if field_lines:
        lines.extend(field_lines)
    if related_diagrams and isinstance(entity_data.get("related_diagrams"), list):
        lines.append(f"Related diagrams: {len(entity_data['related_diagrams'])}")
    if related_entities and isinstance(entity_data.get("related_entities"), list):
        lines.extend(_format_related_entities(entity_data["related_entities"]))
    entity_text = "\n".join(lines)
    if not provenance:
        return entity_text
    return entity_text + "\n\nProvenance:\n" + json.dumps(provenance_output, ensure_ascii=False, indent=2)


@mcp.tool
def get_node_chat_messages(realm_id: str, node_id: str) -> str:
    """Read object/node chat messages for a node in a realm; this is not assistant chat."""
    if not realm_id or not realm_id.strip():
        return "Parameter 'realm_id' is required and cannot be empty."
    if not node_id or not node_id.strip():
        return "Parameter 'node_id' is required and cannot be empty."

    normalized_realm_id = realm_id.strip()
    normalized_node_id = node_id.strip()
    try:
        data = _request_json(
            "GET",
            f"{ONTO_API_BASE}/realm/{normalized_realm_id}/chat/{normalized_node_id}",
            timeout=30,
        )
        messages = _extract_node_chat_messages(data)
    except RuntimeError as exc:
        return str(exc)

    return _format_node_chat_messages(normalized_realm_id, normalized_node_id, messages)


@mcp.tool
def create_node_chat_message(realm_id: str, node_id: str, text: str) -> str:
    """Append an object/node chat message to a node in a realm; this is not assistant chat."""
    if not realm_id or not realm_id.strip():
        return "Parameter 'realm_id' is required and cannot be empty."
    if not node_id or not node_id.strip():
        return "Parameter 'node_id' is required and cannot be empty."
    if not text or not text.strip():
        return "Parameter 'text' is required and cannot be empty."

    normalized_realm_id = realm_id.strip()
    normalized_node_id = node_id.strip()
    payload = {"text": text.strip()}
    try:
        data = _request_json(
            "POST",
            f"{ONTO_API_BASE}/realm/{normalized_realm_id}/chat/{normalized_node_id}",
            json_payload=payload,
            timeout=30,
        )
    except RuntimeError as exc:
        return str(exc)

    return _format_status_response(
        f"Created object/node chat message for node {normalized_node_id} in realm {normalized_realm_id}.",
        data,
    )


@mcp.tool
def search_entities(
    realm_id: str | None = None,
    name_filter: str = "",
    meta_entity_id: str = "",
    comment_filter: str = "",
    include_inherited: bool = False,
    first: int = 0,
    offset: int = 100,
) -> str:
    """Search entities in Onto without related-meta expansion."""
    try:
        realm_id = _resolve_realm_id(realm_id)
        normalized_first = _normalize_non_negative_int(first, "first")
        normalized_offset = _normalize_positive_int(offset, "offset")
    except RuntimeError as exc:
        return str(exc)

    payload: dict[str, Any] = {
        "name": name_filter,
        "comment": comment_filter,
        "includeInherited": include_inherited,
        "metaFieldFilters": [],
        "pagination": {"first": normalized_first, "offset": normalized_offset},
    }
    if meta_entity_id.strip():
        payload["metaEntityRequest"] = {"uuid": meta_entity_id.strip()}

    try:
        data = _request_json(
            "POST",
            f"{ONTO_API_BASE}/realm/{realm_id}/entity/find",
            json_payload=payload,
            timeout=30,
        )
        entities = _extract_entities_from_search_response(data)
    except RuntimeError as exc:
        return str(exc)

    if not entities:
        return f"No entities found in realm {realm_id}."

    result_lines = [f"Found {len(entities)} entities in realm {realm_id}:", ""]
    for index, entity in enumerate(entities[:50], 1):
        result_lines.append(f"{index}. {entity.get('name', 'N/A')}")
        result_lines.append(f"   UUID: {entity.get('id', entity.get('uuid', 'N/A'))}")
        meta_entity = entity.get("metaEntity") or {}
        if isinstance(meta_entity, dict) and meta_entity.get("name"):
            result_lines.append(
                f"   Template: {meta_entity.get('name')} ({meta_entity.get('id', meta_entity.get('uuid', 'N/A'))})"
            )
        comment = entity.get("comment")
        if comment:
            display_comment = comment[:100] + "..." if len(comment) > 100 else comment
            result_lines.append(f"   Comment: {display_comment}")
        result_lines.append("")

    if len(entities) > 50:
        result_lines.append(f"... and {len(entities) - 50} more entities.")
    return "\n".join(result_lines)


@mcp.tool
def search_entities_by_fields(
    realm_id: str,
    field_filters: list[dict[str, Any]],
    meta_entity_id: str = "",
    name_filter: str = "",
    comment_filter: str = "",
    first: int = 0,
    offset: int = 100,
) -> str:
    """Search entities by field values. Use field_filters=[{"field_id": "...", "value": "..."}]; first is skip, offset is page size."""
    if not realm_id or not realm_id.strip():
        return "Parameter 'realm_id' is required and cannot be empty."
    if not isinstance(first, int) or isinstance(first, bool) or first < 0:
        return "Parameter 'first' must be a non-negative integer."
    if not isinstance(offset, int) or isinstance(offset, bool) or offset <= 0:
        return "Parameter 'offset' must be a positive integer page size. Use first=0 and offset=100 for the first page."

    try:
        normalized_field_filters = _normalize_field_filters(field_filters)
    except RuntimeError as exc:
        return str(exc)

    payload: dict[str, Any] = {
        "name": name_filter,
        "comment": comment_filter,
        "metaFieldFilters": normalized_field_filters,
        "pagination": {"first": first, "offset": offset},
    }
    if meta_entity_id.strip():
        payload["metaEntityRequest"] = {"uuid": meta_entity_id.strip()}

    try:
        data = _request_json(
            "POST",
            f"{ONTO_API_BASE}/realm/{realm_id.strip()}/entity/find/v2",
            json_payload=payload,
            timeout=30,
        )
        entities = _extract_entities_from_search_response(data)
    except RuntimeError as exc:
        return str(exc)

    return _format_entities_with_field_values("Found", realm_id.strip(), entities)


@mcp.tool
def search_entities_with_related_meta(
    realm_id: str | None = None,
    name_filter: str = "",
    meta_entity_id: str = "",
    comment_filter: str = "",
    include_inherited: bool = False,
    first: int = 0,
    offset: int = 100,
) -> str:
    """Search entities in Onto with related-meta expansion."""
    try:
        realm_id = _resolve_realm_id(realm_id)
        normalized_first = _normalize_non_negative_int(first, "first")
        normalized_offset = _normalize_positive_int(offset, "offset")
    except RuntimeError as exc:
        return str(exc)

    payload: dict[str, Any] = {
        "name": name_filter,
        "comment": comment_filter,
        "includeInherited": include_inherited,
        "metaFieldFilters": [],
        "pagination": {"first": normalized_first, "offset": normalized_offset},
    }
    if meta_entity_id.strip():
        payload["metaEntityRequest"] = {"uuid": meta_entity_id.strip()}

    try:
        data = _request_json(
            "POST",
            f"{ONTO_API_BASE}/realm/{realm_id}/entity/find/v2",
            json_payload=payload,
            timeout=30,
        )
        entities = _extract_entities_from_search_response(data)
    except RuntimeError as exc:
        return str(exc)

    if not entities:
        return f"No entities found in realm {realm_id}."

    result_lines = [f"Found {len(entities)} entities with related meta in realm {realm_id}:", ""]
    for index, entity in enumerate(entities[:50], 1):
        result_lines.append(f"{index}. {entity.get('name', 'N/A')}")
        result_lines.append(f"   UUID: {entity.get('id', entity.get('uuid', 'N/A'))}")
        meta_entity = entity.get("metaEntity") or {}
        if isinstance(meta_entity, dict) and meta_entity.get("name"):
            result_lines.append(
                f"   Template: {meta_entity.get('name')} ({meta_entity.get('id', meta_entity.get('uuid', 'N/A'))})"
            )
        fields_map = entity.get("fieldsMap")
        if isinstance(fields_map, dict):
            result_lines.append(f"   Related meta fields: {len(fields_map)}")
        result_lines.append("")

    if len(entities) > 50:
        result_lines.append(f"... and {len(entities) - 50} more entities.")
    return "\n".join(result_lines)


@mcp.tool
def delete_entity(realm_id: str, entity_ids: list[str], name: str = "") -> str:
    """Delete one or more entities by ID."""
    if not realm_id or not realm_id.strip():
        return "Parameter 'realm_id' is required and cannot be empty."
    if not entity_ids or not isinstance(entity_ids, list):
        return "Parameter 'entity_ids' must be a non-empty list."

    normalized_ids = [str(entity_id).strip() for entity_id in entity_ids if str(entity_id).strip()]
    if not normalized_ids:
        return "Parameter 'entity_ids' must contain at least one non-empty ID."

    query_params: dict[str, Any] = {"ids": normalized_ids}
    if name.strip():
        query_params["name"] = name.strip()

    try:
        data = _request_json(
            "DELETE",
            f"{ONTO_API_BASE}/realm/{realm_id.strip()}/entity",
            query_params=query_params,
            timeout=30,
        )
    except RuntimeError as exc:
        return str(exc)

    return _format_status_response(f"Deleted {len(normalized_ids)} entity(s).", data)


@mcp.tool
def create_relations_batch(realm_id: str, relations: list[Any]) -> BatchResult:
    """Create/update 1..100 relations between existing entities in one canonical POST.

    Pass raw canonical items unchanged: type, startRelatedEntity/endRelatedEntity
    (id and role), optional additionalProperties. Core classifies each item.
    Completed results preserve input order; SUCCESS does not imply a new insert.
    Never replay outcome_unknown automatically; earlier writes may have committed.
    Reverse-endpoint uniqueness and exactly-once execution are not guaranteed.
    """
    if not valid_realm_id(realm_id):
        raise batch_tool_error("INVALID_REQUEST", "Invalid batch request.")
    try:
        headers = _onto_headers()
    except RuntimeError:
        raise batch_tool_error("UNAUTHENTICATED", "Authentication is required.") from None
    observability = _TOOL_OBSERVABILITY.get()
    state = observability["batch_state"] if observability else BatchInvocation()
    return request_batch(
        realm_id=realm_id,
        relations=relations,
        api_base=ONTO_API_BASE,
        headers=headers,
        request=_request_with_canonical_auth,
        state=state,
    )


@mcp.tool
def create_relation(
    realm_id: str,
    start_entity_id: str,
    end_entity_id: str,
    relation_type_name: str,
    start_role: str = "",
    end_role: str = "",
    additional_properties: dict[str, Any] | None = None,
) -> str:
    """Create a relation between two entities."""
    if not realm_id or not realm_id.strip():
        return "Parameter 'realm_id' is required and cannot be empty."
    if not start_entity_id or not start_entity_id.strip():
        return "Parameter 'start_entity_id' is required and cannot be empty."
    if not end_entity_id or not end_entity_id.strip():
        return "Parameter 'end_entity_id' is required and cannot be empty."
    if not relation_type_name or not relation_type_name.strip():
        return "Parameter 'relation_type_name' is required and cannot be empty."

    payload = _build_entity_relation_payload(
        start_entity_id=start_entity_id,
        end_entity_id=end_entity_id,
        relation_type_name=relation_type_name,
        start_role=start_role,
        end_role=end_role,
        additional_properties=additional_properties,
    )

    try:
        data = _request_json(
            "POST",
            f"{ONTO_API_BASE}/realm/{realm_id.strip()}/entity/relation",
            json_payload=payload,
            timeout=30,
        )
    except RuntimeError as exc:
        return str(exc)

    return _format_status_response(
        f"Created relation '{relation_type_name.strip()}' from {start_entity_id.strip()} to {end_entity_id.strip()}.",
        data,
    )


@mcp.tool
def update_relation(
    realm_id: str,
    start_entity_id: str,
    end_entity_id: str,
    relation_type_name: str,
    start_role: str = "",
    end_role: str = "",
    additional_properties: dict[str, Any] | None = None,
) -> str:
    """Update a relation between two entities."""
    if not realm_id or not realm_id.strip():
        return "Parameter 'realm_id' is required and cannot be empty."
    if not start_entity_id or not start_entity_id.strip():
        return "Parameter 'start_entity_id' is required and cannot be empty."
    if not end_entity_id or not end_entity_id.strip():
        return "Parameter 'end_entity_id' is required and cannot be empty."
    if not relation_type_name or not relation_type_name.strip():
        return "Parameter 'relation_type_name' is required and cannot be empty."

    payload = _build_entity_relation_payload(
        start_entity_id=start_entity_id,
        end_entity_id=end_entity_id,
        relation_type_name=relation_type_name,
        start_role=start_role,
        end_role=end_role,
        additional_properties=additional_properties,
    )

    try:
        data = _request_json(
            "PUT",
            f"{ONTO_API_BASE}/realm/{realm_id.strip()}/entity/relation",
            json_payload=payload,
            timeout=30,
        )
    except RuntimeError as exc:
        return str(exc)

    return _format_status_response(
        f"Updated relation '{relation_type_name.strip()}' from {start_entity_id.strip()} to {end_entity_id.strip()}.",
        data,
    )


@mcp.tool
def delete_relation(
    realm_id: str,
    start_entity_id: str,
    end_entity_id: str,
    relation_type_name: str,
    name: str = "",
) -> str:
    """Delete a relation between two entities."""
    if not realm_id or not realm_id.strip():
        return "Parameter 'realm_id' is required and cannot be empty."
    if not start_entity_id or not start_entity_id.strip():
        return "Parameter 'start_entity_id' is required and cannot be empty."
    if not end_entity_id or not end_entity_id.strip():
        return "Parameter 'end_entity_id' is required and cannot be empty."
    if not relation_type_name or not relation_type_name.strip():
        return "Parameter 'relation_type_name' is required and cannot be empty."

    query_params: dict[str, Any] = {
        "startEntityId": start_entity_id.strip(),
        "endEntityId": end_entity_id.strip(),
        "relationTypeName": relation_type_name.strip(),
    }
    if name.strip():
        query_params["name"] = name.strip()

    try:
        data = _request_json(
            "DELETE",
            f"{ONTO_API_BASE}/realm/{realm_id.strip()}/entity/relation",
            query_params=query_params,
            timeout=30,
        )
    except RuntimeError as exc:
        return str(exc)

    return _format_status_response(
        f"Deleted relation '{relation_type_name.strip()}' from {start_entity_id.strip()} to {end_entity_id.strip()}.",
        data,
    )


@mcp.tool
def create_meta_relation(
    realm_id: str,
    start_meta_id: str,
    end_meta_id: str,
    relation_type_name: str,
    start_min: int = 0,
    start_max: int = 1,
    end_min: int = 0,
    end_max: int = 1,
    equal: bool = False,
) -> str:
    """Create a template/meta relation."""
    if not realm_id or not realm_id.strip():
        return "Parameter 'realm_id' is required and cannot be empty."
    if not start_meta_id or not start_meta_id.strip():
        return "Parameter 'start_meta_id' is required and cannot be empty."
    if not end_meta_id or not end_meta_id.strip():
        return "Parameter 'end_meta_id' is required and cannot be empty."
    if not relation_type_name or not relation_type_name.strip():
        return "Parameter 'relation_type_name' is required and cannot be empty."

    payload = _build_meta_relation_payload(
        start_meta_id=start_meta_id,
        end_meta_id=end_meta_id,
        relation_type_name=relation_type_name,
        start_min=start_min,
        start_max=start_max,
        end_min=end_min,
        end_max=end_max,
        equal=equal,
    )

    try:
        data = _request_json(
            "POST",
            f"{ONTO_API_BASE}/realm/{realm_id.strip()}/meta/relation",
            json_payload=payload,
            timeout=30,
        )
    except RuntimeError as exc:
        return str(exc)

    return _format_status_response(
        f"Created meta relation '{relation_type_name.strip()}' from {start_meta_id.strip()} to {end_meta_id.strip()}.",
        data,
    )


@mcp.tool
def update_meta_relation(
    realm_id: str,
    start_meta_id: str,
    end_meta_id: str,
    relation_type_name: str,
    start_min: int = 0,
    start_max: int = 1,
    end_min: int = 0,
    end_max: int = 1,
    equal: bool = False,
) -> str:
    """Update a template/meta relation."""
    if not realm_id or not realm_id.strip():
        return "Parameter 'realm_id' is required and cannot be empty."
    if not start_meta_id or not start_meta_id.strip():
        return "Parameter 'start_meta_id' is required and cannot be empty."
    if not end_meta_id or not end_meta_id.strip():
        return "Parameter 'end_meta_id' is required and cannot be empty."
    if not relation_type_name or not relation_type_name.strip():
        return "Parameter 'relation_type_name' is required and cannot be empty."

    payload = _build_meta_relation_payload(
        start_meta_id=start_meta_id,
        end_meta_id=end_meta_id,
        relation_type_name=relation_type_name,
        start_min=start_min,
        start_max=start_max,
        end_min=end_min,
        end_max=end_max,
        equal=equal,
    )

    try:
        data = _request_json(
            "PUT",
            f"{ONTO_API_BASE}/realm/{realm_id.strip()}/meta/relation",
            json_payload=payload,
            timeout=30,
        )
    except RuntimeError as exc:
        return str(exc)

    return _format_status_response(
        f"Updated meta relation '{relation_type_name.strip()}' from {start_meta_id.strip()} to {end_meta_id.strip()}.",
        data,
    )


@mcp.tool
def delete_meta_relation(
    realm_id: str,
    start_meta_id: str,
    end_meta_id: str,
    relation_type_name: str,
) -> str:
    """Delete a template/meta relation."""
    if not realm_id or not realm_id.strip():
        return "Parameter 'realm_id' is required and cannot be empty."
    if not start_meta_id or not start_meta_id.strip():
        return "Parameter 'start_meta_id' is required and cannot be empty."
    if not end_meta_id or not end_meta_id.strip():
        return "Parameter 'end_meta_id' is required and cannot be empty."
    if not relation_type_name or not relation_type_name.strip():
        return "Parameter 'relation_type_name' is required and cannot be empty."

    try:
        data = _request_json(
            "DELETE",
            f"{ONTO_API_BASE}/realm/{realm_id.strip()}/meta/relation",
            query_params={
                "startMetaId": start_meta_id.strip(),
                "endMetaId": end_meta_id.strip(),
                "relationTypeName": relation_type_name.strip(),
            },
            timeout=30,
        )
    except RuntimeError as exc:
        return str(exc)

    return _format_status_response(
        f"Deleted meta relation '{relation_type_name.strip()}' from {start_meta_id.strip()} to {end_meta_id.strip()}.",
        data,
    )


@mcp.tool
def save_entity_fields(realm_id: str, entity_id: str, fields: list[dict[str, Any]]) -> str:
    """Save fields on an entity, including template-derived fields linked by metaFieldUuid."""
    if not realm_id or not realm_id.strip():
        return "Parameter 'realm_id' is required and cannot be empty."
    if not entity_id or not entity_id.strip():
        return "Parameter 'entity_id' is required and cannot be empty."

    try:
        payload = _build_entity_fields_payload(fields)
    except RuntimeError as exc:
        return str(exc)

    try:
        data = _request_json(
            "PATCH",
            f"{ONTO_API_BASE}/realm/{realm_id.strip()}/entity/{entity_id.strip()}/fields",
            json_payload=payload,
            timeout=30,
        )
    except RuntimeError as exc:
        return str(exc)

    return _format_status_response(
        f"Saved {len(payload)} field(s) for entity {entity_id.strip()}.",
        data,
    )


@mcp.tool
def delete_entity_fields(realm_id: str, entity_id: str, field_ids: list[str]) -> str:
    """Delete one or more fields from an entity by field UUID."""
    if not realm_id or not realm_id.strip():
        return "Parameter 'realm_id' is required and cannot be empty."
    if not entity_id or not entity_id.strip():
        return "Parameter 'entity_id' is required and cannot be empty."

    try:
        normalized_field_ids = _normalize_non_empty_ids(field_ids, "field_ids")
    except RuntimeError as exc:
        return str(exc)

    try:
        data = _request_json(
            "DELETE",
            f"{ONTO_API_BASE}/realm/{realm_id.strip()}/entity/{entity_id.strip()}/fields",
            query_params={"fieldsUuids": normalized_field_ids},
            timeout=30,
        )
    except RuntimeError as exc:
        return str(exc)

    return _format_status_response(
        f"Deleted {len(normalized_field_ids)} field(s) from entity {entity_id.strip()}.",
        data,
    )


@mcp.tool
def save_template_fields(realm_id: str, template_id: str, fields: list[dict[str, Any]]) -> str:
    """Save fields on a template/meta entity through the confirmed meta fields endpoint."""
    if not realm_id or not realm_id.strip():
        return "Parameter 'realm_id' is required and cannot be empty."
    if not template_id or not template_id.strip():
        return "Parameter 'template_id' is required and cannot be empty."

    try:
        payload = _build_template_fields_payload(fields)
    except RuntimeError as exc:
        return str(exc)

    try:
        data = _request_json(
            "PATCH",
            f"{ONTO_API_BASE}/realm/{realm_id.strip()}/meta/{template_id.strip()}/fields",
            json_payload=payload,
            timeout=30,
        )
    except RuntimeError as exc:
        return str(exc)

    return _format_template_fields_summary(template_id.strip(), data)


@mcp.tool
def delete_template_fields(realm_id: str, template_id: str, field_ids: list[str]) -> str:
    """Delete one or more fields from a template/meta entity by field UUID."""
    if not realm_id or not realm_id.strip():
        return "Parameter 'realm_id' is required and cannot be empty."
    if not template_id or not template_id.strip():
        return "Parameter 'template_id' is required and cannot be empty."

    try:
        normalized_field_ids = _normalize_non_empty_ids(field_ids, "field_ids")
    except RuntimeError as exc:
        return str(exc)

    try:
        data = _request_json(
            "DELETE",
            f"{ONTO_API_BASE}/realm/{realm_id.strip()}/meta/{template_id.strip()}/fields",
            query_params={"fieldsIds": normalized_field_ids},
            timeout=30,
        )
    except RuntimeError as exc:
        return str(exc)

    return _format_status_response(
        f"Deleted {len(normalized_field_ids)} field(s) from template {template_id.strip()}.",
        data,
    )


@mcp.tool
def search_diagrams(
    realm_id: str,
    name_part: str = "",
    tag_ids: list[str] | None = None,
    first: int = 0,
    offset: int = 100,
) -> str:
    """List, search, and filter diagrams in a realm by name and context tags."""
    if not realm_id or not realm_id.strip():
        return "Parameter 'realm_id' is required and cannot be empty."

    try:
        normalized_page, normalized_size = _page_from_first_offset(first, offset)
        normalized_tag_ids = _normalize_non_empty_ids(tag_ids, "tag_ids") if tag_ids is not None else []
    except RuntimeError as exc:
        return str(exc)

    normalized_realm_id = realm_id.strip()
    payload = {"namePart": name_part.strip() if name_part else "", "tags": normalized_tag_ids}
    try:
        data = _request_json(
            "POST",
            f"{ONTO_API_BASE}/realm/{normalized_realm_id}/diagram/v2/page/{normalized_page}/size/{normalized_size}",
            json_payload=payload,
            timeout=30,
        )
    except RuntimeError as exc:
        return str(exc)

    return _format_diagram_page(data, normalized_realm_id)


@mcp.tool
def search_context_tags(realm_id: str, name_part: str = "", first: int = 0, offset: int = 100) -> str:
    """List and search realm context tags that can be assigned to diagrams."""
    if not realm_id or not realm_id.strip():
        return "Parameter 'realm_id' is required and cannot be empty."

    try:
        normalized_page, normalized_size = _page_from_first_offset(first, offset)
    except RuntimeError as exc:
        return str(exc)

    normalized_realm_id = realm_id.strip()
    normalized_name_part = name_part.strip() if name_part and name_part.strip() else "*"
    encoded_name_part = quote(normalized_name_part, safe="*")
    try:
        data = _request_json(
            "GET",
            f"{ONTO_API_BASE}/realm/{normalized_realm_id}/entity/tags/name/{encoded_name_part}/page/{normalized_page}/size/{normalized_size}",
            timeout=30,
        )
    except RuntimeError as exc:
        return str(exc)

    return _format_context_tag_page(data, normalized_realm_id)


@mcp.tool
def create_context_tag_from_object(realm_id: str, entity_id: str) -> str:
    """Mark an existing object/entity in a realm as a context tag without creating a duplicate object."""
    if not realm_id or not realm_id.strip():
        return "Parameter 'realm_id' is required and cannot be empty."
    if not entity_id or not entity_id.strip():
        return "Parameter 'entity_id' is required and cannot be empty."

    normalized_realm_id = realm_id.strip()
    normalized_entity_id = entity_id.strip()
    try:
        entity_data = _request_json(
            "GET",
            f"{ONTO_API_BASE}/realm/{normalized_realm_id}/entity/{normalized_entity_id}",
            query_params={"relatedDiagrams": False, "relatedEntities": False, "withEmptyStickers": False},
            timeout=30,
        )
        entity = _unwrap_result_dict(entity_data)
        if not isinstance(entity, dict):
            return f"Unexpected entity response format: {type(entity)}"

        name = str(entity.get("name", "")).strip()
        if not name:
            return "Cannot create context tag because existing entity name is missing."

        meta_entity = entity.get("metaEntity") if isinstance(entity.get("metaEntity"), dict) else {}
        meta_entity_id = meta_entity.get("id") or meta_entity.get("uuid")
        if not meta_entity_id:
            return "Cannot create context tag because existing entity template id is missing."

        payload = {
            "id": normalized_entity_id,
            "name": name,
            "comment": "" if entity.get("comment") is None else str(entity.get("comment")),
            "metaEntityId": str(meta_entity_id),
            "isTag": True,
        }
        data = _request_json(
            "POST",
            f"{ONTO_API_BASE}/realm/{normalized_realm_id}/entity",
            json_payload=payload,
            timeout=30,
        )
    except RuntimeError as exc:
        return str(exc)

    return _format_status_response(
        f"Created context tag from existing entity {normalized_entity_id} ({name}).",
        data,
    )


@mcp.tool
def add_diagram_tag(realm_id: str, diagram_id: str, tag_id: str) -> str:
    """Assign a context tag to a diagram using read-modify-write over the full tag list."""
    if not realm_id or not realm_id.strip():
        return "Parameter 'realm_id' is required and cannot be empty."
    if not diagram_id or not diagram_id.strip():
        return "Parameter 'diagram_id' is required and cannot be empty."
    if not tag_id or not tag_id.strip():
        return "Parameter 'tag_id' is required and cannot be empty."

    normalized_realm_id = realm_id.strip()
    normalized_diagram_id = diagram_id.strip()
    normalized_tag_id = tag_id.strip()
    try:
        diagram = _load_diagram_for_tag_update(normalized_realm_id, normalized_diagram_id)
        current_tag_ids = _extract_diagram_tag_ids(diagram)
        if normalized_tag_id in current_tag_ids:
            return (
                f"Diagram {normalized_diagram_id} already has context tag {normalized_tag_id}. "
                f"Final tag count: {len(current_tag_ids)}."
            )

        final_tag_ids = [*current_tag_ids, normalized_tag_id]
        payload = _build_diagram_update_payload(diagram, final_tag_ids)
        data = _request_json(
            "PUT",
            f"{ONTO_API_BASE}/realm/{normalized_realm_id}/diagram/v2/{normalized_diagram_id}",
            json_payload=payload,
            timeout=30,
        )
    except RuntimeError as exc:
        return str(exc)

    return _format_status_response(
        f"Added context tag {normalized_tag_id} to diagram {normalized_diagram_id}. Final tag count: {len(final_tag_ids)}.",
        data,
    )


@mcp.tool
def remove_diagram_tag(realm_id: str, diagram_id: str, tag_id: str) -> str:
    """Remove a context tag from a diagram using read-modify-write over the full tag list."""
    if not realm_id or not realm_id.strip():
        return "Parameter 'realm_id' is required and cannot be empty."
    if not diagram_id or not diagram_id.strip():
        return "Parameter 'diagram_id' is required and cannot be empty."
    if not tag_id or not tag_id.strip():
        return "Parameter 'tag_id' is required and cannot be empty."

    normalized_realm_id = realm_id.strip()
    normalized_diagram_id = diagram_id.strip()
    normalized_tag_id = tag_id.strip()
    try:
        diagram = _load_diagram_for_tag_update(normalized_realm_id, normalized_diagram_id)
        current_tag_ids = _extract_diagram_tag_ids(diagram)
        if normalized_tag_id not in current_tag_ids:
            return (
                f"Diagram {normalized_diagram_id} does not have context tag {normalized_tag_id}. "
                f"Final tag count: {len(current_tag_ids)}."
            )

        final_tag_ids = [existing_tag_id for existing_tag_id in current_tag_ids if existing_tag_id != normalized_tag_id]
        payload = _build_diagram_update_payload(diagram, final_tag_ids)
        data = _request_json(
            "PUT",
            f"{ONTO_API_BASE}/realm/{normalized_realm_id}/diagram/v2/{normalized_diagram_id}",
            json_payload=payload,
            timeout=30,
        )
    except RuntimeError as exc:
        return str(exc)

    return _format_status_response(
        f"Removed context tag {normalized_tag_id} from diagram {normalized_diagram_id}. Final tag count: {len(final_tag_ids)}.",
        data,
    )


@mcp.tool
def add_existing_nodes_to_diagram(realm_id: str, diagram_id: str, nodes: list[dict[str, Any]]) -> str:
    """Place existing nodes on a diagram as representations with coordinates in a realm; does not create new objects."""
    if not realm_id or not realm_id.strip():
        return "Parameter 'realm_id' is required and cannot be empty."
    if not diagram_id or not diagram_id.strip():
        return "Parameter 'diagram_id' is required and cannot be empty."

    try:
        representations = _build_existing_nodes_representations(nodes)
        data = _request_json(
            "POST",
            f"{ONTO_API_BASE}/realm/{realm_id.strip()}/diagram/v2/{diagram_id.strip()}"
            "/representation/create/existing_nodes/batch",
            json_payload={"representations": representations},
            timeout=30,
        )
    except RuntimeError as exc:
        return str(exc)

    return _format_existing_nodes_batch_result(diagram_id.strip(), data)


@mcp.tool
def create_existing_link_representation(
    realm_id: str,
    diagram_id: str,
    start_representation_id: str,
    end_representation_id: str,
    onto_nodes_link_type_name: str,
) -> str:
    """Create or resolve a diagram link representation; the backend may create the subject relation when absent."""
    parameters = (
        ("realm_id", realm_id),
        ("diagram_id", diagram_id),
        ("start_representation_id", start_representation_id),
        ("end_representation_id", end_representation_id),
        ("onto_nodes_link_type_name", onto_nodes_link_type_name),
    )
    for parameter_name, value in parameters:
        if not value or not value.strip():
            return f"Parameter '{parameter_name}' is required and cannot be empty."

    normalized_realm_id = realm_id.strip()
    normalized_diagram_id = diagram_id.strip()
    normalized_start_representation_id = start_representation_id.strip()
    normalized_end_representation_id = end_representation_id.strip()
    normalized_onto_nodes_link_type_name = onto_nodes_link_type_name.strip()
    try:
        data = _request_json(
            "POST",
            f"{ONTO_API_BASE}/realm/{normalized_realm_id}/diagram/v2/{normalized_diagram_id}"
            "/representation/link/existing",
            json_payload={
                "startRepresentationId": normalized_start_representation_id,
                "endRepresentationId": normalized_end_representation_id,
                "ontoNodesLinkTypeName": normalized_onto_nodes_link_type_name,
            },
            timeout=30,
        )
    except RuntimeError as exc:
        return str(exc)

    return (
        f"Link representation created or resolved on diagram {normalized_diagram_id}.\n"
        "The backend may create the subject relation when it is absent.\n"
        f"ID: {data.get('id', 'N/A')}\n"
        f"Start representation ID: {data.get('startRepresentationId', 'N/A')}\n"
        f"End representation ID: {data.get('endRepresentationId', 'N/A')}\n"
        f"Type: {data.get('type', 'N/A')}\n\n"
        "Response data:\n"
        f"{json.dumps(data, ensure_ascii=False, indent=2)}"
    )


@mcp.tool
def create_diagram(realm_id: str, name: str, comment: str = "") -> str:
    """Create a diagram in a realm through the confirmed diagram v2 endpoint."""
    if not realm_id or not realm_id.strip():
        return "Parameter 'realm_id' is required and cannot be empty."
    if not name or not name.strip():
        return "Parameter 'name' is required and cannot be empty."

    try:
        data = _request_json(
            "POST",
            f"{ONTO_API_BASE}/realm/{realm_id.strip()}/diagram/v2",
            query_params={
                "name": name.strip(),
                "comment": comment or "",
            },
            timeout=30,
        )
    except RuntimeError as exc:
        return str(exc)

    return _format_diagram_info_summary("Diagram created successfully.", data)


@mcp.tool
def get_diagram(realm_id: str, diagram_id: str) -> str:
    """Load a diagram and summarize its primary metadata and content counts."""
    if not realm_id or not realm_id.strip():
        return "Parameter 'realm_id' is required and cannot be empty."
    if not diagram_id or not diagram_id.strip():
        return "Parameter 'diagram_id' is required and cannot be empty."

    try:
        data = _request_json(
            "GET",
            f"{ONTO_API_BASE}/realm/{realm_id.strip()}/diagram/v2/{diagram_id.strip()}",
            timeout=30,
        )
    except RuntimeError as exc:
        return str(exc)

    return _format_get_diagram_summary(diagram_id.strip(), data)


@mcp.tool
def move_diagram_representations(
    realm_id: DiagramUUID,
    diagram_id: DiagramUUID,
    moves: DiagramMoves,
) -> dict[str, Any]:
    """Move existing diagram representations to absolute diagram coordinates in one batch."""
    url = f"{ONTO_API_BASE}/realm/{realm_id}/diagram/v2/{diagram_id}/representation/coordinates/batch"
    try:
        response = _request_with_canonical_auth(
            "POST", url, json={"moves": moves}, timeout=30, allow_redirects=False
        )
    except OAuthError:
        raise
    except _AuthenticationUnavailableError:
        return {"code": "UNAUTHORIZED", "message": "Core authentication is unavailable."}
    except (requests.exceptions.RequestException, RuntimeError):
        return diagram_move_unknown_outcome()

    try:
        body = strict_json(response.content)
    except RecursionError:
        return diagram_move_unknown_outcome()
    except (ValueError, TypeError):
        body = {}
    return move_result(response.status_code, body, moves)


@mcp.tool
def update_diagram(
    realm_id: str,
    diagram_id: str,
    name: str = "",
    comment: str = "",
    tag_ids: list[str] | None = None,
) -> str:
    """Update diagram metadata through the diagram v2 endpoint."""
    if not realm_id or not realm_id.strip():
        return "Parameter 'realm_id' is required and cannot be empty."
    if not diagram_id or not diagram_id.strip():
        return "Parameter 'diagram_id' is required and cannot be empty."

    payload: dict[str, Any] = {}
    if name.strip():
        payload["name"] = name.strip()
    if comment.strip():
        payload["comment"] = comment.strip()
    if tag_ids is not None:
        try:
            payload["tags"] = _normalize_non_empty_ids(tag_ids, "tag_ids")
        except RuntimeError as exc:
            return str(exc)

    if not payload:
        return "At least one of 'name', 'comment', or 'tag_ids' must be provided."

    try:
        data = _request_json(
            "PUT",
            f"{ONTO_API_BASE}/realm/{realm_id.strip()}/diagram/v2/{diagram_id.strip()}",
            json_payload=payload,
            timeout=30,
        )
    except RuntimeError as exc:
        return str(exc)

    return _format_status_response(
        f"Updated diagram {diagram_id.strip()}.",
        data,
    )


@mcp.tool
def delete_diagram(realm_id: str, diagram_id: str) -> str:
    """Delete a diagram by id."""
    if not realm_id or not realm_id.strip():
        return "Parameter 'realm_id' is required and cannot be empty."
    if not diagram_id or not diagram_id.strip():
        return "Parameter 'diagram_id' is required and cannot be empty."

    try:
        data = _request_json(
            "DELETE",
            f"{ONTO_API_BASE}/realm/{realm_id.strip()}/diagram/v2/{diagram_id.strip()}",
            timeout=30,
        )
    except RuntimeError as exc:
        return str(exc)

    return _format_status_response(
        f"Deleted diagram {diagram_id.strip()}.",
        data,
    )
