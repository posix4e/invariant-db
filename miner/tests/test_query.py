"""Tests for the hybrid Autogram + BM25 (+ optional vector) ranker and VSS materialization."""

import itertools
import json
import math
import sys
from pathlib import Path

import pytest

from invariant_miner import query as query_mod
from invariant_miner.query import (
    CLUSTER_CONFIDENCE_THRESHOLD,
    CLUSTER_COUNT_REFERENCE,
    CONCEPT_LEXICON,
    CONFIDENCE_THRESHOLD,
    DEFAULT_CANDIDATE_POOL,
    DOMAIN_SIGNAL_KEYWORDS,
    HNSW_MIN_ITEMS,
    QUERY_SIZE_REFERENCE,
    SCORE_HALF_SATURATION,
    DenseCandidateIndex,
    calibrated_lexical_score,
    clear_index_cache,
    confidence_threshold_for,
    extract_code_signals,
    hybrid_query,
    materialize_vss_table,
    suggest_invariants,
    tokenize_identifier,
)
from invariant_miner.query.ranker import _get_snapshot, _get_vector_index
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


def _calibrated_from_hit(hit: dict, *, n_clusters: int | None = None) -> float:
    """Recompute the calibrated lexical rank score from a hit's raw rounded `score`."""
    s = hit["score"]
    if s <= 0.0:
        return 0.0
    ev = SCORE_HALF_SATURATION * s / (1.0 - s)
    return calibrated_lexical_score(ev, hit["tier"], n_clusters=n_clusters)


def test_every_hit_has_evidence_and_no_tier_gets_a_free_boost(conn) -> None:
    """Hits exist only because query terms matched; ordering follows calibrated evidence."""
    hits = hybrid_query(conn, LEDGER_SNIPPET, limit=50)
    assert hits
    for hit in hits:
        assert hit["matched_terms"], hit["id"]
        assert hit["bm25_score"] > 0
        assert 0 < hit["score"] < 1
        assert hit["confident"] == (hit["score"] >= confidence_threshold_for(hit["tier"]))
    # Within each tier, raw `score` is strictly non-increasing; confident hits always precede
    # unconfident ones, confident hits sort by raw `score`, and unconfident hits sort by
    # calibrated evidence (`e / e*_tier`) when the top canonical hit matches >= 2 terms.
    for tier in ("canonical", "empirical_cluster"):
        tier_scores = [h["score"] for h in hits if h["tier"] == tier]
        assert tier_scores == sorted(tier_scores, reverse=True)
    conf_flags = [h["confident"] for h in hits]
    assert conf_flags == sorted(conf_flags, reverse=True)
    conf_scores = [h["score"] for h in hits if h["confident"]]
    assert conf_scores == sorted(conf_scores, reverse=True)
    unconf_cal = [_calibrated_from_hit(h) for h in hits if not h["confident"]]
    assert all(a >= b - 2e-4 for a, b in itertools.pairwise(unconf_cal))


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
            assert hit["confident"] == (hit["score"] >= confidence_threshold_for(hit["tier"]))


def test_length_scaling_never_changes_the_order_of_hits(conn) -> None:
    """The scale is one number per query, so it cancels out within AND across tiers."""
    long_query = "\n".join(_short_negatives()[:20]) + "\n" + LEDGER_SNIPPET
    hits = hybrid_query(conn, long_query, limit=50)
    assert len(hits) > 5
    # Within each tier, raw `bm25_score` and `score` stay non-increasing.
    for tier in ("canonical", "empirical_cluster"):
        raw_tier = [h["bm25_score"] for h in hits if h["tier"] == tier]
        score_tier = [h["score"] for h in hits if h["tier"] == tier]
        assert raw_tier == sorted(raw_tier, reverse=True)
        assert score_tier == sorted(score_tier, reverse=True)
    # Across tiers, confident hits sort by raw `bm25_score` and unconfident hits sort by
    # `bm25_score / e*(tier)` (both independent of `length_scale`).
    e_canon = SCORE_HALF_SATURATION * CONFIDENCE_THRESHOLD / (1.0 - CONFIDENCE_THRESHOLD)
    e_clust = (
        SCORE_HALF_SATURATION
        * CLUSTER_CONFIDENCE_THRESHOLD
        / (1.0 - CLUSTER_CONFIDENCE_THRESHOLD)
    )
    conf_raw = [h["bm25_score"] for h in hits if h["confident"]]
    assert conf_raw == sorted(conf_raw, reverse=True)
    unconf_ratios = [
        h["bm25_score"] / (e_clust if h["tier"] == "empirical_cluster" else e_canon)
        for h in hits
        if not h["confident"]
    ]
    assert all(a >= b - 2e-4 for a, b in itertools.pairwise(unconf_ratios))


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


