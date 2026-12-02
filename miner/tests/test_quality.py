"""Tests for the data-quality and license-policy gate."""

from pathlib import Path

from invariant_miner.db import init_db
from invariant_miner.quality import compute_quality
from invariant_miner.snapshots import rebuild_db

REPO_ROOT = Path(__file__).resolve().parents[2]
SHA = "a" * 40


def _insert(conn, pid, repo, path, kind, lang, raw, norm, sha=SHA, ctx=None):  # type: ignore[no-untyped-def]
    conn.execute(
        "INSERT INTO mined_predicates (predicate_id, repo_id, commit_sha, file_path, line_start, "
        "line_end, source_kind, language, raw_expression, normalized_expr, context_snippet, "
        "variable_names) VALUES (?, ?, ?, ?, 1, 1, ?, ?, ?, ?, ?, ['amount'])",
        [pid, repo, sha, path, kind, lang, raw, norm, ctx],
    )


def test_gate_flags_each_violation_class() -> None:
    """Every guarantee the extractor makes has a check that fires when it is broken."""
    conn = init_db(":memory:")
    try:
        conn.execute(
            "INSERT INTO repos (repo_id, url, license) VALUES "
            "('open', 'https://github.com/x/open', 'MIT'), "
            "('closed', 'https://github.com/x/closed', NULL), "
            "('empty', 'https://github.com/x/empty', 'MIT')"
        )
        for i in range(25):
            _insert(
                conn,
                f"ok{i}",
                "open",
                "src/a.rs",
                "runtime_guard",
                "Rust",
                f"a{i} <= b",
                f"a{i} <= b",
            )
        _insert(
            conn,
            "decl",
            "open",
            "src/t.py",
            "property_test",
            "Python",
            "@given(st.x())",
            "@given(st.x())",
        )
        _insert(conn, "tla", "open", "s/M.tla", "formal_spec", "TLA+", "TypeOK ==", "TypeOK ==")
        _insert(conn, "pair", "open", "src/b.rs", "runtime_guard", "Rust", "a, b", "a, b")
        _insert(conn, "unbal", "open", "src/c.rs", "runtime_guard", "Rust", "f(a <= b", "f(a <= b")
        _insert(conn, "zdup", "open", "src/d.rs", "runtime_guard", "Rust", "a0 <= b", "a0 <= b")
        _insert(conn, "tst", "open", "tests/e.rs", "runtime_guard", "Rust", "q <= r", "q <= r")
        _insert(
            conn,
            "nosha",
            "open",
            "src/f.rs",
            "runtime_guard",
            "Rust",
            "s <= t",
            "s <= t",
            sha="abc",
        )
        _insert(conn, "verb", "closed", "src/g.go", "runtime_guard", "Go", "x > y", "v1 > v2")
        _insert(conn, "leak", "closed", "src/h.go", "runtime_guard", "Go", None, "reserve > cap")
        _insert(conn, "fine", "closed", "src/i.go", "runtime_guard", "Go", None, "not (v1 > v2)")
        report = compute_quality(conn)
    finally:
        conn.close()

    v = report["violations"]
    assert v["declaration_only"] == ["decl", "tla"]
    assert v["relation_dropped"] == ["pair"]
    assert v["unbalanced_brackets"] == ["unbal"]
    assert v["duplicate_within_repo"] == ["zdup"]
    assert v["test_path_guard"] == ["tst"]
    assert v["missing_commit_sha"] == ["nosha"]
    assert v["license_verbatim_text"] == ["verb"]
    assert v["license_identifier_leak"] == ["leak"]
    assert v["repo_without_predicates"] == ["empty"]
    assert any(item.startswith("Go ") for item in v["language_below_minimum"])
    assert any(item.startswith("open ") for item in v["repo_dominates_corpus"])
    assert report["license_stripped_rows"] == 3


