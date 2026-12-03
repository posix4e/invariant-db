"""Tests for the hybrid Autogram + BM25 (+ optional vector) ranker and VSS materialization."""

import json
import math
from pathlib import Path

import pytest

from invariant_miner import query as query_mod
from invariant_miner.query import (
    CONCEPT_LEXICON,
    CONFIDENCE_THRESHOLD,
    DOMAIN_SIGNAL_KEYWORDS,
    QUERY_SIZE_REFERENCE,
    SCORE_HALF_SATURATION,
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

    # Below the reference size nothing is scaled for length, so more matching evidence
    # never lowers the score of the same card.
    target = "ledger.non_negative_balances"
    short = {h["id"]: h for h in hybrid_query(conn, "balance", limit=50)}
    longer = {h["id"]: h for h in hybrid_query(conn, "balance overdraft withdraw", limit=50)}
    assert target in short and target in longer
    assert longer[target]["score"] > short[target]["score"]


def _query_size(text: str) -> float:
    weights = query_mod._query_weights(query_mod._analyze(text))
    return sum(w for term, w in weights.items() if not term.startswith("~"))


def _short_negatives() -> list[str]:
    fixtures = json.loads((REPO_ROOT / "benchmarks" / "fixtures.json").read_text("utf-8"))
    return [fx["code"] for fx in fixtures if fx["split"] == "negative"]


def test_length_scale_is_one_up_to_the_reference_size_then_a_square_root() -> None:
    """Small queries score on raw evidence; larger ones are scaled by sqrt(reference/size)."""
    scale = query_mod._length_scale
    assert scale({}) == 1.0
    assert scale({"balance": 1.0}) == 1.0
    assert scale({f"t{i}": 1.0 for i in range(int(QUERY_SIZE_REFERENCE))}) == 1.0
    four_times = {f"t{i}": 1.0 for i in range(int(4 * QUERY_SIZE_REFERENCE))}
    assert scale(four_times) == pytest.approx(0.5)
    # Concept keys are a second route to credit for a token already counted, not more query.
    assert scale({**four_times, "~balance": 0.8, "~fee": 0.8}) == pytest.approx(0.5)
    # A generic code word adds as little to the size as it can add to the evidence.
    generic = {f"g{i}": query_mod.GENERIC_WEIGHT for i in range(20)}
    assert sum(generic.values()) < QUERY_SIZE_REFERENCE and scale(generic) == 1.0


def test_score_is_the_squashed_evidence_scaled_for_query_size(conn) -> None:
    """`score` follows from `bm25_score` and the query's size alone, on short and long queries."""
    long_query = LEDGER_SNIPPET + "\n" + "\n".join(_short_negatives()[:12])
    assert _query_size(LEDGER_SNIPPET) <= QUERY_SIZE_REFERENCE < _query_size(long_query)
    for text in (LEDGER_SNIPPET, long_query):
        scale = math.sqrt(QUERY_SIZE_REFERENCE / max(_query_size(text), QUERY_SIZE_REFERENCE))
        hits = hybrid_query(conn, text, limit=50)
        assert hits
        for hit in hits:
            evidence = hit["bm25_score"] * scale
            expected = evidence / (evidence + SCORE_HALF_SATURATION)
            assert hit["score"] == pytest.approx(expected, abs=2e-4)
            assert hit["confident"] == (hit["score"] >= CONFIDENCE_THRESHOLD)


def test_length_scaling_never_changes_the_order_of_hits(conn) -> None:
    """The scale is one number per query, so hits stay ordered by their raw evidence."""
    long_query = "\n".join(_short_negatives()[:20]) + "\n" + LEDGER_SNIPPET
    hits = hybrid_query(conn, long_query, limit=50)
    assert len(hits) > 5
    raw = [h["bm25_score"] for h in hits]
    assert raw == sorted(raw, reverse=True)
    assert [h["score"] for h in hits] == sorted((h["score"] for h in hits), reverse=True)


def test_unrelated_code_does_not_gain_confidence_with_length(conn) -> None:
    """Joining unrelated snippets into one long query must not make it look confident.

    The benchmark's short negatives are joined k at a time. With the raw evidence, which is
    what the score was before it was normalised for query size, every query of 8 joined
    negatives was confident; the normalised score must stay as rare at 8 as it is at 1.
    """
    negatives = _short_negatives()
    assert len(negatives) >= 40

    def confident_rates(k: int) -> tuple[float, float]:
        chunks = ["\n".join(negatives[i : i + k]) for i in range(0, len(negatives) - k + 1, k)]
        normalised = raw = 0
        for chunk in chunks:
            top = hybrid_query(conn, chunk, include_unmapped_clusters=False, limit=1)
            if not top:
                continue
            normalised += top[0]["confident"]
            evidence = top[0]["bm25_score"]
            raw += evidence / (evidence + SCORE_HALF_SATURATION) >= CONFIDENCE_THRESHOLD
        return normalised / len(chunks), raw / len(chunks)

    rates = {k: confident_rates(k) for k in (1, 2, 4, 8)}
    for k, (normalised, _raw) in rates.items():
        assert normalised <= 0.10, (k, rates)
    assert rates[8][0] <= rates[1][0], rates
    # The defect this guards against: without normalisation, length alone buys confidence.
    assert rates[8][1] >= 0.8 > rates[1][1], rates


def test_a_long_query_that_is_on_topic_throughout_stays_confident(conn) -> None:
    """Normalisation must not cost a long query its confidence when all of it is relevant."""
    fixtures = json.loads((REPO_ROOT / "benchmarks" / "fixtures.json").read_text("utf-8"))
    target = "consensus.quorum_agreement"
    on_topic = "\n".join(
        fx["code"]
        for fx in fixtures
        if fx["split"] == "paraphrase" and fx["expected_invariants"][0] == target
    )
    assert _query_size(on_topic) > 3 * QUERY_SIZE_REFERENCE
    report = suggest_invariants(conn, on_topic, include_unmapped_clusters=False, limit=3)
    assert report["no_confident_match"] is False
    assert report["results"][0]["id"] == target and report["results"][0]["confident"]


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
