"""Deterministic JSONL/Parquet snapshot export and DuckDB rebuild utilities."""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from typing import Any

import duckdb

from invariant_miner.db import DEFAULT_SCHEMA_PATH, init_db

CANONICAL_TABLES = (
    "canonical_invariants",
    "invariant_cluster_links",
    "lean_bindings",
)

MINED_TABLES = (
    "repos",
    "mined_predicates",
    "invariant_clusters",
    "cluster_memberships",
)

TABLE_PRIMARY_KEYS: dict[str, tuple[str, ...]] = {
    "repos": ("repo_id",),
    "mined_predicates": ("predicate_id",),
    "invariant_clusters": ("cluster_id",),
    "cluster_memberships": ("cluster_id", "predicate_id"),
    "canonical_invariants": ("invariant_id",),
    "invariant_cluster_links": ("invariant_id", "cluster_id"),
    "lean_bindings": ("binding_id",),
}

# Columns excluded from git-tracked snapshots and stored in release embedding Parquet instead.
GIT_EXCLUDED_COLUMNS: dict[str, tuple[str, ...]] = {
    "mined_predicates": ("embedding_model", "embedding"),
    "invariant_clusters": ("centroid",),
    "canonical_invariants": ("embedding_model", "embedding"),
}

EMBEDDING_EXPORTS: tuple[tuple[str, str, tuple[str, ...], str], ...] = (
    (
        "mined_predicates",
        "mined_predicate_embeddings.parquet",
        ("predicate_id", "embedding_model", "embedding"),
        "embedding IS NOT NULL",
    ),
    (
        "invariant_clusters",
        "invariant_cluster_centroids.parquet",
        ("cluster_id", "centroid"),
        "centroid IS NOT NULL",
    ),
    (
        "canonical_invariants",
        "canonical_invariant_embeddings.parquet",
        ("invariant_id", "embedding_model", "embedding"),
        "embedding IS NOT NULL",
    ),
)


