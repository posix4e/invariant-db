"""Build the data-release assets for one commit: DuckDB file, embedding Parquet, checksums.

Run by `.github/workflows/release.yml`. It can also be run locally to inspect what a release
would contain:

    python .github/workflows/scripts/build_release_assets.py \\
        --version v0.0.0-local --commit "$(git rev-parse HEAD)" --out-dir /tmp/release

Everything is derived from the git-tracked `data/` directory at the checked-out commit:

1. Embeddings are recomputed with the pipeline's own entry point
   (`harvest.embed_and_cluster_db`) on a scratch database. That function also re-clusters; the
   scratch clusters are thrown away, and only the predicate and canonical vectors are kept.
2. Cluster centroids are recomputed for the clusters in `data/` (unit-normalised mean of the
   member vectors, the formula `clustering.cluster_predicates` uses), so they match the curated
   cluster ids rather than whatever a fresh clustering run would produce.
3. The three Parquet files are written in the layout `snapshots.rebuild_db(embeddings_dir=...)`
   reads, and the release DuckDB file is rebuilt from `data/` plus those files.
4. `SHA256SUMS`, `release-manifest.json` and the release notes are generated from the result.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import sys
from importlib import metadata
from pathlib import Path

import duckdb
import numpy as np
from invariant_miner.harvest import embed_and_cluster_db
from invariant_miner.snapshots import (
    CANONICAL_TABLES,
    EMBEDDING_EXPORTS,
    MINED_TABLES,
    TABLE_PRIMARY_KEYS,
    rebuild_db,
)

TABLES = (*MINED_TABLES, *CANONICAL_TABLES)
VECTOR_COLUMNS = {
    "mined_predicates": "embedding",
    "invariant_clusters": "centroid",
    "canonical_invariants": "embedding",
}


def _table_counts(conn: duckdb.DuckDBPyConnection) -> dict[str, int]:
    return {
        table: int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]) for table in TABLES
    }


def _compute_vectors(data_dir: Path) -> dict[str, list[tuple]]:
    """Return the rows of each embedding table, keyed by source table name."""
    scratch = rebuild_db(":memory:", data_dir=data_dir)
    try:
        memberships = scratch.execute(
            "SELECT cluster_id, predicate_id FROM cluster_memberships ORDER BY 1, 2"
        ).fetchall()
        cluster_ids = [
            row[0]
            for row in scratch.execute(
                "SELECT cluster_id FROM invariant_clusters ORDER BY 1"
            ).fetchall()
        ]
        embed_and_cluster_db(scratch)
        predicates = scratch.execute(
            """
            SELECT predicate_id, embedding_model, embedding
            FROM mined_predicates
            WHERE embedding IS NOT NULL
            ORDER BY predicate_id
            """
        ).fetchall()
        canonicals = scratch.execute(
            """
            SELECT invariant_id, embedding_model, embedding
            FROM canonical_invariants
            WHERE embedding IS NOT NULL
            ORDER BY invariant_id
            """
        ).fetchall()
    finally:
        scratch.close()

    vector_of = {pid: np.asarray(vec, dtype=np.float32) for pid, _model, vec in predicates}
    members: dict[str, list[np.ndarray]] = {cid: [] for cid in cluster_ids}
    for cluster_id, predicate_id in memberships:
        if predicate_id in vector_of:
            members[cluster_id].append(vector_of[predicate_id])
    centroids: list[tuple] = []
    for cluster_id in cluster_ids:
        if not members[cluster_id]:
            continue
        centroid = np.stack(members[cluster_id]).mean(axis=0)
        norm = float(np.linalg.norm(centroid))
        if norm > 0:
            centroid = centroid / norm
        centroids.append((cluster_id, centroid.astype(np.float32).tolist()))

    return {
        "mined_predicates": predicates,
        "invariant_clusters": centroids,
        "canonical_invariants": canonicals,
    }


def _write_embedding_parquet(rows_by_table: dict[str, list[tuple]], out_dir: Path) -> list[Path]:
    """Write one Parquet file per entry of `EMBEDDING_EXPORTS`, in its column layout."""
    written: list[Path] = []
    stage = duckdb.connect(":memory:")
    try:
        for table, filename, columns, _where in EMBEDDING_EXPORTS:
            column_defs = ", ".join(
                f"{col} {'FLOAT[]' if col == VECTOR_COLUMNS[table] else 'VARCHAR'}"
                for col in columns
            )
            stage.execute(f"CREATE TABLE {table} ({column_defs})")
            rows = rows_by_table[table]
            if rows:
                placeholders = ", ".join("?" for _ in columns)
                stage.executemany(f"INSERT INTO {table} VALUES ({placeholders})", rows)
            out_path = out_dir / filename
            escaped = str(out_path).replace("'", "''")
            stage.execute(
                f"COPY (SELECT {', '.join(columns)} FROM {table} "
                f"ORDER BY {TABLE_PRIMARY_KEYS[table][0]}) "
                f"TO '{escaped}' (FORMAT PARQUET, COMPRESSION ZSTD)"
            )
            written.append(out_path)
    finally:
        stage.close()
    return written


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _release_notes(manifest: dict, checksums: dict[str, str]) -> str:
    tables = "\n".join(
        f"| `{table}` | {count:,} |" for table, count in manifest["table_rows"].items()
    )
    vectors = "\n".join(
        f"| `{table}.{info['column']}` | {info['rows']:,} | {info['dimensions']} |"
        for table, info in manifest["vectors"].items()
    )
    sums = "\n".join(f"{digest}  {name}" for name, digest in checksums.items())
    db_name = manifest["database"]
    return f"""\
