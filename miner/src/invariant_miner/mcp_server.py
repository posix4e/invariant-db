"""Stdio JSON-RPC 2.0 MCP server exposing invariant-db tools to AI agents."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, TextIO

from invariant_miner.cli import _get_lean_template, _list_exceptions, _lookup_domain, _open_db
from invariant_miner.query import extract_code_signals, hybrid_query

SERVER_INFO = {
    "name": "invariant-db",
    "version": "0.1.0",
}

MCP_TOOLS: list[dict[str, Any]] = [
    {
        "name": "query_by_code",
        "description": "Suggest matching canonical invariants and empirical clusters from code, SQL DDL, or identifiers.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "code": {"type": "string", "description": "Source code, SQL DDL, or signature snippet."},
                "domain": {"type": "string", "description": "Optional domain filter (ledger, auth, workflow, allocation, consensus, storage)."},
                "structural_pattern": {"type": "string", "description": "Optional Layer 1 pattern filter."},
                "limit": {"type": "integer", "default": 8},
            },
            "required": ["code"],
        },
    },
    {
        "name": "lookup_domain",
        "description": "List canonical invariants and open empirical clusters for a software domain.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "domain": {"type": "string", "description": "Domain slug (e.g. ledger, auth, workflow, allocation, consensus, storage)."}
            },
            "required": ["domain"],
        },
    },
    {
        "name": "get_lean_template",
        "description": "Retrieve verified Lean 4 template definitions, imports, and inductive helpers.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {"type": "string", "description": "Canonical invariant_id or Lean symbol name."}
            },
            "required": ["target"],
        },
    },
    {
        "name": "list_exceptions",
        "description": "List common edge-case exceptions to check when enforcing invariants.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "domain": {"type": "string"},
                "structural_pattern": {"type": "string"},
            },
        },
    },
]


def handle_mcp_request(
    request: dict[str, Any],
    *,
    conn: Any,
    lean_dir: Path,
) -> dict[str, Any] | None:
    """Handle a single JSON-RPC 2.0 MCP message."""
    method = request.get("method")
    req_id = request.get("id")
    params = request.get("params") or {}

    if method == "notifications/initialized" or req_id is None:
        return None

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": SERVER_INFO,
            },
        }

    if method == "tools/list":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"tools": MCP_TOOLS},
        }

    if method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments") or {}
        try:
            if name == "query_by_code":
                code = str(arguments["code"])
                payload: Any = {
                    "signals": extract_code_signals(code),
                    "results": hybrid_query(
                        conn,
                        code,
                        domain=arguments.get("domain"),
                        structural_pattern=arguments.get("structural_pattern"),
                        limit=int(arguments.get("limit", 8)),
                    ),
                }
            elif name == "lookup_domain":
                payload = _lookup_domain(conn, str(arguments["domain"]))
            elif name == "get_lean_template":
                payload = _get_lean_template(conn, str(arguments["target"]), lean_dir)
            elif name == "list_exceptions":
                payload = _list_exceptions(
                    conn,
                    domain=arguments.get("domain"),
                    pattern=arguments.get("structural_pattern"),
                )
            else:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Unknown tool: {name}"},
                }
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(payload, indent=2)}],
                    "isError": False,
                },
            }
        except (KeyError, ValueError, TypeError) as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": f"Tool error: {exc}"}],
                    "isError": True,
                },
            }

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def serve_stdio(
    *,
    db_path: str | None,
    data_dir: Path,
    embeddings_dir: Path | None,
    lean_dir: Path,
    in_stream: TextIO | None = None,
    out_stream: TextIO | None = None,
) -> None:
    """Run line-delimited JSON-RPC 2.0 MCP loop over stdio."""
    reader = in_stream or sys.stdin
    writer = out_stream or sys.stdout
    conn = _open_db(db_path=db_path, data_dir=data_dir, embeddings_dir=embeddings_dir)
    try:
        for raw_line in reader:
            line = raw_line.strip()
            if not line:
                continue
            request = json.loads(line)
            response = handle_mcp_request(request, conn=conn, lean_dir=lean_dir)
            if response is not None:
                writer.write(json.dumps(response) + "\n")
                writer.flush()
    finally:
        conn.close()
