"""DuckDB initialization and staging helpers for invariant-db."""

from collections.abc import Sequence
from pathlib import Path
from typing import Any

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


def stage_update(
    conn: duckdb.DuckDBPyConnection,
    *,
    temp_table: str,
    columns_ddl: str,
    rows: Sequence[Sequence[Any]],
    update_sql: str,
) -> None:
    """Stage `rows` into a temporary DuckDB table and execute `update_sql`."""
    if not rows:
        return
    conn.execute(f"CREATE TEMP TABLE IF NOT EXISTS {temp_table} ({columns_ddl})")
    conn.execute(f"DELETE FROM {temp_table}")
    placeholders = ", ".join("?" for _ in rows[0])
    conn.executemany(f"INSERT INTO {temp_table} VALUES ({placeholders})", rows)
    conn.execute(update_sql)
