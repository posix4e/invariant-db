"""Tests for the hybrid Autogram + BM25 (+ optional vector) ranker and VSS materialization."""

from pathlib import Path

import pytest

from invariant_miner import query as query_mod
from invariant_miner.query import (
    CONCEPT_LEXICON,
    CONFIDENCE_THRESHOLD,
    DOMAIN_SIGNAL_KEYWORDS,
    extract_code_signals,
    hybrid_query,
    materialize_vss_table,
    suggest_invariants,
    tokenize_identifier,
)
from invariant_miner.snapshots import rebuild_db

REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = REPO_ROOT / "data"

LEDGER_SNIPPET = (
    "fn transfer(from_balance: u64, to_balance: u64, amount: u64) { "
    "assert!(from_balance >= amount); debit(from_account, amount); credit(to_account, amount); }"
)
UNRELATED_SNIPPET = (
    "function debounce(fn, ms) { let t; return (...a) => "
    "{ clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; }"
)


@pytest.fixture(scope="module")
def conn():
    connection = rebuild_db(":memory:", data_dir=DATA_DIR)
    yield connection
    connection.close()


def test_extract_code_signals_splits_identifiers_and_detects_domains() -> None:
    """Autogram extractor extracts snake/camel tokens and infers domain hints."""
    snippet = """
    fn transferFunds(fromBalance: u64, debitAmount: u64, tenant_id: &str) {
        assert!(fromBalance >= debitAmount);
    }
    """
    sig = extract_code_signals(snippet)
    assert "balance" in sig["tokens"]
    assert "amount" in sig["tokens"]
    assert "tenant" in sig["tokens"]
    assert "ledger" in sig["domain_hints"]
    assert "auth" in sig["domain_hints"]


def test_shared_tokenizer_contract_is_unchanged() -> None:
    """Extractors and clustering import these; the ranker's stemming must not leak into them."""
    assert tokenize_identifier("fromBalance") == ["balance"]
    assert tokenize_identifier("pending_holds_total") == ["pending", "holds", "total"]
    assert tokenize_identifier("HTTPServerError") == ["http", "server", "error"]
    assert tokenize_identifier("x") == []
    assert {"ledger", "auth", "workflow", "allocation", "consensus", "storage"} <= set(
        DOMAIN_SIGNAL_KEYWORDS
    )


def test_concept_lexicon_is_well_formed() -> None:
    """No member vanishes in tokenization, and no phrase collapses to a single bare word."""
    for concept, members in CONCEPT_LEXICON.items():
        assert members, concept
        assert len(set(members)) == len(members), f"duplicate member in {concept}"
        for member in members:
            tokens = query_mod.card_tokens(member)
            assert tokens, f"{concept}: {member!r} has no tokens"
            if len(member.split()) > 1:
                # The shared tokenizer drops its stopwords and one-letter words. A phrase that
                # loses all but one word would turn that word into a synonym on its own.
                assert len(tokens) > 1, f"{concept}: {member!r} collapses to {tokens}"
            else:
                assert tokens[0] not in query_mod._RANK_STOPWORDS, f"{concept}: {member!r}"


def test_empty_or_evidence_free_queries_return_no_hits(conn) -> None:
    """No query text, or text sharing nothing with any card, yields an empty result list."""
    for text in ("", "   \n\t", "();{}[] + - 42", "zzqx vvkpw qqjzt"):
        assert hybrid_query(conn, text) == []
        report = suggest_invariants(conn, text)
        assert report["results"] == []
        assert report["no_confident_match"] is True


def test_limit_must_be_a_positive_integer(conn) -> None:
    """A negative limit used to slice from the end and return almost everything."""
    for bad in (0, -1):
        with pytest.raises(ValueError):
            hybrid_query(conn, "balance", limit=bad)
    with pytest.raises(TypeError):
        hybrid_query(conn, "balance", limit="3")  # type: ignore[arg-type]
    assert len(hybrid_query(conn, LEDGER_SNIPPET, limit=2)) == 2


def test_filters_must_be_strings(conn) -> None:
    with pytest.raises(TypeError):
        hybrid_query(conn, "balance", domain=["ledger"])  # type: ignore[arg-type]


def test_every_hit_has_evidence_and_no_tier_gets_a_free_boost(conn) -> None:
    """Hits exist only because query terms matched; canonical items get no unconditional bonus."""
    hits = hybrid_query(conn, LEDGER_SNIPPET, limit=50)
    assert hits
    for hit in hits:
        assert hit["matched_terms"], hit["id"]
        assert hit["bm25_score"] > 0
        assert 0 < hit["score"] < 1
        assert hit["confident"] == (hit["score"] >= CONFIDENCE_THRESHOLD)
    assert [h["score"] for h in hits] == sorted((h["score"] for h in hits), reverse=True)


def test_scores_are_comparable_across_queries(conn) -> None:
    """The top score reflects the evidence, not a per-query rescaling to ~1."""
    strong = suggest_invariants(conn, LEDGER_SNIPPET)
    weak = suggest_invariants(conn, UNRELATED_SNIPPET)
    assert strong["no_confident_match"] is False
    assert strong["results"][0]["confident"] is True
    assert strong["results"][0]["tier"] in {"canonical", "empirical_cluster"}
    assert weak["no_confident_match"] is True
    assert all(not h["confident"] for h in weak["results"])
    weak_top = weak["results"][0]["score"] if weak["results"] else 0.0
    assert weak_top < CONFIDENCE_THRESHOLD <= strong["results"][0]["score"]
    assert strong["confidence_threshold"] == CONFIDENCE_THRESHOLD

    # More matching evidence must never lower the score of the same card.
    target = "ledger.non_negative_balances"
    short = {h["id"]: h for h in hybrid_query(conn, "balance", limit=50)}
    longer = {h["id"]: h for h in hybrid_query(conn, "balance overdraft withdraw", limit=50)}
    assert target in short and target in longer
    assert longer[target]["score"] > short[target]["score"]