def _benchmark_queries(*splits: str) -> list[str]:
    fixtures = json.loads((REPO_ROOT / "benchmarks" / "fixtures.json").read_text("utf-8"))
    return [fx["code"] for fx in fixtures if fx["split"] in splits]


def test_a_cluster_hit_needs_more_evidence_than_a_canonical_hit(conn) -> None:
    """Each tier has its own bar; raw scores stay unpenalized while ranking is calibrated."""
    assert CONFIDENCE_THRESHOLD < CLUSTER_CONFIDENCE_THRESHOLD < 1.0
    assert confidence_threshold_for("canonical") == CONFIDENCE_THRESHOLD
    assert confidence_threshold_for("empirical_cluster") == CLUSTER_CONFIDENCE_THRESHOLD

    between: dict[str, list[dict]] = {"canonical": [], "empirical_cluster": []}
    above: dict[str, list[dict]] = {"canonical": [], "empirical_cluster": []}
    for text in _benchmark_queries("lexical", "paraphrase", "negative"):
        report = suggest_invariants(conn, text, limit=50)
        hits = report["results"]
        # Confident hits always precede unconfident hits (an unconfident Tier 2 cluster
        # never displaces a confident Tier 1 canonical card), and per-tier raw scores stay
        # monotonically sorted.
        conf_flags = [h["confident"] for h in hits]
        assert conf_flags == sorted(conf_flags, reverse=True)
        for tier in ("canonical", "empirical_cluster"):
            tier_scores = [h["score"] for h in hits if h["tier"] == tier]
            assert tier_scores == sorted(tier_scores, reverse=True)
        assert report["confidence_threshold"] == CONFIDENCE_THRESHOLD
        assert report["cluster_confidence_threshold"] == CLUSTER_CONFIDENCE_THRESHOLD
        assert report["no_confident_match"] == (not any(h["confident"] for h in hits))
        for hit in hits:
            assert hit["confident"] == (hit["score"] >= confidence_threshold_for(hit["tier"]))
            if CONFIDENCE_THRESHOLD <= hit["score"] < CLUSTER_CONFIDENCE_THRESHOLD:
                between[hit["tier"]].append(hit)
            elif hit["score"] >= CLUSTER_CONFIDENCE_THRESHOLD:
                above[hit["tier"]].append(hit)

    # The band between the two thresholds is where the tiers are treated differently.
    assert between["canonical"] and all(h["confident"] for h in between["canonical"])
    assert between["empirical_cluster"]
    assert not any(h["confident"] for h in between["empirical_cluster"])
    # The stricter bar is a bar, not a ban: a cluster with enough evidence is confident.
    assert above["empirical_cluster"] and all(h["confident"] for h in above["empirical_cluster"])


def test_including_clusters_does_not_make_unrelated_code_look_confident(conn) -> None:
    """The default path ranks ~8 times as many candidates; that alone must not buy confidence.

    On the benchmark's short negatives the query as a whole may be confident at most twice
    as often as the calibration target of 5%, with clusters as without. With one threshold
    for both tiers the default path failed this (5 of 40), and every one of the extra
    queries was confident through a cluster alone.
    """
    negatives = _benchmark_queries("negative")
    assert len(negatives) >= 40
    confident = {True: 0, False: 0}
    one_threshold = 0
    for text in negatives:
        for clusters in (True, False):
            report = suggest_invariants(conn, text, include_unmapped_clusters=clusters)
            confident[clusters] += not report["no_confident_match"]
            if clusters:
                one_threshold += any(h["score"] >= CONFIDENCE_THRESHOLD for h in report["results"])
    assert confident[False] <= confident[True] <= 0.10 * len(negatives), confident
    # The defect this guards against is still visible in the scores themselves.
    assert one_threshold > 0.10 * len(negatives) >= confident[True], (one_threshold, confident)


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

        for bad_ident in ("", "123bad", "bad-name", "foo; DROP TABLE repos"):
            with pytest.raises(ValueError, match="Invalid SQL identifier"):
                materialize_vss_table(
                    conn, "canonical_invariants", dim=3, target_table=bad_ident, create_hnsw=False
                )
        for bad_dim in (True, False, "3"):
            with pytest.raises(TypeError):
                materialize_vss_table(
                    conn,
                    "canonical_invariants",
                    dim=bad_dim,  # type: ignore[arg-type]
                    create_hnsw=False,
                )
        for non_pos in (0, -2):
            with pytest.raises(ValueError):
                materialize_vss_table(conn, "canonical_invariants", dim=non_pos, create_hnsw=False)
    finally:
        conn.close()


