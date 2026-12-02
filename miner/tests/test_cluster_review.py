"""Tests for agent-in-the-loop cluster review (dump_clusters_for_review & apply_cluster_labels)."""

import json
from pathlib import Path

from invariant_miner.cluster_review import apply_cluster_labels, dump_clusters_for_review
from invariant_miner.db import init_db


def test_dump_and_apply_cluster_labels_with_noise_exclusion(tmp_path: Path) -> None:
    """`dump_clusters_for_review` and `apply_cluster_labels` update labels and filter Noise."""
    conn = init_db(":memory:")
    try:
        conn.execute(
            """
            INSERT INTO repos (repo_id, url, primary_lang, license)
            VALUES ('r1', 'https://github.com/example/r1', 'Solidity', 'MIT');

            INSERT INTO mined_predicates (
                predicate_id, repo_id, file_path, line_start, line_end,
                source_kind, language, raw_expression, variable_names
            )
            VALUES
                ('p1', 'r1', 'Vault.sol', 10, 10, 'runtime_guard', 'Solidity', 'require(balance >= amt)', ['balance', 'amt']),
                ('p2', 'r1', 'Test.t.sol', 5, 5, 'property_test', 'Solidity', 'fc.assert(true)', ['fc', 'assert']);

            INSERT INTO invariant_clusters (
                cluster_id, algorithm, label, structural_hint, domain_hints, member_count
            )
            VALUES
                ('c-signal', 'hdbscan', 'Auto label', 'Bounded', ['general'], 10),
                ('c-unmapped', 'hdbscan', 'Auto unmapped', 'Bounded', ['general'], 6),
                ('c-noise', 'hdbscan', 'Auto noise', 'Bounded', ['general'], 15);

            INSERT INTO cluster_memberships (cluster_id, predicate_id, confidence)
            VALUES
                ('c-signal', 'p1', 0.95),
                ('c-noise', 'p2', 0.90);

            INSERT INTO canonical_invariants (
                invariant_id, name, structural_pattern, domains, summary
            )
            VALUES (
                'ledger.non_negative_balances', 'Non-Negative', 'NonNegative', ['ledger'], 'Balances >= 0'
            );

            INSERT INTO invariant_cluster_links (invariant_id, cluster_id, support_notes)
            VALUES ('ledger.non_negative_balances', 'c-noise', 'stale auto-link');
            """
        )

        dump_path = tmp_path / "dump.json"
        cnt = dump_clusters_for_review(conn, dump_path)
        assert cnt == 3
        dumped = json.loads(dump_path.read_text(encoding="utf-8"))
        assert dumped[0]["cluster_id"] == "c-noise"  # sorted by member_count DESC
        sig_entry = next(d for d in dumped if d["cluster_id"] == "c-signal")
        assert sig_entry["samples"] == ["require(balance >= amt)"]

        labels_path = tmp_path / "labels.json"
        labels_path.write_text(
            json.dumps(
                [
                    {
                        "cluster_id": "c-signal",
                        "label": "Sufficient balance guard",
                        "summary": "Prevents overdrafts.",
                        "structural_hint": "NonNegative",
                        "domain_hints": ["ledger"],
                        "canonical_invariant_id": "ledger.non_negative_balances",
                        "is_noise": False,
                    },
                    {
                        "cluster_id": "c-unmapped",
                        "label": "New arithmetic range guard",
                        "summary": "Bounds integer shift width.",
                        "structural_hint": "Bounded",
                        "domain_hints": ["arithmetic"],
                        "canonical_invariant_id": None,
                        "is_noise": False,
                    },
                    {
                        "cluster_id": "c-noise",
                        "label": "Noise: test harness",
                        "summary": "Boilerplate test wrapper.",
                        "structural_hint": "Noise",
                        "domain_hints": ["noise"],
                        "canonical_invariant_id": None,
                        "is_noise": True,
                    },
                ]
            ),
            encoding="utf-8",
        )

        stats = apply_cluster_labels(conn, labels_path)
        assert stats == {"updated": 3, "noise_tagged": 1, "linked": 1, "unmapped_signal": 1}

        # Noise cluster must be unlinked AND excluded from v_agent_unmapped_clusters
        unmapped = conn.execute("SELECT cluster_id, label FROM v_agent_unmapped_clusters").fetchall()
        assert unmapped == [("c-unmapped", "New arithmetic range guard")]

        linked = conn.execute(
            "SELECT invariant_id, cluster_id FROM invariant_cluster_links"
        ).fetchall()
        assert linked == [("ledger.non_negative_balances", "c-signal")]
    finally:
        conn.close()
