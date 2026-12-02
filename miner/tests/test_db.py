"""Tests for DuckDB schema initialization, catalog views, constraints, and Pydantic models."""

from pathlib import Path

import duckdb
import pytest
from pydantic import ValidationError

from invariant_miner import (
    AgentInvariantCatalogEntry,
    CanonicalInvariant,
    LeanBinding,
    MinedPredicate,
    Repo,
    init_db,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
QUERIES_PATH = REPO_ROOT / "db" / "queries.sql"


def test_init_db_creates_tables_and_views() -> None:
    """`init_db` creates all 7 tables and both agent-facing views."""
    conn = init_db(":memory:")
    try:
        rows = conn.execute(
            """
            SELECT table_name, table_type
            FROM information_schema.tables
            WHERE table_schema = 'main'
            """
        ).fetchall()
        objects = {name: kind for name, kind in rows}

        expected_tables = {
            "repos",
            "mined_predicates",
            "invariant_clusters",
            "cluster_memberships",
            "canonical_invariants",
            "invariant_cluster_links",
            "lean_bindings",
        }
        for table in expected_tables:
            assert objects.get(table) == "BASE TABLE"
        assert objects.get("v_agent_invariant_catalog") == "VIEW"
        assert objects.get("v_agent_unmapped_clusters") == "VIEW"
    finally:
        conn.close()


def test_catalog_views_and_copyleft_stripping_support() -> None:
    """Views avoid double-counting and support stripped copyleft predicates."""
    conn = init_db(":memory:")
    try:
        conn.execute(
            """
            INSERT INTO repos (repo_id, url, primary_lang, license, stars, domain_hint)
            VALUES
                ('repo-1', 'https://github.com/example/ledger', 'Rust', 'MIT', 420, 'ledger'),
                ('repo-2', 'https://github.com/example/gpl-app', 'Python', 'GPL-3.0', 210, 'auth');

            INSERT INTO mined_predicates (
                predicate_id, repo_id, commit_sha, file_path, line_start, line_end,
                source_kind, language, raw_expression, normalized_expr,
                variable_names, embedding_model, embedding
            )
            VALUES
                (
                    'pred-1', 'repo-1', 'abc1234', 'src/ledger.rs', 40, 42,
                    'runtime_guard', 'Rust', 'assert_eq!(total_before, total_after)',
                    'eq(sum(bal_before), sum(bal_after))',
                    ['balance', 'amount'], 'test-emb', [0.1, 0.2, 0.3]::FLOAT[]
                ),
                (
                    'pred-2', 'repo-2', 'def5678', 'auth/nonce.py', 18, 19,
                    'runtime_guard', 'Python', NULL,
                    'gt(nonce_new, nonce_prev)',
                    ['nonce'], 'test-emb', [0.2, 0.1, 0.3]::FLOAT[]
                );

            INSERT INTO invariant_clusters (
                cluster_id, algorithm, label, structural_hint, domain_hints, member_count
            )
            VALUES
                ('cluster-1', 'hdbscan', 'Transfer sum conservation', 'Conserved', ['ledger'], 12),
                ('cluster-2', 'hdbscan', 'Zero-sum posting check', 'Conserved', ['ledger'], 8),
                ('cluster-unmapped', 'hdbscan', 'Replay nonce guard', 'Monotonic', ['auth'], 5);

            INSERT INTO cluster_memberships (cluster_id, predicate_id, confidence)
            VALUES
                ('cluster-1', 'pred-1', 0.95),
                ('cluster-unmapped', 'pred-2', 0.88);

            INSERT INTO canonical_invariants (
                invariant_id, name, structural_pattern, domains, summary,
                when_to_use, common_exceptions, inductive_helpers, embedding_model, embedding
            )
            VALUES (
                'ledger.conserved_total_supply',
                'Conserved Total Supply',
                'Conserved',
                ['ledger', 'accounting'],
                'Sum of all account balances remains invariant across closed-ledger transitions.',
                ['transfers', 'double-entry postings'],
                ['mint/burn accounts in exempt set'],
                ['Finsupp sum decomposition'],
                'test-emb',
                [0.1, 0.2, 0.3]::FLOAT[]
            );

            INSERT INTO invariant_cluster_links (invariant_id, cluster_id, support_notes)
            VALUES
                ('ledger.conserved_total_supply', 'cluster-1', 'Direct match'),
                ('ledger.conserved_total_supply', 'cluster-2', 'Double-entry equivalent');

            INSERT INTO lean_bindings (
                binding_id, invariant_id, lean_module, lean_symbol, kind, verified_in_ci
            )
            VALUES
                ('bind-1', 'ledger.conserved_total_supply', 'InvariantDB.Domains.Ledger', 'ClosedLedgerSpec', 'structure', TRUE),
                ('bind-2', 'ledger.conserved_total_supply', 'InvariantDB.Domains.Ledger', 'ClosedLedgerSpec.zero_net_supply', 'theorem', TRUE);
            """
        )

        row = conn.execute(
            """
            SELECT empirical_predicate_count, lean_symbols
            FROM v_agent_invariant_catalog
            WHERE invariant_id = 'ledger.conserved_total_supply'
            """
        ).fetchone()
        assert row is not None
        assert row[0] == 20
        assert row[1] == [
            "InvariantDB.Domains.Ledger.ClosedLedgerSpec",
            "InvariantDB.Domains.Ledger.ClosedLedgerSpec.zero_net_supply",
        ]

        unmapped = conn.execute(
            "SELECT cluster_id, member_count FROM v_agent_unmapped_clusters"
        ).fetchall()
        assert unmapped == [("cluster-unmapped", 5)]

        # Validate every example query in db/queries.sql executes cleanly.
        conn.execute(QUERIES_PATH.read_text(encoding="utf-8")).fetchall()

        # Verify CHECK constraint rejects rows with neither raw nor normalized expression.
        with pytest.raises(duckdb.ConstraintException):
            conn.execute(
                """
                INSERT INTO mined_predicates (
                    predicate_id, repo_id, file_path, source_kind, language
                )
                VALUES ('pred-invalid', 'repo-1', 'src/lib.rs', 'runtime_guard', 'Rust')
                """
            )
    finally:
        conn.close()


def test_pydantic_models_validate_sample_records() -> None:
    """Pydantic models validate permissive & stripped records and enforce invariants."""
    repo = Repo(repo_id="r1", url="https://github.com/example/repo", primary_lang="Python")
    permissive = MinedPredicate(
        predicate_id="p1",
        repo_id="r1",
        commit_sha="deadbeef",
        file_path="app.py",
        source_kind="runtime_guard",
        language="Python",
        raw_expression="assert amount > 0",
        variable_names=["amount"],
    )
    copyleft = MinedPredicate(
        predicate_id="p2",
        repo_id="r1",
        commit_sha="cafebabe",
        file_path="app.py",
        source_kind="runtime_guard",
        language="Python",
        raw_expression=None,
        normalized_expr="gt(amount, 0)",
        variable_names=["amount"],
    )
    assert permissive.raw_expression is not None
    assert copyleft.raw_expression is None

    with pytest.raises(ValidationError):
        MinedPredicate(
            predicate_id="p3",
            repo_id="r1",
            file_path="app.py",
            source_kind="runtime_guard",
            language="Python",
        )

    inv = CanonicalInvariant(
        invariant_id="ledger.non_negative",
        name="Non-Negative Account Balances",
        structural_pattern="NonNegative",
        domains=["ledger"],
        summary="Non-exempt accounts remain >= 0.",
    )
    binding = LeanBinding(
        binding_id="b1",
        invariant_id=inv.invariant_id,
        lean_module="InvariantDB.Core.Patterns",
        lean_symbol="NonNegative",
        kind="def",
    )
    entry = AgentInvariantCatalogEntry(
        **inv.model_dump(),
        empirical_predicate_count=42,
        lean_symbols=[f"{binding.lean_module}.{binding.lean_symbol}"],
    )
    assert repo.repo_id == "r1"
    assert entry.empirical_predicate_count == 42
    assert entry.lean_symbols == ["InvariantDB.Core.Patterns.NonNegative"]