def test_two_stage_candidate_pool_matches_exhaustive_scoring(conn) -> None:
    """Default Stage-1 inverted-index pruning reproduces exact top-10 results on `data/`."""
    queries = _benchmark_queries("lexical", "paraphrase", "negative")
    assert len(queries) == 150
    for text in queries:
        pooled = suggest_invariants(conn, text, limit=10, candidate_pool=DEFAULT_CANDIDATE_POOL)
        exact = suggest_invariants(conn, text, limit=10, candidate_pool=None)
        assert pooled == exact

    # Filtered queries prune *after* domain/pattern filtering so valid hits are never lost.
    for domain in ("ledger", "auth", "storage"):
        pooled = suggest_invariants(conn, LEDGER_SNIPPET, domain=domain, limit=10, candidate_pool=5)
        exact = suggest_invariants(
            conn, LEDGER_SNIPPET, domain=domain, limit=10, candidate_pool=None
        )
        assert pooled == exact

    for bad_pool in (0, -5):
        with pytest.raises(ValueError, match="candidate_pool"):
            suggest_invariants(conn, "balance", candidate_pool=bad_pool)
    for bad_type in (True, False, "10", 2.5):
        with pytest.raises(TypeError, match="candidate_pool"):
            suggest_invariants(conn, "balance", candidate_pool=bad_type)  # type: ignore[arg-type]


def test_tier1_canonical_cards_are_never_pruned_by_small_candidate_pool(conn) -> None:
    """Setting `candidate_pool=1` limits Tier 2 candidates without dropping Tier 1 cards."""
    full_canon = hybrid_query(conn, LEDGER_SNIPPET, include_unmapped_clusters=False, limit=50)
    assert len(full_canon) >= 3
    with_small_pool = hybrid_query(
        conn, LEDGER_SNIPPET, include_unmapped_clusters=True, limit=30, candidate_pool=1
    )
    canon_ids = {h["id"] for h in with_small_pool if h["tier"] == "canonical"}
    assert {h["id"] for h in full_canon} <= canon_ids


def test_index_cache_invalidates_on_insert_update_delete_and_open_transaction() -> None:
    """Cached per-connection index reflects INSERT, in-place UPDATE, DELETE, and BEGIN writes."""
    conn = rebuild_db(":memory:", data_dir=DATA_DIR)
    try:
        token = "xylophone_quasar_qxa"
        assert hybrid_query(conn, token) == []

        conn.execute(
            """
            INSERT INTO invariant_clusters (
                cluster_id, algorithm, label, summary, structural_hint, domain_hints, member_count
            ) VALUES (
                'cluster.cache_probe', 'leiden', 'Xylophone quasar rule',
                'Ensures xylophone_quasar_qxa holds.', 'Bounded', ['general'], 12
            )
            """
        )
        hits = hybrid_query(conn, token, limit=5)
        assert hits and hits[0]["id"] == "cluster.cache_probe"

        # In-place UPDATE (row count unchanged!) must still invalidate the cache.
        conn.execute(
            """
            UPDATE invariant_clusters
            SET label = 'Zirconium nebula rule',
                summary = 'Ensures zirconium_nebula_qxb holds.'
            WHERE cluster_id = 'cluster.cache_probe'
            """
        )
        assert hybrid_query(conn, token) == []
        updated = hybrid_query(conn, "zirconium_nebula_qxb", limit=5)
        assert updated and updated[0]["id"] == "cluster.cache_probe"

        # Uncommitted INSERT inside an explicit BEGIN transaction must be visible immediately.
        conn.execute("BEGIN")
        conn.execute(
            """
            INSERT INTO invariant_clusters (
                cluster_id, algorithm, label, summary, structural_hint, domain_hints, member_count
            ) VALUES (
                'cluster.tx_probe', 'leiden', 'Heliotrope prism rule',
                'Ensures heliotrope_prism_qxc inside tx.', 'Bounded', ['general'], 9
            )
            """
        )
        tx_hits = hybrid_query(conn, "heliotrope_prism_qxc", limit=5)
        assert tx_hits and tx_hits[0]["id"] == "cluster.tx_probe"
        conn.execute("ROLLBACK")
        assert hybrid_query(conn, "heliotrope_prism_qxc") == []

        # DELETE removes the cluster again, and clear_index_cache() works cleanly.
        conn.execute("DELETE FROM invariant_clusters WHERE cluster_id = 'cluster.cache_probe'")
        assert hybrid_query(conn, "zirconium_nebula_qxb") == []
        clear_index_cache()
        assert hybrid_query(conn, LEDGER_SNIPPET, limit=3)
    finally:
        conn.close()


