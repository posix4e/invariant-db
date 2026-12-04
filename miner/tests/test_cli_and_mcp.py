"""Tests for the invariant-db CLI and the stdio JSON-RPC 2.0 MCP server."""

from __future__ import annotations

import io
import json
import queue
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import duckdb
import pytest

import invariant_miner
import invariant_miner.cli as cli_module
import invariant_miner.mcp_server as mcp_module
from invariant_miner.cli import build_parser
from invariant_miner.cli import main as cli_main
from invariant_miner.mcp_server import (
    LATEST_PROTOCOL_VERSION,
    MCP_TOOLS,
    SERVER_INFO,
    SUPPORTED_PROTOCOL_VERSIONS,
    handle_mcp_request,
    serve_stdio,
    validate_arguments,
)
from invariant_miner.sampler import GitHubSampler
from invariant_miner.snapshots import rebuild_db

REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = REPO_ROOT / "data"
LEAN_DIR = REPO_ROOT / "lean"
SKILL_MD = REPO_ROOT / "skills" / "invariant-db" / "SKILL.md"

BASE_ARGS = ["--data-dir", str(DATA_DIR), "--lean-dir", str(LEAN_DIR)]
LEDGER_SNIPPET = (
    "fn transfer(from_balance: u64, to_balance: u64, amount: u64) { "
    "assert!(from_balance >= amount); debit(from_account, amount); }"
)
UNRELATED_SNIPPET = (
    "function debounce(fn, ms) { let t; return (...a) => "
    "{ clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; }"
)


def run_cli(capsys, *args: str) -> tuple[int, str, str]:
    """Run the CLI in-process and return (exit code, stdout, stderr)."""
    capsys.readouterr()
    rc = cli_main([*BASE_ARGS, *args])
    captured = capsys.readouterr()
    return rc, captured.out, captured.err


def expect_error(
    rc: int, out: str, err: str, *, code: str | tuple[str, ...], exit_code: int
) -> dict[str, Any]:
    """A failure is a JSON error object on stderr, nothing on stdout, no traceback."""
    assert rc == exit_code
    assert out == ""
    assert "Traceback" not in err
    body = json.loads(err)["error"]
    assert body["code"] in ((code,) if isinstance(code, str) else code)
    assert body["message"]
    return body


class _ForbiddenStdin(io.StringIO):
    """A stdin that fails the test if anything tries to read it."""

    def read(self, *args: Any, **kwargs: Any) -> str:
        raise AssertionError("stdin was read without an explicit '-'")

    def isatty(self) -> bool:
        return False


# --------------------------------------------------------------------------- CLI


def test_cli_query_lookup_template_and_exceptions(capsys) -> None:
    """CLI commands return structured JSON responses, with or without --json."""
    rc, out, _ = run_cli(capsys, "--json", "query-by-code", "--code", LEDGER_SNIPPET)
    assert rc == 0
    report = json.loads(out)
    assert "ledger" in report["signals"]["domain_hints"]
    assert len(report["results"]) > 0
    assert report["no_confident_match"] is False
    assert report["results"][0]["confident"] is True
    assert isinstance(report["confidence_threshold"], float)

    rc, out, _ = run_cli(capsys, "get-lean-template", "ClosedLedgerSpec", "--json")
    assert rc == 0
    tpl = json.loads(out)
    assert tpl["found"] is True
    assert len(tpl["templates"]) >= 1
    assert all(t["lean_symbol"] == "ClosedLedgerSpec" for t in tpl["templates"])
    assert tpl["templates"][0]["lean_module"] == "InvariantDB.Domains.Ledger"
    assert "ClosedLedgerSpec" in (tpl["templates"][0]["lean_snippet"] or "")

    rc, out, _ = run_cli(capsys, "lookup-domain", "ledger")
    assert rc == 0
    domain = json.loads(out)
    assert domain["found"] is True and len(domain["canonical_invariants"]) >= 2
    assert "known_domains" not in domain