def _json_default(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def _table_columns(conn: duckdb.DuckDBPyConnection, table: str) -> list[str]:
    rows = conn.execute(f"PRAGMA table_info('{table}')").fetchall()
    return [row[1] for row in rows]


def export_snapshots(
    conn: duckdb.DuckDBPyConnection,
    data_dir: str | Path,
    embeddings_dir: str | Path | None = None,
) -> dict[str, Path]:
    """Export curated Tier 1 JSONL and mined Tier 2 Parquet snapshots deterministically.

    Float embedding vectors are omitted from git-tracked files and optionally written
    to `embeddings_dir` for GitHub Release distribution.
    """
    base = Path(data_dir)
    canonical_dir = base / "canonical"
    mined_dir = base / "mined"
    canonical_dir.mkdir(parents=True, exist_ok=True)
    mined_dir.mkdir(parents=True, exist_ok=True)

    outputs: dict[str, Path] = {}

    for table in CANONICAL_TABLES:
        cols = [
            col
            for col in _table_columns(conn, table)
            if col not in GIT_EXCLUDED_COLUMNS.get(table, ())
        ]
        order_by = ", ".join(TABLE_PRIMARY_KEYS[table])
        col_list = ", ".join(cols)
        rows = conn.execute(f"SELECT {col_list} FROM {table} ORDER BY {order_by}").fetchall()
        out_path = canonical_dir / f"{table}.jsonl"
        with out_path.open("w", encoding="utf-8") as fh:
            for row in rows:
                record = dict(zip(cols, row, strict=True))
                fh.write(
                    json.dumps(record, ensure_ascii=False, sort_keys=True, default=_json_default)
                )
                fh.write("\n")
        outputs[table] = out_path

    for table in MINED_TABLES:
        cols = [
            col
            for col in _table_columns(conn, table)
            if col not in GIT_EXCLUDED_COLUMNS.get(table, ())
        ]
        order_by = ", ".join(TABLE_PRIMARY_KEYS[table])
        col_list = ", ".join(cols)
        out_path = mined_dir / f"{table}.parquet"
        escaped = str(out_path).replace("'", "''")
        conn.execute(
            f"COPY (SELECT {col_list} FROM {table} ORDER BY {order_by}) "
            f"TO '{escaped}' (FORMAT PARQUET, COMPRESSION ZSTD)"
        )
        outputs[table] = out_path

    if embeddings_dir is not None:
        emb_base = Path(embeddings_dir)
        emb_base.mkdir(parents=True, exist_ok=True)
        for table, filename, cols, where_clause in EMBEDDING_EXPORTS:
            pk = TABLE_PRIMARY_KEYS[table][0]
            col_list = ", ".join(cols)
            out_path = emb_base / filename
            escaped = str(out_path).replace("'", "''")
            conn.execute(
                f"COPY (SELECT {col_list} FROM {table} WHERE {where_clause} ORDER BY {pk}) "
                f"TO '{escaped}' (FORMAT PARQUET, COMPRESSION ZSTD)"
            )
            outputs[f"{table}_embeddings"] = out_path

    return outputs


def _load_jsonl(conn: duckdb.DuckDBPyConnection, table: str, path: Path) -> int:
    if not path.is_file():
        return 0
    lines = [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if not lines:
        return 0
    records = [json.loads(line) for line in lines]
    cols = list(records[0].keys())
    placeholders = ", ".join("?" for _ in cols)
    col_list = ", ".join(cols)
    values = [[rec.get(c) for c in cols] for rec in records]
    conn.executemany(f"INSERT INTO {table} ({col_list}) VALUES ({placeholders})", values)
    return len(records)


def _load_parquet(conn: duckdb.DuckDBPyConnection, table: str, path: Path) -> int:
    if not path.is_file():
        return 0
    escaped = str(path).replace("'", "''")
    cols_row = conn.execute(f"DESCRIBE SELECT * FROM read_parquet('{escaped}')").fetchall()
    cols = [r[0] for r in cols_row]
    col_list = ", ".join(cols)
    conn.execute(
        f"INSERT INTO {table} ({col_list}) SELECT {col_list} FROM read_parquet('{escaped}')"
    )
    count = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
    return int(count[0]) if count else 0


def _hydrate_table_embeddings(
    conn: duckdb.DuckDBPyConnection,
    table: str,
    embeddings_dir: Path,
) -> None:
    """Hydrate vector columns for `table` before child FK tables are populated."""
    if table == "mined_predicates":
        mp_path = embeddings_dir / "mined_predicate_embeddings.parquet"
        if mp_path.is_file():
            escaped = str(mp_path).replace("'", "''")
            conn.execute(
                f"""
                UPDATE mined_predicates AS mp
                SET embedding_model = src.embedding_model,
                    embedding = src.embedding
                FROM read_parquet('{escaped}') AS src
                WHERE mp.predicate_id = src.predicate_id
                """
            )
    elif table == "invariant_clusters":
        ic_path = embeddings_dir / "invariant_cluster_centroids.parquet"
        if ic_path.is_file():
            escaped = str(ic_path).replace("'", "''")
            conn.execute(
                f"""
                UPDATE invariant_clusters AS ic
                SET centroid = src.centroid
                FROM read_parquet('{escaped}') AS src
                WHERE ic.cluster_id = src.cluster_id
                """
            )
    elif table == "canonical_invariants":
        ci_path = embeddings_dir / "canonical_invariant_embeddings.parquet"
        if ci_path.is_file():
            escaped = str(ci_path).replace("'", "''")
            conn.execute(
                f"""
                UPDATE canonical_invariants AS ci
                SET embedding_model = src.embedding_model,
                    embedding = src.embedding
                FROM read_parquet('{escaped}') AS src
                WHERE ci.invariant_id = src.invariant_id
                """
            )


def load_snapshots(
    conn: duckdb.DuckDBPyConnection,
    data_dir: str | Path,
    embeddings_dir: str | Path | None = None,
) -> dict[str, int]:
    """Load non-embedding snapshots in FK-safe order and optionally hydrate embeddings."""
    base = Path(data_dir)
    emb_base = Path(embeddings_dir) if embeddings_dir is not None else None
    counts: dict[str, int] = {}

    # Load and hydrate parent tables before child tables to satisfy DuckDB FK constraints
    # (DuckDB implements UPDATE as DELETE+INSERT, which rejects updates on referenced PKs).
    for table in MINED_TABLES:
        counts[table] = _load_parquet(conn, table, base / "mined" / f"{table}.parquet")
        if emb_base is not None:
            _hydrate_table_embeddings(conn, table, emb_base)

    for table in ("canonical_invariants", "invariant_cluster_links", "lean_bindings"):
        counts[table] = _load_jsonl(conn, table, base / "canonical" / f"{table}.jsonl")
        if emb_base is not None:
            _hydrate_table_embeddings(conn, table, emb_base)

    return counts


def rebuild_db(
    db_path: str | Path = ":memory:",
    data_dir: str | Path = Path("data"),
    schema_path: str | Path | None = None,
    embeddings_dir: str | Path | None = None,
) -> duckdb.DuckDBPyConnection:
    """Create a fresh DuckDB database from DDL and populate it from snapshots."""
    resolved_schema = Path(schema_path) if schema_path is not None else DEFAULT_SCHEMA_PATH
    conn = init_db(db_path=db_path, schema_path=resolved_schema)
    load_snapshots(conn, data_dir=data_dir, embeddings_dir=embeddings_dir)
    return conn