def test_tier1_precedence_and_pure_tier2_discoverability(conn) -> None:
    """Confident Tier 1 wins over unconfident Tier 2, while pure Tier 2 queries stay #1."""
    fixtures = json.loads((REPO_ROOT / "benchmarks" / "fixtures.json").read_text("utf-8"))
    by_id = {fx["id"]: fx for fx in fixtures}
    # Confident canonical matches whose raw score used to be outranked by an unconfident
    # Tier 2 cluster (`0.50 <= c_score < k_score < 0.59`).
    for fid in ("para-aud-04", "para-ind-39"):
        fx = by_id[fid]
        report = suggest_invariants(conn, fx["code"], include_unmapped_clusters=True, limit=5)
        top = report["results"][0]
        assert top["tier"] == "canonical", (fid, top)
        assert top["id"] in fx["expected_invariants"], (fid, top)
        assert top["confident"] is True

    # With 25 canonical cards, `para-ind-04` sits just below 0.50 (`~0.497`, due to `~total` /
    # `~reserve` df increasing with `security.bounded_resource_allocation`) yet still beats a
    # higher raw-scoring unconfident cluster via corroborated evidence-ratio ranking.
    p04 = by_id["para-ind-04"]
    p04_rep = suggest_invariants(conn, p04["code"], include_unmapped_clusters=True, limit=5)
    assert p04_rep["results"][0]["tier"] == "canonical"
    assert p04_rep["results"][0]["id"] in p04["expected_invariants"]

    # Pure Tier 2 query with no strong canonical card: the right cluster ranks #1 & confident.
    c_conn = rebuild_db(":memory:", data_dir=DATA_DIR)
    try:
        c_conn.execute(
            """
            INSERT INTO invariant_clusters (
                cluster_id, algorithm, label, summary, structural_hint, domain_hints, member_count
            ) VALUES (
                'cluster.pure_utf8_bom', 'leiden',
                'UTF8 byte-order mark header alignment',
                'Checks utf8_bom_prefix, codepoint_stride, surrogate_pair_mask, and glyph_offset.',
                'Bounded', ['encoding'], 31
            )
            """
        )
        pure = suggest_invariants(
            c_conn,
            "assert!(utf8_bom_prefix && codepoint_stride > 0 && surrogate_pair_mask == glyph_offset)",
            include_unmapped_clusters=True,
            limit=5,
        )
        assert pure["no_confident_match"] is False
        assert pure["results"][0]["tier"] == "empirical_cluster"
        assert pure["results"][0]["id"] == "cluster.pure_utf8_bom"
        assert pure["results"][0]["confident"] is True

        # A single-term unconfident canonical hit (`own` -> core.exclusive_ownership) must NOT
        # displace a higher-scoring multi-term Tier 2 cluster lead.
        clu_lab_029 = by_id["clu-lab-029"]
        lead = suggest_invariants(conn, clu_lab_029["code"], include_unmapped_clusters=True, limit=5)
        exp_ids = {item["id"] for item in clu_lab_029["expected_clusters"]}
        assert lead["results"][0]["tier"] == "empirical_cluster"
        assert lead["results"][0]["id"] in exp_ids

        # Once a Tier 2 cluster clears its stricter bar (`confident=True`), a higher raw score
        # beats a lower-scoring confident canonical card (`clu-lab-003`).
        clu_lab_003 = by_id["clu-lab-003"]
        both_conf = suggest_invariants(
            conn, clu_lab_003["code"], include_unmapped_clusters=True, limit=5
        )
        assert both_conf["results"][0]["tier"] == "empirical_cluster"
        assert both_conf["results"][0]["confident"] is True
        assert both_conf["results"][0]["id"] in {
            item["id"] for item in clu_lab_003["expected_clusters"]
        }
    finally:
        c_conn.close()