def test_cli_list_exceptions_is_json_without_the_json_flag(capsys) -> None:
    """`list-exceptions` used to print a Python repr unless --json was passed."""
    rc, out, _ = run_cli(capsys, "list-exceptions", "--domain", "ledger")
    assert rc == 0
    excs = json.loads(out)
    assert isinstance(excs, list) and len(excs) >= 2
    assert all("ledger" in item["domains"] for item in excs)

    rc, out_json, _ = run_cli(capsys, "list-exceptions", "--domain", "ledger", "--json")
    assert rc == 0 and json.loads(out_json) == excs


def test_cli_query_requires_an_explicit_source_and_never_reads_stdin_implicitly(
    capsys, monkeypatch
) -> None:
    monkeypatch.setattr(sys, "stdin", _ForbiddenStdin())
    expect_error(*run_cli(capsys, "query-by-code"), code="usage", exit_code=2)
    expect_error(
        *run_cli(capsys, "query-by-code", "--code", "a", "--file", "b"), code="usage", exit_code=2
    )


def test_cli_query_reads_stdin_only_when_asked(capsys, monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO(LEDGER_SNIPPET))
    rc, out, _ = run_cli(capsys, "query-by-code", "-")
    assert rc == 0
    from_stdin = json.loads(out)
    assert from_stdin["results"]

    snippet = tmp_path / "snippet.rs"
    snippet.write_text(LEDGER_SNIPPET, encoding="utf-8")
    rc, out, _ = run_cli(capsys, "query-by-code", "--file", str(snippet))
    assert rc == 0 and json.loads(out) == from_stdin


def test_cli_query_rejects_empty_queries_and_bad_limits(capsys) -> None:
    for empty in ("", "   \n\t"):
        expect_error(
            *run_cli(capsys, "query-by-code", "--code", empty), code="empty_query", exit_code=2
        )
    for bad in ("0", "-1", "abc"):
        expect_error(
            *run_cli(capsys, "query-by-code", "--code", "balance", "--limit", bad),
            code="usage",
            exit_code=2,
        )
    rc, out, _ = run_cli(capsys, "query-by-code", "--code", LEDGER_SNIPPET, "--limit", "2")
    assert rc == 0 and len(json.loads(out)["results"]) == 2


def test_cli_query_reports_no_confident_match_for_unrelated_code(capsys) -> None:
    rc, out, _ = run_cli(capsys, "query-by-code", "--code", UNRELATED_SNIPPET)
    assert rc == 0
    report = json.loads(out)
    assert report["no_confident_match"] is True
    assert all(hit["confident"] is False for hit in report["results"])

    rc, out, _ = run_cli(capsys, "query-by-code", "--code", LEDGER_SNIPPET, "--no-clusters")
    assert rc == 0
    assert {hit["tier"] for hit in json.loads(out)["results"]} == {"canonical"}


def test_cli_missing_db_is_an_error_not_a_silent_fallback(capsys, tmp_path: Path) -> None:
    missing = str(tmp_path / "nope.duckdb")
    for command in (["lookup-domain", "ledger"], ["query-by-code", "--code", "balance"], ["mcp"]):
        expect_error(*run_cli(capsys, "--db", missing, *command), code="db_not_found", exit_code=1)

    garbage = tmp_path / "garbage.duckdb"
    garbage.write_text("this is not a database", encoding="utf-8")
    expect_error(
        *run_cli(capsys, "--db", str(garbage), "lookup-domain", "ledger"),
        code="database_error",
        exit_code=1,
    )
    capsys.readouterr()
    rc = cli_main(["--data-dir", str(tmp_path / "no-data"), "lookup-domain", "ledger"])
    captured = capsys.readouterr()
    expect_error(rc, captured.out, captured.err, code="data_dir_not_found", exit_code=1)


def test_cli_rebuild_db_refuses_to_overwrite_without_force(capsys, tmp_path: Path) -> None:
    target = tmp_path / "catalog.duckdb"
    rc, out, _ = run_cli(capsys, "rebuild-db", str(target))
    assert rc == 0 and json.loads(out) == {"status": "ok", "db": str(target), "replaced": False}
    first_bytes = target.read_bytes()

    expect_error(*run_cli(capsys, "rebuild-db", str(target)), code="output_exists", exit_code=1)
    assert target.read_bytes() == first_bytes

    rc, out, _ = run_cli(capsys, "rebuild-db", str(target), "--force")
    assert rc == 0 and json.loads(out)["replaced"] is True
    assert not list(tmp_path.glob("*.tmp*"))

    rc, out, _ = run_cli(capsys, "--db", str(target), "lookup-domain", "ledger")
    assert rc == 0 and json.loads(out)["found"] is True


