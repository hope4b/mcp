"""Wire contract for a single diagram representation move batch."""

import re
import sys
from typing import Annotated

from pydantic import ConfigDict, Field, WithJsonSchema
from typing_extensions import TypedDict

DiagramUUID = Annotated[str, WithJsonSchema({"type": "string", "format": "uuid"})]
Coordinate = Annotated[
    int | float,
    WithJsonSchema(
        {
            "type": "number",
            "minimum": -sys.float_info.max,
            "maximum": sys.float_info.max,
        }
    ),
]


class DiagramMove(TypedDict):
    __pydantic_config__ = ConfigDict(extra="forbid", strict=True)

    representationId: DiagramUUID
    x: Coordinate
    y: Coordinate


DiagramMoves = Annotated[list[DiagramMove], Field(min_length=1)]
_UUID = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I
)

_REFUSAL_MESSAGES = {
    "INVALID_REQUEST": "Core rejected the move request.",
    "EMPTY_MOVES": "The move batch is empty.",
    "DUPLICATE_REPRESENTATION": "A representation occurs more than once in the move batch.",
    "INVALID_COORDINATES": "Core rejected the supplied coordinates.",
    "FORBIDDEN": "Core denied permission to move the representations.",
    "DIAGRAM_NOT_FOUND": "Core could not find the diagram.",
    "REPRESENTATION_NOT_FOUND": "Core could not find a representation on the diagram.",
    "SAVE_FAILED": "Core reported that it could not save the move batch.",
    "UNAUTHORIZED": "Core requires authentication.",
}


def _is_uuid(value):
    return isinstance(value, str) and _UUID.fullmatch(value) is not None


def _is_coordinate(value):
    return (
        type(value) in (int, float)
        and -sys.float_info.max <= value <= sys.float_info.max
    )


def _is_move(value):
    return (
        isinstance(value, dict)
        and value.keys() == {"representationId", "x", "y"}
        and _is_uuid(value["representationId"])
        and _is_coordinate(value["x"])
        and _is_coordinate(value["y"])
    )


def valid_arguments(arguments):
    return (
        isinstance(arguments, dict)
        and arguments.keys() == {"realm_id", "diagram_id", "moves"}
        and _is_uuid(arguments["realm_id"])
        and _is_uuid(arguments["diagram_id"])
        and isinstance(arguments["moves"], list)
        and bool(arguments["moves"])
        and all(_is_move(row) for row in arguments["moves"])
    )


def unknown_outcome():
    return {
        "outcome": "outcome_unknown",
        "message": "It is unknown whether Core saved the moves. MCP did not resend the batch automatically.",
    }


def _matches_requested_moves(saved, requested):
    if not isinstance(saved, list) or len(saved) != len(requested):
        return False
    if not all(_is_move(row) for row in saved):
        return False
    saved_ids = [row["representationId"].lower() for row in saved]
    return len(set(saved_ids)) == len(saved_ids) and saved_ids == [
        row["representationId"].lower() for row in requested
    ]


def move_result(status, body, requested):
    if status == 200:
        saved = body.get("moves")
        if _matches_requested_moves(saved, requested):
            return {"moves": saved}
    elif 400 <= status < 600:
        code = body.get("code")
        if status == 401 and code is None:
            code = "UNAUTHORIZED"
        if isinstance(code, str) and code in _REFUSAL_MESSAGES:
            # Core's code identifies the reason. Its free text may include unsafe diagnostics.
            result = {
                "http_status": status,
                "code": code,
                "message": _REFUSAL_MESSAGES[code],
            }
            index = body.get("index")
            if type(index) is int and index >= 0:
                result["index"] = index
            return result
    return unknown_outcome()
