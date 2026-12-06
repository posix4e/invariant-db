"""Unit tests for `.github/workflows/scripts/build_scaled_shards.py` and `scale-tests.yml`."""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path
from types import ModuleType

import duckdb

from invariant_miner.db import init_db
from invariant_miner.snapshots import export_snapshots

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = REPO_ROOT / ".github" / "workflows" / "scripts" / "build_scaled_shards.py"
SCALE_WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "scale-tests.yml"
CORE_WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "db-and-miner.yml"


def _load_shard_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("build_scaled_shards", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _export_synthetic_snapshot(
    root: Path, *, with_embeddings: bool = True, empty_clusters: bool = False
) -> tuple[Path, Path | None]:
    data_dir = root / "data"
    emb_dir = root / "embeddings" if with_embeddings else None
    conn = init_db(":memory:")
    try:
        conn.execute(
            """
            INSERT INTO repos (repo_id, url, primary_lang, license, stars, domain_hint)
            VALUES
                ('gh:org/alpha', 'https://github.com/org/alpha', 'Rust', 'MIT', 500, 'ledger'),
                ('gh:org/beta', 'https://github.com/org/beta', 'Java', 'Apache-2.0', 900, 'auth');

            INSERT INTO canonical_invariants (
                invariant_id, name, structural_pattern, domains, summary,
                embedding_model, embedding
            )
            VALUES (
                'ledger.non_negative', 'Non-negative balance', 'NonNegative', ['ledger'],
                'Balances never go negative.', 'sentence-transformers/all-MiniLM-L6-v2',
                [1.0, 0.0, 0.0, 0.0]
            );

            INSERT INTO lean_bindings
            VALUES (
                'lb:1', 'ledger.non_negative', 'InvariantDB.Domains.Ledger',
                'non_neg_thm', 'theorem', true, 'verified'
            );
            """
        )
        # Insert predicates in reverse order so sorting by PK is explicitly tested.
        for i in reversed(range(10)):
            repo = "gh:org/alpha" if i % 2 == 0 else "gh:org/beta"
            vec = [float(i + 1), 1.0, 0.0, 0.0]
            conn.execute(
                """
                INSERT INTO mined_predicates (
                    predicate_id, repo_id, commit_sha, file_path, line_start, line_end,
                    source_kind, language, raw_expression, normalized_expr, variable_names,
                    embedding_model, embedding
                )
                VALUES (?, ?, ?, ?, ?, ?, 'runtime_guard', 'Rust', ?, ?, ['x'], ?, ?)
                """,
                [
                    f"pred:{i:02d}",
                    repo,
                    "a" * 40,
                    f"src/f{i}.rs",
                    i + 1,
                    i + 1,
                    f"x >= {i}",
                    f"x >= {i}",
                    "sentence-transformers/all-MiniLM-L6-v2",
                    vec,
                ],
            )
        if not empty_clusters:
            conn.execute(
                """
                INSERT INTO invariant_clusters (
                    cluster_id, algorithm, label, structural_hint, domain_hints,
                    member_count, centroid
                )
                VALUES
                    ('cluster:01', 'leiden', 'Non-neg checks', 'NonNegative', ['ledger'], 5,
                     [0.8, 0.6, 0.0, 0.0]),
                    ('cluster:02', 'leiden', 'Auth checks', 'Referential', ['auth'], 5,
                     [0.0, 1.0, 0.0, 0.0]);
                """
            )
            for i in range(10):
                cid = "cluster:01" if i < 5 else "cluster:02"
                conn.execute(
                    "INSERT INTO cluster_memberships VALUES (?, ?, 0.9)",
                    [cid, f"pred:{i:02d}"],
                )
        export_snapshots(conn, data_dir=data_dir, embeddings_dir=emb_dir)
    finally:
        conn.close()
    return data_dir, emb_dir


def test_build_and_verify_shards_deterministic_with_embeddings(tmp_path: Path) -> None:
    """Two builds from the same snapshot produce byte-identical manifests and SHA256SUMS."""
    mod = _load_shard_module()
    data_dir, emb_dir = _export_synthetic_snapshot(tmp_path / "src", with_embeddings=True)
    dist_a = tmp_path / "dist_a"
    dist_b = tmp_path / "dist_b"

    manifest_a = mod.build_shards(
        data_dir=data_dir,
        embeddings_dir=emb_dir,
        out_dir=dist_a,
        max_rows_per_shard=4,
        max_embedding_rows_per_shard=3,
        dataset_version="pilot-test",
    )
    mod.build_shards(
        data_dir=data_dir,
        embeddings_dir=emb_dir,
        out_dir=dist_b,
        max_rows_per_shard=4,
        max_embedding_rows_per_shard=3,
        dataset_version="pilot-test",
    )

    assert (dist_a / "manifest.json").read_bytes() == (dist_b / "manifest.json").read_bytes()
    assert (dist_a / "SHA256SUMS").read_bytes() == (dist_b / "SHA256SUMS").read_bytes()

    pred_meta = manifest_a["tables"]["mined_predicates"]
    assert pred_meta["total_rows"] == 10
    assert pred_meta["shard_count"] == 3
    assert [s["rows"] for s in pred_meta["shards"]] == [4, 4, 2]
    assert [(s["min_pk"], s["max_pk"]) for s in pred_meta["shards"]] == [
        ("pred:00", "pred:03"),
        ("pred:04", "pred:07"),
        ("pred:08", "pred:09"),
    ]

    emb_meta = manifest_a["embeddings"]["mined_predicates"]
    assert emb_meta["total_rows"] == 10
    assert emb_meta["shard_count"] == 4
    assert emb_meta["dimensions"] == 4
    assert emb_meta["embedding_models"] == ["sentence-transformers/all-MiniLM-L6-v2"]

    verify = mod.verify_shards(dist_a)
    assert verify["status"] == "ok", verify
    assert verify["errors"] == []

    # Verify reading all predicate shards preserves exact PK order and row contents.
    con = duckdb.connect(":memory:")
    try:
        glob_path = str(dist_a / "shards" / "mined_predicates-*.parquet")
        ids = [
            r[0]
            for r in con.execute(
                "SELECT predicate_id FROM read_parquet(?) ORDER BY predicate_id", [glob_path]
            ).fetchall()
        ]
        assert ids == [f"pred:{i:02d}" for i in range(10)]
    finally:
        con.close()

    # Rebuilding into the same out_dir with larger shard limit drops stale extra shards cleanly.
    mod.build_shards(
        data_dir=data_dir,
        embeddings_dir=emb_dir,
        out_dir=dist_a,
        max_rows_per_shard=100,
        max_embedding_rows_per_shard=100,
        dataset_version="pilot-test",
    )
    assert len(list((dist_a / "shards").glob("mined_predicates-*.parquet"))) == 1
    assert mod.verify_shards(dist_a)["status"] == "ok"


def test_verify_shards_detects_corruption_extra_files_and_unsafe_paths(tmp_path: Path) -> None:
    """`verify_shards` flags byte tampering, extra untracked files, missing shards, and `..`."""
    mod = _load_shard_module()
    data_dir, emb_dir = _export_synthetic_snapshot(tmp_path / "src", with_embeddings=True)
    dist = tmp_path / "dist"
    mod.build_shards(
        data_dir=data_dir,
        embeddings_dir=emb_dir,
        out_dir=dist,
        max_rows_per_shard=5,
        max_embedding_rows_per_shard=5,
    )

    # Extra untracked file inside shards/
    stray = dist / "shards" / "extra.parquet"
    stray.write_bytes(b"junk")
    rep = mod.verify_shards(dist)
    assert rep["status"] == "failed"
    assert any("unexpected untracked file" in e for e in rep["errors"])
    stray.unlink()

    # Corrupt a shard byte
    target = dist / "shards" / "mined_predicates-00000-of-00002.parquet"
    orig = target.read_bytes()
    target.write_bytes(orig[:-1] + bytes([orig[-1] ^ 0xFF]))
    rep = mod.verify_shards(dist)
    assert rep["status"] == "failed"
    assert any("sha256 mismatch" in e for e in rep["errors"])
    target.write_bytes(orig)

    # Missing shard
    target.unlink()
    rep = mod.verify_shards(dist)
    assert rep["status"] == "failed"
    assert any("missing" in e for e in rep["errors"])
    target.write_bytes(orig)

    # Unsafe path traversal line in SHA256SUMS
    sums_path = dist / "SHA256SUMS"
    orig_sums = sums_path.read_text(encoding="utf-8")
    sums_path.write_text(orig_sums + f"{'0' * 64}  ../escape.parquet\n", encoding="utf-8")
    rep = mod.verify_shards(dist)
    assert rep["status"] == "failed"
    assert any("unsafe relative path" in e for e in rep["errors"])
    sums_path.write_text(orig_sums, encoding="utf-8")

    # Non-object manifest.json returns clean failure instead of AttributeError
    manifest_path = dist / "manifest.json"
    orig_manifest = manifest_path.read_text(encoding="utf-8")
    for raw_json in ("[]", '"not-an-object"', "42"):
        manifest_path.write_text(raw_json, encoding="utf-8")
        rep = mod.verify_shards(dist)
        assert rep["status"] == "failed"
        assert any("expected a JSON object" in e for e in rep["errors"])

    # Unsupported format_version is reported cleanly
    bad_ver = json.loads(orig_manifest)
    bad_ver["format_version"] = 999
    manifest_path.write_text(json.dumps(bad_ver), encoding="utf-8")
    rep = mod.verify_shards(dist)
    assert rep["status"] == "failed"
    assert any("unsupported manifest format_version" in e for e in rep["errors"])


def test_build_shards_without_embeddings_and_empty_table(tmp_path: Path) -> None:
    """Omitting `--embeddings-dir` and having 0-row tables still produces verifiable shards."""
    mod = _load_shard_module()
    data_dir, _ = _export_synthetic_snapshot(
        tmp_path / "src", with_embeddings=False, empty_clusters=True
    )
    dist = tmp_path / "dist"
    manifest = mod.build_shards(data_dir=data_dir, out_dir=dist)
    assert manifest["summary"]["embedding_shards"] == 0
    assert not (dist / "embeddings").exists()
    cl_meta = manifest["tables"]["invariant_clusters"]
    assert cl_meta["total_rows"] == 0
    assert cl_meta["shard_count"] == 1
    assert cl_meta["shards"][0]["rows"] == 0
    assert mod.verify_shards(dist)["status"] == "ok"


def test_build_shards_cli_roundtrip(tmp_path: Path, capsys) -> None:
    """CLI build and `--verify` return structured JSON and expected exit codes."""
    mod = _load_shard_module()
    data_dir, emb_dir = _export_synthetic_snapshot(tmp_path / "src", with_embeddings=True)
    dist = tmp_path / "dist"

    rc = mod.main(
        [
            "--data-dir",
            str(data_dir),
            "--embeddings-dir",
            str(emb_dir),
            "--out-dir",
            str(dist),
            "--max-rows-per-shard",
            "6",
            "--dataset-version",
            "cli-smoke",
        ]
    )
    assert rc == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["table_rows"]["mined_predicates"] == 10

    rc = mod.main(["--verify", "--out-dir", str(dist)])
    assert rc == 0
    ver = json.loads(capsys.readouterr().out)
    assert ver["status"] == "ok"
    assert ver["dataset_version"] == "cli-smoke"

    (dist / "manifest.json").write_text("{corrupt", encoding="utf-8")
    rc = mod.main(["--verify", "--out-dir", str(dist)])
    assert rc == 1
    bad = json.loads(capsys.readouterr().out)
    assert bad["status"] == "failed"


def test_scale_tests_workflow_pins_action_shas_and_permissions() -> None:
    """`.github/workflows/scale-tests.yml` uses least privilege and pinned SHAs from core CI."""
    text = SCALE_WORKFLOW_PATH.read_text(encoding="utf-8")
    core = CORE_WORKFLOW_PATH.read_text(encoding="utf-8")

    assert "schedule:" in text
    assert "cron:" in text
    assert "workflow_dispatch:" in text
    assert re.search(r"permissions:\s*\n\s+contents:\s*read\b", text)
    assert '-e "./miner[dev,scale]"' in text

    uses_refs = re.findall(r"^\s*uses:\s*([^\s#]+)", text, flags=re.MULTILINE)
    assert len(uses_refs) >= 2
    for ref in uses_refs:
        assert re.fullmatch(r"[^@]+@[0-9a-f]{40}", ref), f"unpinned action ref: {ref}"
        assert ref in core, f"action SHA {ref} does not match db-and-miner.yml"