def test_cli_missing_and_malformed_inputs_are_json_errors(
    capsys, tmp_path: Path, monkeypatch
) -> None:
    nope = str(tmp_path / "nope")
    expect_error(
        *run_cli(capsys, "query-by-code", "--file", nope), code="file_not_found", exit_code=1
    )
    expect_error(
        *run_cli(capsys, "apply-cluster-labels", nope + ".json"), code="file_not_found", exit_code=1
    )
    expect_error(
        *run_cli(capsys, "export-snapshots", nope + ".duckdb"), code="db_not_found", exit_code=1
    )

    bad_json = tmp_path / "labels.json"
    bad_json.write_text("{not json", encoding="utf-8")
    # The label loader may report malformed JSON as JSONDecodeError or as its own ValueError.
    expect_error(
        *run_cli(capsys, "apply-cluster-labels", str(bad_json), "--dry-run"),
        code=("invalid_json", "invalid_input"),
        exit_code=1,
    )

    # `apply_cluster_labels` validates its input and raises ValueError: report it, do not crash,
    # and do not export anything.
    labels = tmp_path / "ok.json"
    labels.write_text("[]", encoding="utf-8")
    exported: list[Any] = []

    def reject(*_args: Any, **_kwargs: Any) -> dict[str, int]:
        raise ValueError("structural_hint 'NotAPattern' is not a known pattern")

    monkeypatch.setattr(cli_module, "apply_cluster_labels", reject)
    monkeypatch.setattr(cli_module, "export_snapshots", lambda *a, **k: exported.append(a))
    body = expect_error(
        *run_cli(capsys, "apply-cluster-labels", str(labels)), code="invalid_input", exit_code=1
    )
    assert "NotAPattern" in body["message"]
    assert exported == []


def test_cli_apply_cluster_labels_dry_run_does_not_export(
    capsys, tmp_path: Path, monkeypatch
) -> None:
    labels = tmp_path / "labels.json"
    labels.write_text("[]", encoding="utf-8")
    exported: list[Any] = []
    monkeypatch.setattr(cli_module, "export_snapshots", lambda *a, **k: exported.append(a))
    monkeypatch.setattr(cli_module, "apply_cluster_labels", lambda *a, **k: {"updated": 0})
    rc, out, _ = run_cli(capsys, "apply-cluster-labels", str(labels), "--dry-run")
    assert rc == 0 and json.loads(out) == {"status": "validated", "updated": 0}
    assert exported == []


def test_cli_unknown_domain_and_template_say_so(capsys) -> None:
    rc, out, _ = run_cli(capsys, "lookup-domain", "no_such_domain")
    assert rc == 0
    domain = json.loads(out)
    assert domain["found"] is False
    assert domain["canonical_invariants"] == [] and domain["unmapped_clusters"] == []
    assert "ledger" in domain["known_domains"]

    rc, out, _ = run_cli(capsys, "get-lean-template", "NoSuchSymbolAnywhere")
    assert rc == 0
    template = json.loads(out)
    assert template["found"] is False and template["templates"] == []
    assert isinstance(template["suggestions"], list)

    rc, out, _ = run_cli(capsys, "get-lean-template", "ClosedLedger")
    assert rc == 0
    assert "ClosedLedgerSpec" in json.loads(out)["suggestions"]


def test_cli_usage_errors_are_json(capsys) -> None:
    expect_error(*run_cli(capsys, "no-such-command"), code="usage", exit_code=2)
    capsys.readouterr()
    assert cli_main(["--help"]) == 0
    assert "invariant-db" in capsys.readouterr().out


def test_cli_help_and_skill_do_not_advertise_vector_retrieval() -> None:
    """Nothing in the CLI embeds a query, so neither the help nor the skill may claim it."""
    parser = build_parser()
    subparsers = next(a for a in parser._actions if hasattr(a, "choices") and a.choices)
    query_help = subparsers.choices["query-by-code"].format_help().lower()
    for claim in ("cosine", "dense", "vector"):
        assert claim not in query_help
    assert "does not embed" in " ".join(parser.format_help().split())

    skill = SKILL_MD.read_text(encoding="utf-8")
    for claim in ("cosine", "dense retrieval", "vector search", "LSA"):
        assert claim.lower() not in skill.lower()
    # The skill must not list mined languages or other corpus facts that drift with the data.
    for language in ("Solidity", "TypeScript", " Go,", "Dafny", "Verus"):
        assert language not in skill