def test_score_does_not_depend_on_filters_or_on_including_clusters(conn) -> None:
    """Document statistics are per tier, so a card's score is the same in every view."""
    base = {h["id"]: h["score"] for h in hybrid_query(conn, LEDGER_SNIPPET, limit=50)}
    no_clusters = hybrid_query(conn, LEDGER_SNIPPET, include_unmapped_clusters=False, limit=50)
    ledger_only = hybrid_query(conn, LEDGER_SNIPPET, domain="ledger", limit=50)
    assert no_clusters and ledger_only
    assert all(h["tier"] == "canonical" for h in no_clusters)
    assert all("ledger" in h["domains"] for h in ledger_only)
    for hit in no_clusters + ledger_only:
        assert hit["score"] == base[hit["id"]]
    assert hybrid_query(conn, LEDGER_SNIPPET, structural_pattern="NoSuchPattern") == []


def test_concept_lexicon_bridges_vocabulary(conn) -> None:
    """A synonym matches through its concept, weaker than the literal word would."""
    target = "ledger.non_negative_balances"
    synonym = {h["id"]: h for h in hybrid_query(conn, "wallet funds", limit=50)}
    literal = {h["id"]: h for h in hybrid_query(conn, "balance", limit=50)}
    assert target in synonym
    assert any(term.endswith("~balance") for term in synonym[target]["matched_terms"])
    assert literal[target]["score"] > synonym[target]["score"]

    without = suggest_invariants(conn, "wallet funds", expand_concepts=False, limit=50)
    assert target not in {h["id"] for h in without["results"]}


def test_ranker_is_deterministic(conn) -> None:
    assert hybrid_query(conn, LEDGER_SNIPPET) == hybrid_query(conn, LEDGER_SNIPPET)


def test_hybrid_query_and_vss_materialization(tmp_path: Path) -> None:
    """Hybrid query retrieves across Tier 1 and Tier 2 and VSS projection builds cleanly."""
    conn = rebuild_db(":memory:", data_dir=DATA_DIR)
    try:
        # DuckDB blocks UPDATE on PKs referenced by child FKs; verify via temp export + hydrate
        # or test with a fresh DB before child rows exist. Here we hydrate via Parquet.
        emb_dir = tmp_path / "emb"
        emb_dir.mkdir()
        conn.execute(
            f"""
            COPY (
                SELECT
                    invariant_id,
                    'test' AS embedding_model,
                    CASE
                        WHEN invariant_id = 'ledger.conserved_total_supply'
                        THEN [1.0, 0.0, 0.0]::FLOAT[]
                        ELSE [0.0, 1.0, 0.0]::FLOAT[]
                    END AS embedding
                FROM canonical_invariants
            ) TO '{emb_dir}/canonical_invariant_embeddings.parquet' (FORMAT PARQUET);
            """
        )
    finally:
        conn.close()

    conn = rebuild_db(":memory:", data_dir=DATA_DIR, embeddings_dir=emb_dir)
    try:
        conn.execute(
            """
            INSERT INTO invariant_clusters (
                cluster_id, algorithm, label, summary, structural_hint,
                domain_hints, member_count, centroid
            )
            VALUES (
                'cluster.replay_nonce', 'hdbscan', 'Monotonic replay nonce guard',
                'Rejects requests where nonce <= last_seen_nonce to prevent replay attacks.',
                'Monotonic', ['auth', 'security'], 47, [0.9, 0.1, 0.0]::FLOAT[]
            );
            """
        )

        # Hybrid text-only query on ledger transfer
        ledger_hits = hybrid_query(
            conn,
            "fn transfer(from_balance: u64, to_balance: u64, amount: u64)",
            limit=5,
        )
        assert len(ledger_hits) > 0
        top_ids = [h["id"] for h in ledger_hits[:3]]
        assert (
            "ledger.conserved_total_supply" in top_ids or "ledger.non_negative_balances" in top_ids
        )
        assert all(h["vector_score"] == 0.0 for h in ledger_hits)

        # A query embedding (API-only path) surfaces both Tier 1 and the Tier 2 cluster,
        # and contributes to the ranking score.
        vec_hits = hybrid_query(
            conn,
            "check_replay_nonce(nonce, last_seen_nonce)",
            query_embedding=[0.95, 0.05, 0.0],
            limit=5,
        )
        assert any(
            h["tier"] == "empirical_cluster" and h["id"] == "cluster.replay_nonce" for h in vec_hits
        )
        assert any(h["vector_score"] > 0.5 for h in vec_hits)

        # With an embedding, an item can be returned on vector similarity alone, but it is
        # never marked confident without lexical evidence.
        vec_only = hybrid_query(conn, "zzqx vvkpw", query_embedding=[1.0, 0.0, 0.0], limit=3)
        assert vec_only and vec_only[0]["id"] == "ledger.conserved_total_supply"
        assert all(not h["confident"] and not h["matched_terms"] for h in vec_only)

        # Materialize fixed-size FLOAT[3] projection table
        vss_info = materialize_vss_table(conn, "canonical_invariants", dim=3, create_hnsw=False)
        assert vss_info["dim"] == 3
        assert vss_info["row_count"] >= 10
    finally:
        conn.close()