def test_gate_checks_links_against_the_review_file() -> None:
    """Stored labels and links must be exactly what the reviewed label file says."""
    conn = init_db(":memory:")
    try:
        conn.execute(
            "INSERT INTO repos (repo_id, url, license) VALUES ('open', 'https://github.com/x/o', 'MIT')"
        )
        conn.execute(
            "INSERT INTO canonical_invariants (invariant_id, name, structural_pattern, summary, "
            "when_to_use) VALUES ('ledger.non_negative_balances', 'Non-negative balances', "
            "'NonNegative', 'Balances stay non-negative', ['balance', 'amount'])"
        )
        conn.execute(
            "INSERT INTO invariant_clusters (cluster_id, algorithm, label, structural_hint, member_count) "
            "VALUES ('good', 'hdbscan', 'Debit guard', 'NonNegative', 2), "
            "('weak', 'hdbscan', 'Weak', 'Bounded', 2), ('noise', 'hdbscan', 'n', 'Noise', 1), "
            "('stale', 'hdbscan', 'old label', 'Bounded', 1), ('unseen', 'hdbscan', 'u', 'Bounded', 1)"
        )
        rows = [
            ("g1", ["balance", "amount"], "good"),
            ("g2", ["balance"], "good"),
            ("w1", ["widget"], "weak"),
            ("w2", ["gadget"], "weak"),
            ("n1", ["balance"], "noise"),
            ("s1", ["x"], "stale"),
            ("u1", ["y"], "unseen"),
        ]
        for pid, names, cid in rows:
            conn.execute(
                "INSERT INTO mined_predicates (predicate_id, repo_id, commit_sha, file_path, "
                "source_kind, language, raw_expression, normalized_expr, variable_names) "
                "VALUES (?, 'open', ?, 'src/a.rs', 'runtime_guard', 'Rust', ?, ?, ?)",
                [pid, SHA, f"{pid} >= 0", f"{pid} >= 0", names],
            )
            conn.execute("INSERT INTO cluster_memberships VALUES (?, ?, 1.0)", [cid, pid])
        for cid in ("good", "weak", "noise"):
            conn.execute(
                "INSERT INTO invariant_cluster_links VALUES ('ledger.non_negative_balances', ?, 'r')",
                [cid],
            )
        inv = "ledger.non_negative_balances"
        labels = [
            {"cluster_id": "good", "label": "Debit guard", "structural_hint": "NonNegative",
             "canonical_invariant_id": inv, "rationale": "all debits", "supporting_samples": 2,
             "reviewed_samples": 2},
            {"cluster_id": "weak", "label": "Weak", "structural_hint": "Bounded",
             "canonical_invariant_id": inv, "rationale": "r", "supporting_samples": 1,
             "reviewed_samples": 2},
            {"cluster_id": "noise", "label": "n", "is_noise": True, "reviewed_samples": 1},
            {"cluster_id": "stale", "label": "new label", "structural_hint": "Bounded",
             "reviewed_samples": 0},
            {"cluster_id": "ghost", "label": "g", "structural_hint": "Bounded", "reviewed_samples": 1},
        ]  # fmt: skip
        report = compute_quality(conn, labels)
        unreviewed = compute_quality(conn)
    finally:
        conn.close()
    v = report["violations"]
    assert v["noise_cluster_linked"] == [f"{inv} <- noise"]
    assert v["link_below_review_threshold"] == [f"{inv} <- weak (1/2)"]
    assert v["link_differs_from_review"] == [f"{inv} <- noise"]
    assert v["label_differs_from_review"] == ["stale"]
    assert v["too_few_reviewed_samples"] == ["stale (0)"]
    assert v["cluster_without_review"] == ["unseen"]
    assert v["review_for_unknown_cluster"] == ["ghost"]
    assert report["link_vocabulary_overlap"][f"{inv} <- good"] == 1.0
    assert report["link_vocabulary_overlap"][f"{inv} <- weak"] == 0.0
    assert "cluster_without_review" not in unreviewed["violations"]


def test_committed_snapshots_pass_the_gate() -> None:
    """The data shipped in git satisfies every guarantee (this is the CI gate)."""
    from invariant_miner.cluster_review import load_label_entries

    labels = load_label_entries(REPO_ROOT / "data" / "curation" / "cluster_labels.json")
    conn = rebuild_db(":memory:", data_dir=REPO_ROOT / "data")
    try:
        report = compute_quality(conn, labels)
    finally:
        conn.close()
    assert report["violations"] == {}
    assert report["predicates"] > 0
    assert report["reviewed_clusters"] == len(labels) > 0
