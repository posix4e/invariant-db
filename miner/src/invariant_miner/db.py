"""DuckDB initialization helpers for invariant-db."""

from pathlib import Path

import duckdb

DEFAULT_SCHEMA_PATH = Path(__file__).resolve().parents[3] / "db" / "schema.sql"


def init_db(
    db_path: str | Path = ":memory:",
    schema_path: str | Path | None = None,
) -> duckdb.DuckDBPyConnection:
    """Open a DuckDB connection and apply the canonical schema DDL."""
    resolved_schema = Path(schema_path) if schema_path is not None else DEFAULT_SCHEMA_PATH
    if not resolved_schema.is_file():
        raise FileNotFoundError(f"Schema file not found: {resolved_schema}")

    conn = duckdb.connect(str(db_path))
    conn.execute(resolved_schema.read_text(encoding="utf-8"))
    return conn
