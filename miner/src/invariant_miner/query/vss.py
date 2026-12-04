"""DuckDB VSS fixed-dimension projection materialization."""

from __future__ import annotations

import re
from typing import Any

import duckdb

_SQL_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _validate_sql_ident(name: str) -> str:
    if not isinstance(name, str) or not _SQL_IDENT_RE.fullmatch(name):
        raise ValueError(f"Invalid SQL identifier: {name!r}")
    return name


def materialize_vss_table(
    conn: duckdb.DuckDBPyConnection,
    source_table: str,
    dim: int,
    target_table: str | None = None,
    create_hnsw: bool = False,
) -> dict[str, Any]:
    """Materialize a fixed-dimension `FLOAT[dim]` projection table for DuckDB VSS HNSW."""
    if isinstance(dim, bool) or not isinstance(dim, int):
        raise TypeError(f"dim must be an integer, got {type(dim).__name__}")
    if dim <= 0:
        raise ValueError("dim must be positive")
    config: dict[str, tuple[str, str]] = {
        "canonical_invariants": ("invariant_id", "embedding"),
        "mined_predicates": ("predicate_id", "embedding"),
        "invariant_clusters": ("cluster_id", "centroid"),
    }
    if source_table not in config:
        raise ValueError(f"Unsupported source_table: {source_table}")

    pk_col, vec_col = config[source_table]
    dest = _validate_sql_ident(target_table if target_table is not None else f"{source_table}_vss_{dim}")
    idx_name = _validate_sql_ident(f"idx_{dest}_hnsw")

    conn.execute(f'DROP TABLE IF EXISTS "{dest}"')
    conn.execute(
        f"""
        CREATE TABLE "{dest}" (
            {pk_col} VARCHAR PRIMARY KEY,
            vec FLOAT[{dim}] NOT NULL
        )
        """
    )
    conn.execute(
        f"""
        INSERT INTO "{dest}" ({pk_col}, vec)
        SELECT {pk_col}, {vec_col}::FLOAT[{dim}]
        FROM {source_table}
        WHERE {vec_col} IS NOT NULL
          AND length({vec_col}) = {dim}
        """
    )

    row = conn.execute(f'SELECT COUNT(*) FROM "{dest}"').fetchone()
    row_count = int(row[0]) if row else 0

    hnsw_created = False
    hnsw_error: str | None = None
    if create_hnsw and row_count > 0:
        try:
            conn.execute("INSTALL vss")
            conn.execute("LOAD vss")
            conn.execute(
                f'CREATE INDEX "{idx_name}" ON "{dest}" USING HNSW (vec) WITH (metric = \'cosine\')'
            )
            hnsw_created = True
        except duckdb.Error as exc:
            hnsw_error = str(exc)

    return {
        "table": dest,
        "source_table": source_table,
        "dim": dim,
        "row_count": row_count,
        "hnsw_created": hnsw_created,
        "hnsw_error": hnsw_error,
    }
