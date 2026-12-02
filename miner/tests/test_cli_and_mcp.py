"""Tests for invariant-db CLI and stdio JSON-RPC 2.0 MCP server."""

import io
import json
from pathlib import Path

from invariant_miner.cli import main as cli_main
from invariant_miner.mcp_server import handle_mcp_request, serve_stdio
from invariant_miner.snapshots import rebuild_db

REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = REPO_ROOT / "data"
LEAN_DIR = REPO_ROOT / "lean"


def test_cli_query_lookup_template_and_exceptions(capsys) -> None:
    """CLI commands return structured JSON responses."""
    rc = cli_main(
        [
            "--data-dir",
            str(DATA_DIR),
            "--lean-dir",
            str(LEAN_DIR),
            "--json",
            "query-by-code",
            "--code",
            "fn transfer(from_balance: u64, amount: u64)",
        ]
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert "ledger" in out["signals"]["domain_hints"]
    assert len(out["results"]) > 0

    rc = cli_main(
        [
            "--data-dir",
            str(DATA_DIR),
            "--lean-dir",
            str(LEAN_DIR),
            "--json",
            "get-lean-template",
            "ClosedLedgerSpec",
        ]
    )
    assert rc == 0
    tpl = json.loads(capsys.readouterr().out)
    assert len(tpl["templates"]) == 1
    assert tpl["templates"][0]["lean_module"] == "InvariantDB.Domains.Ledger"
    assert "structure ClosedLedgerSpec" in (tpl["templates"][0]["lean_snippet"] or "")

    rc = cli_main(
        [
            "--data-dir",
            str(DATA_DIR),
            "--json",
            "list-exceptions",
            "--domain",
            "ledger",
        ]
    )
    assert rc == 0
    excs = json.loads(capsys.readouterr().out)
    assert len(excs) >= 2


def test_mcp_server_initialize_list_and_call() -> None:
    """MCP server handles initialize, tools/list, and tools/call over JSON-RPC 2.0."""
    conn = rebuild_db(":memory:", data_dir=DATA_DIR)
    try:
        init_resp = handle_mcp_request(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            conn=conn,
            lean_dir=LEAN_DIR,
        )
        assert init_resp is not None and init_resp["result"]["serverInfo"]["name"] == "invariant-db"

        list_resp = handle_mcp_request(
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            conn=conn,
            lean_dir=LEAN_DIR,
        )
        assert list_resp is not None
        names = {t["name"] for t in list_resp["result"]["tools"]}
        assert names == {"query_by_code", "lookup_domain", "get_lean_template", "list_exceptions"}

        call_resp = handle_mcp_request(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "lookup_domain", "arguments": {"domain": "ledger"}},
            },
            conn=conn,
            lean_dir=LEAN_DIR,
        )
        assert call_resp is not None and call_resp["result"]["isError"] is False
        body = json.loads(call_resp["result"]["content"][0]["text"])
        assert body["domain"] == "ledger"
        assert len(body["canonical_invariants"]) >= 2
    finally:
        conn.close()

    # Verify stdio loop reads line-delimited JSON-RPC messages
    stdin_buf = io.StringIO(
        json.dumps({"jsonrpc": "2.0", "id": 10, "method": "tools/list", "params": {}}) + "\n"
    )
    stdout_buf = io.StringIO()
    serve_stdio(
        db_path=None,
        data_dir=DATA_DIR,
        embeddings_dir=None,
        lean_dir=LEAN_DIR,
        in_stream=stdin_buf,
        out_stream=stdout_buf,
    )
    resp_line = json.loads(stdout_buf.getvalue().strip())
    assert resp_line["id"] == 10
    assert len(resp_line["result"]["tools"]) == 4