def test_skill_documents_the_real_cli_flags_and_mcp_schemas() -> None:
    skill = SKILL_MD.read_text(encoding="utf-8")
    parser = build_parser()
    subparsers = next(a for a in parser._actions if hasattr(a, "choices") and a.choices)
    query_parser = subparsers.choices["query-by-code"]
    flags = {
        opt
        for action in query_parser._actions
        for opt in action.option_strings
        if opt.startswith("--") and opt not in {"--help", "--json"}
    }
    assert flags == {"--code", "--file", "--domain", "--pattern", "--limit", "--no-clusters"}
    for flag in flags:
        assert f"`{flag}" in skill or f" {flag} " in skill, f"SKILL.md does not mention {flag}"
    for command in ("query-by-code", "lookup-domain", "get-lean-template", "list-exceptions"):
        assert command in subparsers.choices and command in skill

    for tool in MCP_TOOLS:
        assert f"`{tool['name']}`" in skill
        for prop in tool["inputSchema"]["properties"]:
            assert f"`{prop}`" in skill, f"SKILL.md omits {tool['name']}.{prop}"
    assert "`structural_pattern`" in skill and "`--pattern`" in skill
    assert "no_confident_match" in skill


# --------------------------------------------------------------------------- MCP, in process


@pytest.fixture(scope="module")
def conn():
    connection = rebuild_db(":memory:", data_dir=DATA_DIR)
    yield connection
    connection.close()


def rpc(conn, message: Any) -> dict[str, Any] | None:
    return handle_mcp_request(message, conn=conn, lean_dir=LEAN_DIR)


def call_tool(conn, name: str, arguments: Any, req_id: int = 1) -> dict[str, Any]:
    response = rpc(
        conn,
        {
            "jsonrpc": "2.0",
            "id": req_id,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        },
    )
    assert response is not None and response["id"] == req_id
    return response


