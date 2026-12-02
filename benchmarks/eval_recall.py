"""Recall & MRR evaluation benchmark for invariant-db agent retrieval."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from invariant_miner.embeddings import LocalLSAEmbeddingProvider
from invariant_miner.normalizer import build_invariant_card
from invariant_miner.query import extract_code_signals, hybrid_query
from invariant_miner.snapshots import rebuild_db


def _keyword_baseline_rank(conn: Any, query_text: str, limit: int = 10) -> list[str]:
    """Naive substring/keyword baseline without Autogram splitting or BM25."""
    words = {w.lower() for w in query_text.split() if len(w) >= 3}
    rows = conn.execute(
        "SELECT invariant_id, name, summary FROM canonical_invariants ORDER BY invariant_id ASC"
    ).fetchall()
    scored: list[tuple[int, str]] = []
    for inv_id, name, summary in rows:
        hay = f"{inv_id} {name} {summary}".lower()
        hits = sum(1 for w in words if w in hay)
        scored.append((hits, inv_id))
    scored.sort(key=lambda x: (-x[0], x[1]))
    return [inv_id for _, inv_id in scored[:limit]]


def _score_rankings(
    ranked_ids: list[str],
    expected_ids: list[str],
) -> dict[str, float]:
    expected_set = set(expected_ids)
    r1 = 1.0 if ranked_ids[:1] and ranked_ids[0] in expected_set else 0.0
    r3 = 1.0 if any(x in expected_set for x in ranked_ids[:3]) else 0.0
    r5 = 1.0 if any(x in expected_set for x in ranked_ids[:5]) else 0.0
    rr = 0.0
    for idx, item in enumerate(ranked_ids, start=1):
        if item in expected_set:
            rr = 1.0 / idx
            break
    return {"r1": r1, "r3": r3, "r5": r5, "mrr": rr}


def evaluate(
    *,
    data_dir: Path,
    fixtures_path: Path,
) -> dict[str, Any]:
    """Evaluate baseline vs offline hybrid vs full hybrid (with LSA embeddings) on held-out tasks."""
    fixtures = json.loads(fixtures_path.read_text(encoding="utf-8"))
    conn = rebuild_db(":memory:", data_dir=data_dir)

    try:
        # Fit local LSA embedder over canonical invariant cards to evaluate dense+hybrid mode
        canon_rows = conn.execute(
            """
            SELECT invariant_id, name, structural_pattern, domains, summary,
                   when_to_use, common_exceptions, inductive_helpers
            FROM canonical_invariants
            ORDER BY invariant_id ASC
            """
        ).fetchall()
        provider = LocalLSAEmbeddingProvider(n_components=128)
        cards = [
            build_invariant_card(
                name=r[1],
                structural_pattern=r[2],
                domains=r[3] or [],
                summary=r[4],
                when_to_use=r[5] or [],
                common_exceptions=r[6] or [],
                inductive_helpers=r[7] or [],
            )
            for r in canon_rows
        ]
        vectors = provider.fit_embed(cards)

        # Hydrate canonical embeddings into temp-safe DB (clear child FKs briefly)
        bindings = conn.execute("SELECT * FROM lean_bindings").fetchall()
        links = conn.execute("SELECT * FROM invariant_cluster_links").fetchall()
        conn.execute("DELETE FROM lean_bindings")
        conn.execute("DELETE FROM invariant_cluster_links")
        conn.execute("CREATE TEMP TABLE _bench_emb (id VARCHAR, model VARCHAR, vec FLOAT[])")
        conn.executemany(
            "INSERT INTO _bench_emb VALUES (?, ?, ?)",
            [(r[0], provider.model_name, vec) for r, vec in zip(canon_rows, vectors, strict=True)],
        )
        conn.execute(
            """
            UPDATE canonical_invariants AS ci
            SET embedding_model = b.model,
                embedding = b.vec
            FROM _bench_emb AS b
            WHERE ci.invariant_id = b.id
            """
        )
        if links:
            conn.executemany("INSERT INTO invariant_cluster_links VALUES (?, ?, ?)", links)
        if bindings:
            conn.executemany("INSERT INTO lean_bindings VALUES (?, ?, ?, ?, ?, ?, ?)", bindings)

        # Build lookup for exception / helper hit checks
        meta_by_id = {
            r[0]: {
                "exceptions": " ".join(r[6] or []).lower(),
                "helpers": " ".join(r[7] or []).lower(),
            }
            for r in canon_rows
        }

        modes = ("keyword_baseline", "offline_hybrid", "full_hybrid")
        agg: dict[str, list[dict[str, float]]] = {m: [] for m in modes}
        exc_hits = 0
        helper_hits = 0

        for task in fixtures:
            code = task["code"]
            expected = task["expected_invariants"]

            kw_ids = _keyword_baseline_rank(conn, code, limit=10)
            agg["keyword_baseline"].append(_score_rankings(kw_ids, expected))

            off_hits = hybrid_query(conn, code, include_unmapped_clusters=False, limit=10)
            off_ids = [h["id"] for h in off_hits]
            agg["offline_hybrid"].append(_score_rankings(off_ids, expected))

            q_vec = provider.embed_query(" ".join(extract_code_signals(code)["tokens"]) or code)
            full_hits = hybrid_query(
                conn,
                code,
                query_embedding=q_vec,
                include_unmapped_clusters=False,
                limit=10,
            )
            full_ids = [h["id"] for h in full_hits]
            agg["full_hybrid"].append(_score_rankings(full_ids, expected))

            top3_exc = " ".join(meta_by_id.get(i, {}).get("exceptions", "") for i in full_ids[:3])
            top3_hlp = " ".join(meta_by_id.get(i, {}).get("helpers", "") for i in full_ids[:3])
            if any(kw.lower() in top3_exc for kw in task.get("expected_exception_keywords", [])):
                exc_hits += 1
            if any(kw.lower() in top3_hlp for kw in task.get("expected_helper_keywords", [])):
                helper_hits += 1

        n = max(len(fixtures), 1)
        summary: dict[str, Any] = {"num_tasks": len(fixtures), "methods": {}}
        for mode, rows in agg.items():
            summary["methods"][mode] = {
                "recall@1": round(sum(r["r1"] for r in rows) / n, 4),
                "recall@3": round(sum(r["r3"] for r in rows) / n, 4),
                "recall@5": round(sum(r["r5"] for r in rows) / n, 4),
                "mrr": round(sum(r["mrr"] for r in rows) / n, 4),
            }
        summary["full_hybrid_exception_hit@3"] = round(exc_hits / n, 4)
        summary["full_hybrid_helper_hit@3"] = round(helper_hits / n, 4)
        return summary
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for recall benchmark."""
    repo_root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description="Evaluate invariant-db retrieval recall.")
    parser.add_argument("--data-dir", default=str(repo_root / "data"))
    parser.add_argument("--fixtures", default=str(repo_root / "benchmarks" / "fixtures.json"))
    args = parser.parse_args(argv)
    report = evaluate(data_dir=Path(args.data_dir), fixtures_path=Path(args.fixtures))
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
