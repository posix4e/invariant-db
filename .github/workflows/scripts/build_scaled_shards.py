"""Package an out-of-git scaled snapshot into deterministic ZSTD Parquet shards.

Reads a `data/` snapshot directory (`canonical/*.jsonl` and `mined/*.parquet`) plus an optional
`embeddings/` directory (`mined_predicate_embeddings.parquet`, `invariant_cluster_centroids.parquet`,
`canonical_invariant_embeddings.parquet`) and writes a reproducible, checksum-verified bundle:

    <out-dir>/
      canonical/
        canonical_invariants.jsonl
        invariant_cluster_links.jsonl
        lean_bindings.jsonl
      shards/
        repos-00000-of-00001.parquet
        mined_predicates-00000-of-00004.parquet
        ...
      embeddings/                # only when --embeddings-dir is supplied and has files
        mined_predicate_embeddings-00000-of-00007.parquet
        ...
      manifest.json
      SHA256SUMS

Usage
-----
Build a sharded bundle locally:

    python .github/workflows/scripts/build_scaled_shards.py \\
        --data-dir ../invariant-db-scaled/data \\
        --embeddings-dir ../invariant-db-scaled/embeddings \\
        --out-dir ../invariant-db-scaled/dist \\
        --dataset-version pilot-v1

Verify an existing bundle (checks `SHA256SUMS`, `manifest.json`, Parquet row/column/vector counts,
JSONL line counts, and unexpected extra files):

    python .github/workflows/scripts/build_scaled_shards.py \\
        --verify --out-dir ../invariant-db-scaled/dist

Standard `sha256sum` verification also works directly inside `<out-dir>`:

    (cd ../invariant-db-scaled/dist && sha256sum --check --strict SHA256SUMS)

External upload examples (run manually; this script never uploads anything):

- **GitHub Releases** (note: GitHub Releases uses a flat asset namespace; either upload a tar
  archive preserving subdirectories or upload individual shard files for smaller pilots):

      tar -cf invariant-db-scaled-pilot-v1.tar -C ../invariant-db-scaled/dist .
      gh release create scaled-pilot-v1 invariant-db-scaled-pilot-v1.tar \\
          ../invariant-db-scaled/dist/manifest.json \\
          ../invariant-db-scaled/dist/SHA256SUMS \\
          --title "Scaled snapshot pilot-v1"

- **Cloudflare R2** (S3-compatible API; preserves directory hierarchy):

      aws s3 sync ../invariant-db-scaled/dist s3://<bucket>/invariant-db/pilot-v1/ \\
          --endpoint-url "https://<account-id>.r2.cloudflarestorage.com" \\
          --delete

- **Hugging Face Hub** (dataset repository; preserves directory hierarchy):

      huggingface-cli upload <org>/invariant-db-scaled \\
          ../invariant-db-scaled/dist pilot-v1/ --repo-type dataset
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import shutil
from pathlib import Path
from typing import Any

import duckdb

from invariant_miner.snapshots import (
    CANONICAL_TABLES,
    EMBEDDING_EXPORTS,
    MINED_TABLES,
    TABLE_PRIMARY_KEYS,
    quote_sql_str,
)

FORMAT_VERSION = 1
DEFAULT_MAX_ROWS_PER_SHARD = 50_000
DEFAULT_MAX_EMBEDDING_ROWS_PER_SHARD = 25_000

_VECTOR_COLUMNS: dict[str, str] = {
    "mined_predicates": "embedding",
    "invariant_clusters": "centroid",
    "canonical_invariants": "embedding",
}
_MANAGED_SUBDIRS = ("canonical", "shards", "embeddings")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"expected integer, got {value!r}") from exc
    if number < 1:
        raise argparse.ArgumentTypeError(f"must be >= 1, got {number}")
    return number


def _shard_name(stem: str, index: int, total: int) -> str:
    width = max(5, len(str(total)))
    return f"{stem}-{index:0{width}d}-of-{total:0{width}d}.parquet"


def _is_safe_rel_path(rel_path: str) -> bool:
    if not rel_path or rel_path.startswith("/") or "\\" in rel_path:
        return False
    parts = Path(rel_path).parts
    return bool(parts) and all(part not in ("", ".", "..") for part in parts)


def _format_pk_value(row: tuple[Any, ...]) -> str:
    if len(row) == 1:
        return str(row[0])
    return "|".join(str(part) for part in row)


def _write_deterministic_shards(
    conn: duckdb.DuckDBPyConnection,
    *,
    source_parquet: Path,
    dest_dir: Path,
    out_root: Path,
    stem: str,
    pk_cols: tuple[str, ...],
    max_rows_per_shard: int,
    vector_col: str | None = None,
    model_col: str | None = None,
) -> dict[str, Any]:
    """Read `source_parquet`, sort deterministically by `pk_cols`, and write ZSTD shards."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    quoted_src = quote_sql_str(source_parquet)
    desc_rows = conn.execute(f"DESCRIBE SELECT * FROM read_parquet({quoted_src})").fetchall()
    columns = [str(row[0]) for row in desc_rows]
    col_types = {str(row[0]): str(row[1]) for row in desc_rows}
    for pk in pk_cols:
        if pk not in col_types:
            raise ValueError(f"{source_parquet}: missing primary key column {pk!r}")

    order_expr = ", ".join(pk_cols)
    col_list = ", ".join(columns)

    conn.execute("DROP TABLE IF EXISTS _shard_stage")
    conn.execute(
        f"CREATE TEMP TABLE _shard_stage AS "
        f"SELECT {col_list}, ROW_NUMBER() OVER (ORDER BY {order_expr}) AS _invariant_shard_rn "
        f"FROM read_parquet({quoted_src})"
    )

    total_rows = int(conn.execute("SELECT COUNT(*) FROM _shard_stage").fetchone()[0])
    shard_count = max(1, math.ceil(total_rows / max_rows_per_shard)) if total_rows else 1
    shards_meta: list[dict[str, Any]] = []

    for shard_idx in range(shard_count):
        offset = shard_idx * max_rows_per_shard
        hi = offset + max_rows_per_shard
        filename = _shard_name(stem, shard_idx, shard_count)
        shard_path = dest_dir / filename
        quoted_dst = quote_sql_str(shard_path)
        conn.execute(
            f"COPY ("
            f"  SELECT {col_list} FROM _shard_stage "
            f"  WHERE _invariant_shard_rn > {offset} AND _invariant_shard_rn <= {hi} "
            f"  ORDER BY _invariant_shard_rn"
            f") TO {quoted_dst} (FORMAT PARQUET, COMPRESSION ZSTD)"
        )
        shard_rows = max(0, min(max_rows_per_shard, total_rows - offset))
        min_pk: str | None = None
        max_pk: str | None = None
        if shard_rows > 0:
            pk_sql = ", ".join(pk_cols)
            first_row = conn.execute(
                f"SELECT {pk_sql} FROM _shard_stage WHERE _invariant_shard_rn = {offset + 1}"
            ).fetchone()
            last_row = conn.execute(
                f"SELECT {pk_sql} FROM _shard_stage "
                f"WHERE _invariant_shard_rn = {offset + shard_rows}"
            ).fetchone()
            if first_row is not None:
                min_pk = _format_pk_value(first_row)
            if last_row is not None:
                max_pk = _format_pk_value(last_row)

        rel_path = shard_path.relative_to(out_root).as_posix()
        shards_meta.append(
            {
                "path": rel_path,
                "rows": shard_rows,
                "bytes": shard_path.stat().st_size,
                "sha256": _sha256(shard_path),
                "min_pk": min_pk,
                "max_pk": max_pk,
            }
        )

    entry: dict[str, Any] = {
        "source_file": source_parquet.name,
        "primary_key": list(pk_cols),
        "columns": columns,
        "column_types": [col_types[c] for c in columns],
        "compression": "ZSTD",
        "max_rows_per_shard": max_rows_per_shard,
        "total_rows": total_rows,
        "shard_count": len(shards_meta),
        "total_bytes": sum(int(s["bytes"]) for s in shards_meta),
        "shards": shards_meta,
    }
    if vector_col is not None and vector_col in col_types:
        non_null, max_dim, min_dim = conn.execute(
            f"SELECT COUNT({vector_col}), MAX(length({vector_col})), MIN(length({vector_col})) "
            f"FROM _shard_stage WHERE {vector_col} IS NOT NULL"
        ).fetchone()
        entry["vector_column"] = vector_col
        entry["non_null_vectors"] = int(non_null or 0)
        entry["dimensions"] = int(max_dim or 0)
        entry["min_dimensions"] = int(min_dim or 0)
    if model_col is not None and model_col in col_types:
        models = [
            str(r[0])
            for r in conn.execute(
                f"SELECT DISTINCT {model_col} FROM _shard_stage "
                f"WHERE {model_col} IS NOT NULL ORDER BY 1"
            ).fetchall()
        ]
        entry["embedding_models"] = models

    conn.execute("DROP TABLE IF EXISTS _shard_stage")
    return entry