Data release `{manifest["version"]}`, built by CI from commit `{manifest["commit"]}`.

Every asset is derived from the git-tracked `data/` directory at that commit, so the
catalog in this release is the catalog of that commit.

## Contents

| Table | Rows |
| --- | ---: |
{tables}

| Vector column | Rows with a vector | Dimensions |
| --- | ---: | ---: |
{vectors}

- `{db_name}`: the full database, vectors included. Open it with `duckdb {db_name}` or
  `invariant-db --db {db_name} <command>`.
- `*.parquet`: the vectors alone. Download them into a directory and pass
  `--embeddings-dir <dir>` to hydrate a database rebuilt from a git checkout.
- `release-manifest.json`: commit, row counts and the tool versions used for the build.
- `SHA256SUMS`: checksums of the files above, in `sha256sum --check` format.

The vectors come from embedding model `{manifest["embedding_model"]}`, a TF-IDF + SVD model
fitted on the predicates of this commit. The fitted model is not shipped: the vectors support
similarity between stored rows (see `db/queries.sql`), not embedding new query text.

## SHA-256

```text
{sums}
```
"""


def build(version: str, commit: str, data_dir: Path, out_dir: Path) -> dict:
    assets_dir = out_dir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)

    source = rebuild_db(":memory:", data_dir=data_dir)
    try:
        expected_counts = _table_counts(source)
    finally:
        source.close()

    rows_by_table = _compute_vectors(data_dir)
    parquet_files = _write_embedding_parquet(rows_by_table, assets_dir)

    db_path = assets_dir / f"invariant-db-{version}.duckdb"
    db_path.unlink(missing_ok=True)
    conn = rebuild_db(db_path, data_dir=data_dir, embeddings_dir=assets_dir)
    try:
        counts = _table_counts(conn)
        vectors = {}
        for table, column in VECTOR_COLUMNS.items():
            rows, dims = conn.execute(
                f"SELECT COUNT({column}), MAX(length({column})) FROM {table}"
            ).fetchone()
            vectors[table] = {"column": column, "rows": int(rows), "dimensions": int(dims or 0)}
        models = [
            row[0]
            for row in conn.execute(
                "SELECT DISTINCT embedding_model FROM mined_predicates "
                "WHERE embedding_model IS NOT NULL ORDER BY 1"
            ).fetchall()
        ]
        clustered = int(
            conn.execute("SELECT COUNT(DISTINCT cluster_id) FROM cluster_memberships").fetchone()[0]
        )
        conn.execute("CHECKPOINT")
    finally:
        conn.close()

    problems: list[str] = []
    if counts != expected_counts:
        problems.append(f"row counts differ from data/: {counts} != {expected_counts}")
    for table in ("mined_predicates", "canonical_invariants"):
        if vectors[table]["rows"] != counts[table]:
            problems.append(
                f"{table}: {vectors[table]['rows']} of {counts[table]} rows have a vector"
            )
    if vectors["invariant_clusters"]["rows"] != clustered:
        problems.append(
            f"invariant_clusters: {vectors['invariant_clusters']['rows']} centroids for "
            f"{clustered} clusters with members"
        )
    if len(models) != 1:
        problems.append(f"expected exactly one embedding model, found {models}")
    if problems:
        raise SystemExit("release build failed:\n  " + "\n  ".join(problems))

    manifest = {
        "version": version,
        "commit": commit,
        "database": db_path.name,
        "embedding_model": models[0],
        "table_rows": counts,
        "vectors": vectors,
        "built_with": {
            "python": platform.python_version(),
            **{
                pkg: metadata.version(pkg)
                for pkg in ("duckdb", "numpy", "scikit-learn", "invariant-miner")
            },
        },
    }
    manifest_path = assets_dir / "release-manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    asset_paths = sorted([db_path, manifest_path, *parquet_files], key=lambda p: p.name)
    checksums = {path.name: _sha256(path) for path in asset_paths}
    (assets_dir / "SHA256SUMS").write_text(
        "".join(f"{digest}  {name}\n" for name, digest in checksums.items()), encoding="utf-8"
    )
    (out_dir / "RELEASE_NOTES.md").write_text(_release_notes(manifest, checksums), encoding="utf-8")
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--version", required=True, help="Release tag, for example v0.2.0.")
    parser.add_argument("--commit", required=True, help="Full SHA of the commit being released.")
    parser.add_argument("--data-dir", default="data", help="Path to the git-tracked data/.")
    parser.add_argument("--out-dir", required=True, help="Receives assets/ and RELEASE_NOTES.md.")
    args = parser.parse_args(argv)

    manifest = build(args.version, args.commit, Path(args.data_dir), Path(args.out_dir))
    print(json.dumps(manifest, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