def test_calibrated_threshold_scales_logarithmically_above_reference_cluster_count() -> None:
    """Tier 2 confidence bar stays at 0.59 up to 167 clusters and grows monotonically above it."""
    assert confidence_threshold_for("canonical", n_clusters=10_000) == CONFIDENCE_THRESHOLD
    for small in (None, 0, 1, 20, CLUSTER_COUNT_REFERENCE):
        assert (
            confidence_threshold_for("empirical_cluster", n_clusters=small)
            == CLUSTER_CONFIDENCE_THRESHOLD
        )

    sizes = (CLUSTER_COUNT_REFERENCE, 500, 878, 2_361, 10_000, 50_000)
    thresholds = [confidence_threshold_for("empirical_cluster", n_clusters=n) for n in sizes]
    assert thresholds == sorted(thresholds)
    assert len(set(thresholds)) == len(sizes)
    assert all(CLUSTER_CONFIDENCE_THRESHOLD <= t < 1.0 for t in thresholds)

    # At every cluster count, `calibrated_lexical_score` maps `e*(t_2(N))` to `0.50`.
    for n, thr in zip(sizes, thresholds, strict=True):
        ev = SCORE_HALF_SATURATION * thr / (1.0 - thr)
        assert calibrated_lexical_score(ev, "empirical_cluster", n_clusters=n) == pytest.approx(
            CONFIDENCE_THRESHOLD, abs=1e-12
        )

    # End-to-end DB with > CLUSTER_COUNT_REFERENCE unmapped clusters uses the scaled bar.
    s_conn = rebuild_db(":memory:", data_dir=DATA_DIR)
    try:
        extra = [
            (
                f"cluster.synth_{i:04d}",
                "leiden",
                f"Synthetic widget check {i}",
                f"Guard over synth_alpha_{i} and synth_beta_{i}.",
                "Bounded",
                ["general"],
                8,
            )
            for i in range(400)
        ]
        s_conn.executemany(
            """
            INSERT INTO invariant_clusters (
                cluster_id, algorithm, label, summary, structural_hint, domain_hints, member_count
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            extra,
        )
        n_total = s_conn.execute("SELECT COUNT(*) FROM v_agent_unmapped_clusters").fetchone()[0]
        assert n_total == CLUSTER_COUNT_REFERENCE + 400
        expected_thr = confidence_threshold_for("empirical_cluster", n_clusters=n_total)
        assert expected_thr > CLUSTER_CONFIDENCE_THRESHOLD
        report = suggest_invariants(s_conn, "synth_alpha_0001 synth_beta_0001", limit=5)
        assert report["cluster_confidence_threshold"] == pytest.approx(expected_thr, abs=1e-4)
        for hit in report["results"]:
            if hit["tier"] == "empirical_cluster":
                assert hit["confident"] == (hit["score"] >= expected_thr)
    finally:
        s_conn.close()


def _seed_dense_clusters(n_clusters: int, dim: int = 8):
    conn = rebuild_db(":memory:", data_dir=DATA_DIR)
    rows = []
    for i in range(n_clusters):
        vec = [0.0] * dim
        if i == 0:
            # Pure dense target: zero lexical overlap with query, exact cosine 1.0.
            vec[0] = 1.0
            label = "Opaque centroid target"
            summary = "Completely distinct phrasing with qzxv_marker."
            dom = ["storage"]
        elif i == 1:
            # Zero-norm vector must be safely ignored without producing NaN.
            label = "Zero vector cluster"
            summary = "Has all-zero centroid."
            dom = ["storage"]
        else:
            vec[1 + (i % (dim - 1))] = 1.0
            label = f"Lexical decoy balance check {i}"
            summary = f"Repeats decoy_token_{i} and balance guard."
            dom = ["ledger"]
        rows.append((f"cluster.dense_{i:03d}", "leiden", label, summary, "Bounded", dom, 10, vec))
    conn.executemany(
        """
        INSERT INTO invariant_clusters (
            cluster_id, algorithm, label, summary, structural_hint,
            domain_hints, member_count, centroid
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?::FLOAT[])
        """,
        rows,
    )
    return conn


def test_dense_candidate_union_numpy_fallback_when_hnswlib_absent(monkeypatch) -> None:
    """When `hnswlib` is unavailable, Stage-1 dense union falls back cleanly to NumPy cosine."""
    monkeypatch.setitem(sys.modules, "hnswlib", None)
    clear_index_cache()
    conn = _seed_dense_clusters(HNSW_MIN_ITEMS + 10, dim=8)
    try:
        q_vec = [1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
        hits = hybrid_query(
            conn,
            "balance decoy_token_5",
            query_embedding=q_vec,
            limit=10,
            candidate_pool=5,
        )
        snap = _get_snapshot(conn, need_clusters=True)
        vidx = _get_vector_index(conn, snap, "empirical_cluster", 8)
        assert vidx.backend == "numpy"
        # Dense target has zero lexical overlap yet is surfaced by the Stage-1 dense union.
        by_id = {h["id"]: h for h in hits}
        assert "cluster.dense_000" in by_id
        assert by_id["cluster.dense_000"]["vector_score"] == pytest.approx(1.0, abs=1e-4)
        assert by_id["cluster.dense_000"]["confident"] is False
        # Zero-norm cluster must not produce NaN.
        assert all(math.isfinite(h["score"]) and math.isfinite(h["vector_score"]) for h in hits)
        # Domain filter retains the dense storage cluster.
        filtered = hybrid_query(
            conn, "zzqx_none", query_embedding=q_vec, domain="storage", limit=5, candidate_pool=3
        )
        assert filtered and filtered[0]["id"] == "cluster.dense_000"
        # Non-finite or zero-norm query vectors degrade gracefully to lexical-only (0.0 vector).
        assert vidx.top_k([0.0] * 8, 5) == []
        assert vidx.top_k([float("nan")] + [0.0] * 7, 5) == []
    finally:
        conn.close()
        clear_index_cache()


def test_dense_candidate_union_with_hnswlib_backend() -> None:
    """With `[scale]` `hnswlib` installed, Stage-1 dense union uses HNSW and supports filters."""
    pytest.importorskip("hnswlib")
    clear_index_cache()
    conn = _seed_dense_clusters(HNSW_MIN_ITEMS + 20, dim=8)
    try:
        q_vec = [1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
        hits = hybrid_query(
            conn,
            "balance decoy_token_7",
            query_embedding=q_vec,
            limit=10,
            candidate_pool=5,
        )
        snap = _get_snapshot(conn, need_clusters=True)
        vidx = _get_vector_index(conn, snap, "empirical_cluster", 8)
        assert vidx.backend == "hnswlib"
        assert vidx.size == HNSW_MIN_ITEMS + 19  # zero-norm centroid excluded
        by_id = {h["id"]: h for h in hits}
        assert "cluster.dense_000" in by_id
        assert by_id["cluster.dense_000"]["vector_score"] == pytest.approx(1.0, abs=1e-4)
        # Filtered query still recovers the sole matching storage cluster via HNSW/exact fallback.
        filtered = hybrid_query(
            conn, "zzqx_none", query_embedding=q_vec, domain="storage", limit=5, candidate_pool=3
        )
        assert [h["id"] for h in filtered] == ["cluster.dense_000"]

        # Direct parity check between hnswlib and numpy backend on normalized unit vectors.
        idx_np = DenseCandidateIndex([0, 1, 2], [[1, 0, 0], [0, 1, 0], [0, 0, 1]], 3, use_hnsw=False)
        idx_hw = DenseCandidateIndex([0, 1, 2], [[1, 0, 0], [0, 1, 0], [0, 0, 1]], 3, use_hnsw=True)
        assert idx_np.backend == "numpy" and idx_hw.backend == "hnswlib"
        assert idx_hw.top_k([0.9, 0.2, 0.0], 2) == idx_np.top_k([0.9, 0.2, 0.0], 2) == [0, 1]
    finally:
        conn.close()
        clear_index_cache()