def _copy_canonical_jsonl(src: Path, dst: Path, out_root: Path) -> dict[str, Any]:
    """Copy a canonical JSONL file with normalized LF newlines and validate each JSON line."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    raw_lines = [
        line.strip() for line in src.read_text(encoding="utf-8").splitlines() if line.strip()
    ]
    for idx, line in enumerate(raw_lines, start=1):
        try:
            json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{src}:{idx}: invalid JSONL record: {exc}") from exc
    content = ("\n".join(raw_lines) + "\n") if raw_lines else ""
    dst.write_text(content, encoding="utf-8", newline="\n")
    return {
        "path": dst.relative_to(out_root).as_posix(),
        "rows": len(raw_lines),
        "bytes": dst.stat().st_size,
        "sha256": _sha256(dst),
    }


def build_shards(
    *,
    data_dir: Path,
    out_dir: Path,
    embeddings_dir: Path | None = None,
    max_rows_per_shard: int = DEFAULT_MAX_ROWS_PER_SHARD,
    max_embedding_rows_per_shard: int = DEFAULT_MAX_EMBEDDING_ROWS_PER_SHARD,
    dataset_version: str = "scaled-local",
) -> dict[str, Any]:
    """Package `data_dir` (+ optional `embeddings_dir`) into deterministic ZSTD shards."""
    if max_rows_per_shard < 1 or max_embedding_rows_per_shard < 1:
        raise ValueError("shard row limits must be >= 1")
    if not data_dir.is_dir():
        raise FileNotFoundError(f"data directory does not exist: {data_dir}")
    if embeddings_dir is not None and not embeddings_dir.is_dir():
        raise FileNotFoundError(f"embeddings directory does not exist: {embeddings_dir}")

    out_dir.mkdir(parents=True, exist_ok=True)
    for sub in _MANAGED_SUBDIRS:
        sub_path = out_dir / sub
        if sub_path.exists():
            shutil.rmtree(sub_path)

    canonical_meta: dict[str, Any] = {}
    for table in CANONICAL_TABLES:
        src = data_dir / "canonical" / f"{table}.jsonl"
        if not src.is_file():
            raise FileNotFoundError(f"missing canonical snapshot: {src}")
        canonical_meta[table] = _copy_canonical_jsonl(
            src, out_dir / "canonical" / f"{table}.jsonl", out_dir
        )

    tables_meta: dict[str, Any] = {}
    embeddings_meta: dict[str, Any] = {}

    conn = duckdb.connect(":memory:")
    try:
        # Single-threaded copy keeps Parquet row-group layout deterministic across runs.
        conn.execute("SET threads = 1")
        conn.execute("SET preserve_insertion_order = true")

        for table in MINED_TABLES:
            src = data_dir / "mined" / f"{table}.parquet"
            if not src.is_file():
                raise FileNotFoundError(f"missing mined snapshot: {src}")
            tables_meta[table] = _write_deterministic_shards(
                conn,
                source_parquet=src,
                dest_dir=out_dir / "shards",
                out_root=out_dir,
                stem=table,
                pk_cols=TABLE_PRIMARY_KEYS[table],
                max_rows_per_shard=max_rows_per_shard,
            )

        if embeddings_dir is not None:
            for table, filename, cols, _where in EMBEDDING_EXPORTS:
                src = embeddings_dir / filename
                if not src.is_file():
                    continue
                stem = Path(filename).stem
                model_col = "embedding_model" if "embedding_model" in cols else None
                embeddings_meta[table] = _write_deterministic_shards(
                    conn,
                    source_parquet=src,
                    dest_dir=out_dir / "embeddings",
                    out_root=out_dir,
                    stem=stem,
                    pk_cols=(TABLE_PRIMARY_KEYS[table][0],),
                    max_rows_per_shard=max_embedding_rows_per_shard,
                    vector_col=_VECTOR_COLUMNS[table],
                    model_col=model_col,
                )
    finally:
        conn.close()

    total_shard_files = sum(t["shard_count"] for t in tables_meta.values()) + sum(
        e["shard_count"] for e in embeddings_meta.values()
    )
    total_payload_bytes = (
        sum(int(c["bytes"]) for c in canonical_meta.values())
        + sum(int(t["total_bytes"]) for t in tables_meta.values())
        + sum(int(e["total_bytes"]) for e in embeddings_meta.values())
    )

    manifest: dict[str, Any] = {
        "format_version": FORMAT_VERSION,
        "dataset_version": dataset_version,
        "compression": "ZSTD",
        "max_rows_per_shard": max_rows_per_shard,
        "max_embedding_rows_per_shard": max_embedding_rows_per_shard,
        "canonical": canonical_meta,
        "tables": tables_meta,
        "embeddings": embeddings_meta,
        "summary": {
            "canonical_files": len(canonical_meta),
            "table_shards": sum(t["shard_count"] for t in tables_meta.values()),
            "embedding_shards": sum(e["shard_count"] for e in embeddings_meta.values()),
            "total_shard_files": total_shard_files,
            "total_payload_bytes": total_payload_bytes,
            "table_rows": {tbl: meta["total_rows"] for tbl, meta in tables_meta.items()},
            "canonical_rows": {tbl: meta["rows"] for tbl, meta in canonical_meta.items()},
            "embedding_rows": {tbl: meta["total_rows"] for tbl, meta in embeddings_meta.items()},
        },
    }

    manifest_path = out_dir / "manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )

    checksum_entries: dict[str, str] = {"manifest.json": _sha256(manifest_path)}
    for entry in canonical_meta.values():
        checksum_entries[entry["path"]] = entry["sha256"]
    for table_entry in (*tables_meta.values(), *embeddings_meta.values()):
        for shard in table_entry["shards"]:
            checksum_entries[shard["path"]] = shard["sha256"]

    sums_text = "".join(
        f"{checksum_entries[rel_path]}  {rel_path}\n" for rel_path in sorted(checksum_entries)
    )
    (out_dir / "SHA256SUMS").write_text(sums_text, encoding="utf-8", newline="\n")
    return manifest


def _parse_sha256sums(sums_path: Path) -> tuple[dict[str, str], list[str]]:
    entries: dict[str, str] = {}
    errors: list[str] = []
    for line_no, raw in enumerate(sums_path.read_text(encoding="utf-8").splitlines(), start=1):
        if not raw.strip():
            continue
        if "  " not in raw:
            errors.append(f"SHA256SUMS:{line_no}: expected '<hex>  <path>'")
            continue
        digest, rel_path = raw.split("  ", 1)
        if len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest):
            errors.append(f"SHA256SUMS:{line_no}: invalid sha256 digest {digest!r}")
            continue
        if not _is_safe_rel_path(rel_path):
            errors.append(f"SHA256SUMS:{line_no}: unsafe relative path {rel_path!r}")
            continue
        if rel_path in entries:
            errors.append(f"SHA256SUMS:{line_no}: duplicate entry {rel_path!r}")
            continue
        entries[rel_path] = digest
    return entries, errors


def verify_shards(out_dir: Path) -> dict[str, Any]:
    """Verify `SHA256SUMS`, `manifest.json`, Parquet shard contents, and JSONL counts."""
    errors: list[str] = []
    manifest_path = out_dir / "manifest.json"
    sums_path = out_dir / "SHA256SUMS"

    if not out_dir.is_dir():
        return {"status": "failed", "out_dir": str(out_dir), "errors": ["out_dir does not exist"]}
    if not manifest_path.is_file():
        errors.append("missing manifest.json")
    if not sums_path.is_file():
        errors.append("missing SHA256SUMS")
    if errors:
        return {"status": "failed", "out_dir": str(out_dir), "errors": errors}

    sums, sum_errors = _parse_sha256sums(sums_path)
    errors.extend(sum_errors)

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return {
            "status": "failed",
            "out_dir": str(out_dir),
            "errors": [*errors, f"invalid manifest.json: {exc}"],
        }
    if not isinstance(manifest, dict):
        return {
            "status": "failed",
            "out_dir": str(out_dir),
            "errors": [*errors, "invalid manifest.json: expected a JSON object"],
        }
    if manifest.get("format_version") != FORMAT_VERSION:
        errors.append(f"unsupported manifest format_version: {manifest.get('format_version')!r}")

    expected_paths: set[str] = {"manifest.json"}
    checked_files = 0
    for rel_path, expected_digest in sorted(sums.items()):
        target = out_dir / rel_path
        if not target.is_file():
            errors.append(f"{rel_path}: missing file listed in SHA256SUMS")
            continue
        actual_digest = _sha256(target)
        checked_files += 1
        if actual_digest != expected_digest:
            errors.append(f"{rel_path}: sha256 mismatch ({actual_digest} != {expected_digest})")

    if "manifest.json" not in sums:
        errors.append("manifest.json: not listed in SHA256SUMS")

    canonical_meta = manifest.get("canonical") or {}
    for table, meta in sorted(canonical_meta.items()):
        rel_path = str(meta.get("path", ""))
        if not _is_safe_rel_path(rel_path):
            errors.append(f"canonical.{table}: unsafe path {rel_path!r}")
            continue
        expected_paths.add(rel_path)
        if sums.get(rel_path) != meta.get("sha256"):
            errors.append(f"{rel_path}: manifest sha256 disagrees with SHA256SUMS")
        target = out_dir / rel_path
        if not target.is_file():
            errors.append(f"{rel_path}: missing canonical JSONL")
            continue
        if target.stat().st_size != meta.get("bytes"):
            errors.append(f"{rel_path}: byte size mismatch")
        lines = [
            ln.strip() for ln in target.read_text(encoding="utf-8").splitlines() if ln.strip()
        ]
        if len(lines) != meta.get("rows"):
            errors.append(f"{rel_path}: row count {len(lines)} != manifest {meta.get('rows')}")
        for idx, line in enumerate(lines, start=1):
            try:
                json.loads(line)
            except json.JSONDecodeError as exc:
                errors.append(f"{rel_path}:{idx}: invalid JSON ({exc})")
                break

    conn = duckdb.connect(":memory:")
    verified_shards = 0
    try:
        for section in ("tables", "embeddings"):
            sec_meta = manifest.get(section) or {}
            for table, meta in sorted(sec_meta.items()):
                expected_cols = list(meta.get("columns") or [])
                shards = list(meta.get("shards") or [])
                if len(shards) != meta.get("shard_count"):
                    errors.append(
                        f"{section}.{table}: shard_count {meta.get('shard_count')} != {len(shards)}"
                    )
                row_sum = 0
                byte_sum = 0
                vec_col = meta.get("vector_column")
                vec_non_null = 0
                max_vec_dim = 0
                for shard in shards:
                    rel_path = str(shard.get("path", ""))
                    if not _is_safe_rel_path(rel_path):
                        errors.append(f"{section}.{table}: unsafe shard path {rel_path!r}")
                        continue
                    expected_paths.add(rel_path)
                    if sums.get(rel_path) != shard.get("sha256"):
                        errors.append(f"{rel_path}: manifest sha256 disagrees with SHA256SUMS")
                    target = out_dir / rel_path
                    if not target.is_file():
                        errors.append(f"{rel_path}: missing shard file")
                        continue
                    size = target.stat().st_size
                    byte_sum += size
                    if size != shard.get("bytes"):
                        errors.append(f"{rel_path}: byte size {size} != {shard.get('bytes')}")
                    quoted = quote_sql_str(target)
                    try:
                        cols = [
                            str(r[0])
                            for r in conn.execute(
                                f"DESCRIBE SELECT * FROM read_parquet({quoted})"
                            ).fetchall()
                        ]
                        cnt = int(
                            conn.execute(f"SELECT COUNT(*) FROM read_parquet({quoted})").fetchone()[
                                0
                            ]
                        )
                        if vec_col and vec_col in cols:
                            nn, dim = conn.execute(
                                f"SELECT COUNT({vec_col}), MAX(length({vec_col})) "
                                f"FROM read_parquet({quoted}) WHERE {vec_col} IS NOT NULL"
                            ).fetchone()
                            vec_non_null += int(nn or 0)
                            max_vec_dim = max(max_vec_dim, int(dim or 0))
                    except duckdb.Error as exc:
                        errors.append(f"{rel_path}: unreadable Parquet ({exc})")
                        continue
                    verified_shards += 1
                    if expected_cols and cols != expected_cols:
                        errors.append(f"{rel_path}: columns {cols} != {expected_cols}")
                    if cnt != shard.get("rows"):
                        errors.append(f"{rel_path}: rows {cnt} != manifest {shard.get('rows')}")
                    row_sum += cnt

                if row_sum != meta.get("total_rows"):
                    errors.append(
                        f"{section}.{table}: total rows {row_sum} != {meta.get('total_rows')}"
                    )
                if byte_sum != meta.get("total_bytes"):
                    errors.append(
                        f"{section}.{table}: total bytes {byte_sum} != {meta.get('total_bytes')}"
                    )
                if vec_col:
                    if vec_non_null != meta.get("non_null_vectors"):
                        errors.append(
                            f"{section}.{table}: non_null_vectors {vec_non_null} "
                            f"!= {meta.get('non_null_vectors')}"
                        )
                    if max_vec_dim != meta.get("dimensions"):
                        errors.append(
                            f"{section}.{table}: dimensions {max_vec_dim} "
                            f"!= {meta.get('dimensions')}"
                        )
    finally:
        conn.close()

    for extra_sum in sorted(set(sums) - expected_paths):
        errors.append(f"{extra_sum}: present in SHA256SUMS but absent from manifest.json")
    for missing_sum in sorted(expected_paths - set(sums)):
        errors.append(f"{missing_sum}: present in manifest.json but absent from SHA256SUMS")

    for sub in _MANAGED_SUBDIRS:
        sub_path = out_dir / sub
        if not sub_path.is_dir():
            continue
        for file_path in sorted(p for p in sub_path.rglob("*") if p.is_file()):
            rel_path = file_path.relative_to(out_dir).as_posix()
            if rel_path not in expected_paths:
                errors.append(f"{rel_path}: unexpected untracked file in bundle")

    return {
        "status": "ok" if not errors else "failed",
        "out_dir": str(out_dir),
        "dataset_version": manifest.get("dataset_version"),
        "checked_files": checked_files,
        "verified_shards": verified_shards,
        "errors": errors,
    }


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for building or verifying scaled Parquet shard bundles."""
    parser = argparse.ArgumentParser(
        description="Package or verify deterministic ZSTD Parquet shards for scaled snapshots."
    )
    parser.add_argument(
        "--out-dir",
        required=True,
        help="Target bundle directory (receives canonical/, shards/, embeddings/, manifest.json, SHA256SUMS).",
    )
    parser.add_argument(
        "--data-dir",
        default=None,
        help="Source snapshot data/ directory containing canonical/ and mined/ (required unless --verify).",
    )
    parser.add_argument(
        "--embeddings-dir",
        default=None,
        help="Optional directory of embedding Parquet files exported by snapshots.export_snapshots.",
    )
    parser.add_argument(
        "--max-rows-per-shard",
        type=_positive_int,
        default=DEFAULT_MAX_ROWS_PER_SHARD,
        help=f"Maximum rows per mined table shard (default: {DEFAULT_MAX_ROWS_PER_SHARD}).",
    )
    parser.add_argument(
        "--max-embedding-rows-per-shard",
        type=_positive_int,
        default=DEFAULT_MAX_EMBEDDING_ROWS_PER_SHARD,
        help=(
            "Maximum rows per embedding table shard "
            f"(default: {DEFAULT_MAX_EMBEDDING_ROWS_PER_SHARD})."
        ),
    )
    parser.add_argument(
        "--dataset-version",
        default="scaled-local",
        help="Version label recorded in manifest.json (default: scaled-local).",
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        help="Verify SHA256SUMS, manifest.json, Parquet shards, and JSONL line counts in --out-dir.",
    )
    args = parser.parse_args(argv)
    out_dir = Path(args.out_dir)

    if args.verify:
        report = verify_shards(out_dir)
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0 if report["status"] == "ok" else 1

    if not args.data_dir:
        parser.error("--data-dir is required unless --verify is passed")

    manifest = build_shards(
        data_dir=Path(args.data_dir),
        out_dir=out_dir,
        embeddings_dir=Path(args.embeddings_dir) if args.embeddings_dir else None,
        max_rows_per_shard=args.max_rows_per_shard,
        max_embedding_rows_per_shard=args.max_embedding_rows_per_shard,
        dataset_version=args.dataset_version,
    )
    print(json.dumps(manifest["summary"], indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