def test_mcp_server_initialize_list_and_call(conn) -> None:
    """MCP server handles initialize, tools/list, and tools/call over JSON-RPC 2.0."""
    init_resp = rpc(conn, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init_resp is not None and init_resp["result"]["serverInfo"]["name"] == "invariant-db"
    assert init_resp["result"]["capabilities"] == {"tools": {}}

    list_resp = rpc(conn, {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
    assert list_resp is not None
    names = {t["name"] for t in list_resp["result"]["tools"]}
    assert names == {"query_by_code", "lookup_domain", "get_lean_template", "list_exceptions"}

    call_resp = call_tool(conn, "lookup_domain", {"domain": "ledger"}, req_id=3)
    assert call_resp["result"]["isError"] is False
    body = json.loads(call_resp["result"]["content"][0]["text"])
    assert body["domain"] == "ledger" and body["found"] is True
    assert len(body["canonical_invariants"]) >= 2

    query = call_tool(conn, "query_by_code", {"code": LEDGER_SNIPPET, "limit": 3})
    payload = json.loads(query["result"]["content"][0]["text"])
    assert query["result"]["isError"] is False
    assert len(payload["results"]) == 3 and payload["no_confident_match"] is False

    canonical_only = call_tool(
        conn, "query_by_code", {"code": LEDGER_SNIPPET, "include_clusters": False}
    )
    tiers = {
        h["tier"] for h in json.loads(canonical_only["result"]["content"][0]["text"])["results"]
    }
    assert tiers == {"canonical"}

    exceptions = call_tool(conn, "list_exceptions", {"structural_pattern": "Conserved"})
    listed = json.loads(exceptions["result"]["content"][0]["text"])
    assert listed and all(item["structural_pattern"] == "Conserved" for item in listed)


def test_mcp_negotiates_protocol_version_and_answers_ping(conn) -> None:
    for version in SUPPORTED_PROTOCOL_VERSIONS:
        resp = rpc(
            conn,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": version},
            },
        )
        assert resp["result"]["protocolVersion"] == version
    for unsupported in ("1999-01-01", "2099-12-31", None, 7):
        resp = rpc(
            conn,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": unsupported},
            },
        )
        assert resp["result"]["protocolVersion"] == LATEST_PROTOCOL_VERSION
    assert LATEST_PROTOCOL_VERSION == max(SUPPORTED_PROTOCOL_VERSIONS)

    assert rpc(conn, {"jsonrpc": "2.0", "id": "p-1", "method": "ping"}) == {
        "jsonrpc": "2.0",
        "id": "p-1",
        "result": {},
    }


def test_mcp_protocol_errors_use_the_json_rpc_codes(conn) -> None:
    def code_of(message: Any) -> int:
        response = rpc(conn, message)
        assert response is not None and "result" not in response
        return response["error"]["code"]

    # Not a request object -> -32600 with a null id.
    for junk in (42, "text", None, True, [], [{"jsonrpc": "2.0", "id": 1, "method": "ping"}]):
        response = rpc(conn, junk)
        assert response == {
            "jsonrpc": "2.0",
            "id": None,
            "error": {"code": -32600, "message": response["error"]["message"]},
        }
    assert code_of({"id": 1, "method": "ping"}) == -32600  # no jsonrpc member
    assert code_of({"jsonrpc": "2.0", "id": 1, "method": 5}) == -32600
    assert code_of({"jsonrpc": "2.0", "id": None, "method": "ping"}) == -32600
    assert code_of({"jsonrpc": "2.0", "id": [1], "method": "ping"}) == -32600

    # params must be an object.
    assert code_of({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": ["x"]}) == -32602
    assert code_of({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": "x"}) == -32602
    # Unknown tool, missing tool name, non-object arguments.
    for params in (
        {"name": "nope", "arguments": {}},
        {"arguments": {}},
        {"name": 3},
        {"name": "lookup_domain", "arguments": "ledger"},
        {"name": "lookup_domain", "arguments": ["ledger"]},
    ):
        assert (
            code_of({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}) == -32602
        )
    assert code_of({"jsonrpc": "2.0", "id": 1, "method": "resources/list"}) == -32601

    # Notifications and stray responses get no reply.
    assert rpc(conn, {"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert rpc(conn, {"jsonrpc": "2.0", "method": "no/such/notification", "params": [1]}) is None
    assert rpc(conn, {"jsonrpc": "2.0", "id": 9, "result": {}}) is None


@pytest.mark.parametrize(
    ("tool", "arguments", "fragment"),
    [
        ("query_by_code", {}, "missing required argument 'code'"),
        ("query_by_code", {"code": 5}, "'code' must be of type string"),
        ("query_by_code", {"code": "   "}, "'code' must not be empty"),
        ("query_by_code", {"code": "x", "domain": ["ledger"]}, "'domain' must be of type string"),
        ("query_by_code", {"code": "x", "limit": -1}, "'limit' must be >= 1"),
        ("query_by_code", {"code": "x", "limit": 0}, "'limit' must be >= 1"),
        ("query_by_code", {"code": "x", "limit": 51}, "'limit' must be <= 50"),
        ("query_by_code", {"code": "x", "limit": "abc"}, "'limit' must be of type integer"),
        ("query_by_code", {"code": "x", "limit": True}, "'limit' must be of type integer"),
        ("query_by_code", {"code": "x", "limit": 2.5}, "'limit' must be of type integer"),
        ("query_by_code", {"code": "x", "include_clusters": "no"}, "must be of type boolean"),
        ("query_by_code", {"code": "x", "pattern": "Conserved"}, "unknown argument 'pattern'"),
        ("lookup_domain", {"domain": {"a": 1}}, "'domain' must be of type string"),
        ("get_lean_template", {"target": None}, "'target' must be of type string"),
        ("list_exceptions", {"structural_pattern": 1}, "must be of type string"),
    ],
)
def test_mcp_invalid_arguments_are_tool_errors(conn, tool, arguments, fragment) -> None:
    response = call_tool(conn, tool, arguments)
    assert response["result"]["isError"] is True
    text = response["result"]["content"][0]["text"]
    assert text.startswith("Invalid arguments:") and fragment in text


def test_mcp_tool_schemas_are_strict_and_bound_limit() -> None:
    for tool in MCP_TOOLS:
        schema = tool["inputSchema"]
        assert schema["type"] == "object" and schema["additionalProperties"] is False
        assert all(
            spec["type"] in {"string", "integer", "boolean"}
            for spec in schema["properties"].values()
        )
    limit = MCP_TOOLS[0]["inputSchema"]["properties"]["limit"]
    assert (limit["minimum"], limit["maximum"]) == (1, 50)
    assert validate_arguments(MCP_TOOLS[0]["inputSchema"], {"code": "x", "limit": 50}) == []


def test_mcp_exceptions_inside_a_tool_become_is_error_results(conn, monkeypatch) -> None:
    def boom(*_args: Any, **_kwargs: Any) -> Any:
        raise duckdb.Error("simulated database failure")

    monkeypatch.setattr(mcp_module, "_lookup_domain", boom)
    response = call_tool(conn, "lookup_domain", {"domain": "ledger"})
    assert response["result"]["isError"] is True
    assert "simulated database failure" in response["result"]["content"][0]["text"]

    def crash(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("unexpected")

    monkeypatch.setattr(mcp_module, "_list_exceptions", crash)
    response = call_tool(conn, "list_exceptions", {})
    assert response["result"]["isError"] is True

    # The server keeps answering afterwards.
    assert rpc(conn, {"jsonrpc": "2.0", "id": 5, "method": "ping"})["result"] == {}


def test_mcp_stdio_loop_survives_bad_lines_in_process() -> None:
    lines = [
        "not json at all",
        '{"jsonrpc": "2.0", "id": 1, "method": ',
        "",
        json.dumps({"jsonrpc": "2.0", "id": 10, "method": "tools/list", "params": {}}),
    ]
    stdout_buf = io.StringIO()
    serve_stdio(
        db_path=None,
        data_dir=DATA_DIR,
        embeddings_dir=None,
        lean_dir=LEAN_DIR,
        in_stream=io.StringIO("\n".join(lines) + "\n"),
        out_stream=stdout_buf,
    )
    responses = [json.loads(line) for line in stdout_buf.getvalue().splitlines()]
    assert [r.get("error", {}).get("code") for r in responses] == [-32700, -32700, None]
    assert responses[-1]["id"] == 10 and len(responses[-1]["result"]["tools"]) == 4


def test_mcp_broken_data_dir_fails_the_call_not_the_server(tmp_path: Path) -> None:
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
         "params": {"name": "lookup_domain", "arguments": {"domain": "ledger"}}},
        {"jsonrpc": "2.0", "id": 3, "method": "ping"},
    ]  # fmt: skip
    stdout_buf = io.StringIO()
    serve_stdio(
        db_path=None,
        data_dir=tmp_path / "missing-data",
        embeddings_dir=None,
        lean_dir=LEAN_DIR,
        in_stream=io.StringIO("".join(json.dumps(r) + "\n" for r in requests)),
        out_stream=stdout_buf,
    )
    responses = [json.loads(line) for line in stdout_buf.getvalue().splitlines()]
    assert len(responses[0]["result"]["tools"]) == 4
    assert responses[1]["result"]["isError"] is True
    assert responses[2] == {"jsonrpc": "2.0", "id": 3, "result": {}}


# --------------------------------------------------------------------------- MCP, real stdio pipes


class McpProcess:
    """`invariant-db mcp` as a child process, driven over real stdin/stdout pipes."""

    def __init__(self) -> None:
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "invariant_miner.cli", *BASE_ARGS, "mcp"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self._lines: queue.Queue[bytes | None] = queue.Queue()
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self) -> None:
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            self._lines.put(line)
        self._lines.put(None)

    def send_raw(self, line: bytes) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(line + b"\n")
        self.proc.stdin.flush()

    def read(self, timeout: float = 60.0) -> dict[str, Any]:
        line = self._lines.get(timeout=timeout)
        assert line is not None, f"server exited: {self.stderr_tail()}"
        return json.loads(line)

    def request(self, message: Any) -> dict[str, Any]:
        self.send_raw(json.dumps(message).encode("utf-8"))
        return self.read()

    def alive(self) -> bool:
        return self.proc.poll() is None

    def stderr_tail(self) -> str:
        if self.proc.poll() is None:
            return "(still running)"
        assert self.proc.stderr is not None
        return self.proc.stderr.read().decode("utf-8", errors="replace")[-2000:]

    def close(self) -> int:
        assert self.proc.stdin is not None
        self.proc.stdin.close()
        try:
            return self.proc.wait(timeout=30)
        finally:
            if self.proc.poll() is None:
                self.proc.kill()
            for stream in (self.proc.stdout, self.proc.stderr):
                if stream is not None:
                    stream.close()


def test_mcp_subprocess_stays_alive_through_malformed_input() -> None:
    """One bad line must never end the server (it used to exit 1 with a traceback)."""
    server = McpProcess()
    try:
        init = server.request(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2024-11-05", "capabilities": {}},
            }
        )
        assert init["result"]["protocolVersion"] == "2024-11-05"
        server.send_raw(b'{"jsonrpc":"2.0","method":"notifications/initialized"}')

        def tool_call(req_id: int, name: str, arguments: Any) -> bytes:
            message = {
                "jsonrpc": "2.0",
                "id": req_id,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            }
            return json.dumps(message).encode("utf-8")

        # (raw line, expected JSON-RPC error code or None, expect isError result)
        hostile: list[tuple[bytes, int | None, bool]] = [
            (b"hello world", -32700, False),
            (b'{"jsonrpc": "2.0", "id": 44, "method": ', -32700, False),
            (b"\xff\xfe\x00 not utf-8 \x80", -32700, False),
            (b"42", -32600, False),
            (b'[{"jsonrpc":"2.0","id":43,"method":"tools/list"}]', -32600, False),
            (
                b'{"jsonrpc":"2.0","id":5,"method":"tools/call","params":["query_by_code"]}',
                -32602,
                False,
            ),
            (tool_call(6, "nope", {}), -32602, False),
            (tool_call(7, "lookup_domain", "ledger"), -32602, False),
            (tool_call(8, "query_by_code", {"code": "x", "domain": ["ledger"]}), None, True),
            (tool_call(9, "query_by_code", {"code": "balance", "limit": -1}), None, True),
            (tool_call(10, "query_by_code", {"code": "balance", "limit": "abc"}), None, True),
            (tool_call(11, "lookup_domain", {"domain": {"a": 1}}), None, True),
            (tool_call(12, "query_by_code", {}), None, True),
            (b'{"jsonrpc":"2.0","id":13,"method":"resources/list"}', -32601, False),
        ]
        for raw, error_code, is_error in hostile:
            server.send_raw(raw)
            response = server.read()
            assert server.alive(), f"server died after {raw!r}: {server.stderr_tail()}"
            assert response["jsonrpc"] == "2.0"
            if error_code is not None:
                assert response["error"]["code"] == error_code, raw
            else:
                assert response["result"]["isError"] is is_error, raw

        assert server.request({"jsonrpc": "2.0", "id": 20, "method": "ping"})["result"] == {}
        listing = server.request({"jsonrpc": "2.0", "id": 21, "method": "tools/list"})
        assert listing["id"] == 21
        assert {t["name"] for t in listing["result"]["tools"]} == {
            "query_by_code",
            "lookup_domain",
            "get_lean_template",
            "list_exceptions",
        }

        good = server.request(
            {
                "jsonrpc": "2.0",
                "id": 22,
                "method": "tools/call",
                "params": {
                    "name": "query_by_code",
                    "arguments": {"code": LEDGER_SNIPPET, "limit": 2},
                },
            }
        )
        assert good["result"]["isError"] is False
        assert len(json.loads(good["result"]["content"][0]["text"])["results"]) == 2
        assert server.alive()
    finally:
        exit_code = server.close()
    assert exit_code == 0


def test_package_version_is_single_sourced() -> None:
    """Package version, MCP serverInfo, and sampler User-Agent share one version."""
    assert invariant_miner.__version__ == "0.3.0"
    assert SERVER_INFO["version"] == invariant_miner.__version__
    sampler = GitHubSampler(token="dummy")
    try:
        assert sampler.client.headers["user-agent"] == f"invariant-db-miner/{invariant_miner.__version__}"
    finally:
        sampler.close()
