"""Stdio JSON-RPC 2.0 MCP server exposing invariant-db tools to AI agents.

One message per line on stdin, one response per line on stdout. No input line can stop
the server: every failure is answered with a JSON-RPC error or an `isError` tool result.

Error mapping:

* a line that is not JSON                                  -> -32700 (id null)
* JSON that is not a request object (array, number, ...)   -> -32600 (id null);
  JSON-RPC batches are not supported, as in MCP 2025-06-18
* unknown method                                           -> -32601
* `params` that is not an object, a missing/unknown tool
  name, `arguments` that is not an object                  -> -32602
* arguments that do not match the tool's `inputSchema`,
  and any exception raised while a tool runs               -> result with `isError: true`
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, TextIO

from invariant_miner._version import __version__
from invariant_miner.cli import (
    DEFAULT_QUERY_LIMIT,
    _get_lean_template,
    _list_exceptions,
    _lookup_domain,
    _open_db,
    query_by_code_payload,
)

SERVER_INFO = {
    "name": "invariant-db",
    "version": __version__,
}

# Protocol revisions this server implements, newest first. `initialize` answers with the
# client's requested revision when it is listed here and with the newest one otherwise.
SUPPORTED_PROTOCOL_VERSIONS = ("2025-06-18", "2024-11-05")
LATEST_PROTOCOL_VERSION = SUPPORTED_PROTOCOL_VERSIONS[0]

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

MAX_QUERY_LIMIT = 50

SERVER_INSTRUCTIONS = (
    "Offline lookup of software invariants and Lean 4 templates. query_by_code ranks "
    "lexically (identifier tokens, a concept lexicon, BM25): pass a focused snippet, not a "
    "whole file: scores are corrected for query length, so a few relevant lines inside a "
    "long file rarely reach the threshold. Scores are comparable across queries. When "
    "no_confident_match is true, "
    "treat the returned hits as weak leads or as 'nothing applies'."
)

MCP_TOOLS: list[dict[str, Any]] = [
    {
        "name": "query_by_code",
        "description": (
            "Suggest canonical invariants (Tier 1) and unmapped empirical clusters (Tier 2) "
            "for a code, SQL DDL or spec snippet. Lexical ranking only. The result carries "
            "`results` (each with `score`, `confident`, `matched_terms`), "
            "`no_confident_match` and `confidence_threshold`. A Tier 2 hit needs a higher "
            "score than `confidence_threshold` to be `confident`: read the flag."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "code": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Source code, SQL DDL, or signature snippet.",
                },
                "domain": {
                    "type": "string",
                    "description": "Only items in this domain (see lookup_domain).",
                },
                "structural_pattern": {
                    "type": "string",
                    "description": "Only items with this structural pattern, e.g. Conserved.",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": MAX_QUERY_LIMIT,
                    "default": DEFAULT_QUERY_LIMIT,
                    "description": "Maximum number of hits.",
                },
                "include_clusters": {
                    "type": "boolean",
                    "default": True,
                    "description": "Also rank unmapped Tier 2 clusters.",
                },
            },
            "required": ["code"],
            "additionalProperties": False,
        },
    },
    {
        "name": "lookup_domain",
        "description": (
            "List canonical invariants and unmapped empirical clusters for a domain. An "
            "unknown domain returns `found: false` and `known_domains`."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "domain": {"type": "string", "minLength": 1, "description": "Domain slug."}
            },
            "required": ["domain"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_lean_template",
        "description": (
            "Retrieve Lean 4 declarations, imports and inductive helpers bound to an "
            "invariant. No match returns `found: false` and `suggestions`."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Canonical invariant_id, Lean symbol, or Module.Symbol.",
                }
            },
            "required": ["target"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_exceptions",
        "description": "List the common exceptions recorded for canonical invariants.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "domain": {"type": "string", "description": "Only invariants in this domain."},
                "structural_pattern": {
                    "type": "string",
                    "description": "Only invariants with this structural pattern.",
                },
            },
            "additionalProperties": False,
        },
    },
]

_TOOLS_BY_NAME = {tool["name"]: tool for tool in MCP_TOOLS}
_JSON_TYPES: dict[str, type | tuple[type, ...]] = {
    "string": str,
    "integer": int,
    "boolean": bool,
}


class _LazyConnection:
    """Opens the database on first use, so a broken data directory fails a call, not the server."""

    def __init__(self, opener: Callable[[], Any]) -> None:
        self._opener = opener
        self._conn: Any = None

    def get(self) -> Any:
        if self._conn is None:
            self._conn = self._opener()
        return self._conn

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None


def validate_arguments(schema: dict[str, Any], arguments: dict[str, Any]) -> list[str]:
    """Check `arguments` against the subset of JSON Schema the tool schemas use."""
    problems: list[str] = []
    properties: dict[str, Any] = schema.get("properties", {})
    for name in schema.get("required", []):
        if name not in arguments:
            problems.append(f"missing required argument '{name}'")
    for name, value in arguments.items():
        spec = properties.get(name)
        if spec is None:
            if schema.get("additionalProperties") is False:
                problems.append(f"unknown argument '{name}'")
            continue
        expected = spec.get("type")
        py_type = _JSON_TYPES.get(expected)
        is_bool = isinstance(value, bool)
        if py_type is not None and (
            not isinstance(value, py_type) or (is_bool and expected != "boolean")
        ):
            problems.append(f"'{name}' must be of type {expected}, got {_json_type_name(value)}")
            continue
        if expected == "integer":
            if "minimum" in spec and value < spec["minimum"]:
                problems.append(f"'{name}' must be >= {spec['minimum']}, got {value}")
            if "maximum" in spec and value > spec["maximum"]:
                problems.append(f"'{name}' must be <= {spec['maximum']}, got {value}")
        if expected == "string" and len(value.strip()) < spec.get("minLength", 0):
            problems.append(f"'{name}' must not be empty")
    return problems


def _json_type_name(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    return "object"


def _error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def _result(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _tool_result(req_id: Any, text: str, *, is_error: bool) -> dict[str, Any]:
    return _result(req_id, {"content": [{"type": "text", "text": text}], "isError": is_error})


def _valid_id(value: Any) -> bool:
    return isinstance(value, (str, int)) and not isinstance(value, bool)


def _run_tool(name: str, arguments: dict[str, Any], *, conn: Any, lean_dir: Path) -> Any:
    db = conn.get() if isinstance(conn, _LazyConnection) else conn
    if name == "query_by_code":
        return query_by_code_payload(
            db,
            arguments["code"],
            domain=arguments.get("domain"),
            structural_pattern=arguments.get("structural_pattern"),
            include_clusters=arguments.get("include_clusters", True),
            limit=arguments.get("limit", DEFAULT_QUERY_LIMIT),
        )
    if name == "lookup_domain":
        return _lookup_domain(db, arguments["domain"])
    if name == "get_lean_template":
        return _get_lean_template(db, arguments["target"], lean_dir)
    if name == "list_exceptions":
        return _list_exceptions(
            db,
            domain=arguments.get("domain"),
            pattern=arguments.get("structural_pattern"),
        )
    raise KeyError(name)


def _handle_tools_call(
    req_id: Any, params: dict[str, Any], *, conn: Any, lean_dir: Path
) -> dict[str, Any]:
    name = params.get("name")
    if not isinstance(name, str):
        return _error(req_id, INVALID_PARAMS, "tools/call requires a string 'name'")
    tool = _TOOLS_BY_NAME.get(name)
    if tool is None:
        return _error(req_id, INVALID_PARAMS, f"Unknown tool: {name}")
    arguments = params.get("arguments")
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        return _error(req_id, INVALID_PARAMS, "'arguments' must be an object")

    problems = validate_arguments(tool["inputSchema"], arguments)
    if problems:
        return _tool_result(req_id, "Invalid arguments: " + "; ".join(problems), is_error=True)
    try:
        payload = _run_tool(name, arguments, conn=conn, lean_dir=lean_dir)
        text = json.dumps(payload, ensure_ascii=False)
    except Exception as exc:  # noqa: BLE001 - a tool failure must never stop the server
        detail = str(exc) or type(exc).__name__
        return _tool_result(req_id, f"Tool error ({type(exc).__name__}): {detail}", is_error=True)
    return _tool_result(req_id, text, is_error=False)


def handle_mcp_request(
    request: Any,
    *,
    conn: Any,
    lean_dir: Path,
) -> dict[str, Any] | None:
    """Handle one decoded JSON-RPC 2.0 message; return the response, or None for none.

    Never raises: anything unexpected becomes a JSON-RPC error response.
    """
    if not isinstance(request, dict):
        return _error(None, INVALID_REQUEST, "Invalid Request: expected a JSON object")

    has_id = "id" in request
    req_id = request.get("id")
    reply_id = req_id if _valid_id(req_id) else None
    method = request.get("method")

    if method is None and ("result" in request or "error" in request):
        return None  # a response to a request this server never sends
    if request.get("jsonrpc") != "2.0":
        return _error(reply_id, INVALID_REQUEST, "Invalid Request: 'jsonrpc' must be \"2.0\"")
    if not isinstance(method, str):
        return _error(reply_id, INVALID_REQUEST, "Invalid Request: 'method' must be a string")
    if not has_id:
        return None  # notification (notifications/initialized, notifications/cancelled, ...)
    if not _valid_id(req_id):
        return _error(None, INVALID_REQUEST, "Invalid Request: 'id' must be a string or integer")

    params = request.get("params")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        return _error(req_id, INVALID_PARAMS, "Invalid params: 'params' must be an object")

    try:
        if method == "initialize":
            requested = params.get("protocolVersion")
            version = (
                requested if requested in SUPPORTED_PROTOCOL_VERSIONS else LATEST_PROTOCOL_VERSION
            )
            return _result(
                req_id,
                {
                    "protocolVersion": version,
                    "capabilities": {"tools": {}},
                    "serverInfo": SERVER_INFO,
                    "instructions": SERVER_INSTRUCTIONS,
                },
            )
        if method == "ping":
            return _result(req_id, {})
        if method == "tools/list":
            return _result(req_id, {"tools": MCP_TOOLS})
        if method == "tools/call":
            return _handle_tools_call(req_id, params, conn=conn, lean_dir=lean_dir)
    except Exception as exc:  # noqa: BLE001 - no handler bug may reach the transport loop
        return _error(req_id, INTERNAL_ERROR, f"Internal error: {type(exc).__name__}: {exc}")

    return _error(req_id, METHOD_NOT_FOUND, f"Method not found: {method}")


def _read_lines(reader: Any) -> Iterator[str]:
    """Yield input lines, decoding bytes leniently so undecodable input cannot raise."""
    source = getattr(reader, "buffer", reader)
    for raw in source:
        yield raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw


def serve_stdio(
    *,
    db_path: str | None,
    data_dir: Path,
    embeddings_dir: Path | None,
    lean_dir: Path,
    in_stream: TextIO | None = None,
    out_stream: TextIO | None = None,
) -> None:
    """Run the line-delimited JSON-RPC 2.0 MCP loop until stdin closes."""
    reader = in_stream or sys.stdin
    writer = out_stream or sys.stdout
    conn = _LazyConnection(
        lambda: _open_db(db_path=db_path, data_dir=data_dir, embeddings_dir=embeddings_dir)
    )
    try:
        for raw_line in _read_lines(reader):
            line = raw_line.strip()
            if not line:
                continue
            try:
                request = json.loads(line)
            except (ValueError, RecursionError):
                response: dict[str, Any] | None = _error(None, PARSE_ERROR, "Parse error")
            else:
                try:
                    response = handle_mcp_request(request, conn=conn, lean_dir=lean_dir)
                except Exception as exc:  # noqa: BLE001 - one bad line must not end the loop
                    detail = f"Internal error: {type(exc).__name__}"
                    response = _error(None, INTERNAL_ERROR, detail)
            if response is None:
                continue
            try:
                writer.write(json.dumps(response) + "\n")
                writer.flush()
            except (BrokenPipeError, ValueError):
                return  # the client closed our stdout: nothing left to serve
    except KeyboardInterrupt:
        return
    finally:
        conn.close()
