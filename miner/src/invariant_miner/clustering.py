"""Unsupervised semantic clustering, cluster synthesis, and canonical linking."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from typing import Any, Protocol

import duckdb
import httpx
import numpy as np
from sklearn.cluster import HDBSCAN

from invariant_miner.query import DOMAIN_SIGNAL_KEYWORDS


class ClusterSynthesizer(Protocol):
    """Protocol for synthesizing cluster summaries, structural hints, and domain tags."""

    def synthesize(
        self,
        *,
        cluster_id: str,
        member_vars: list[str],
        sample_exprs: list[str],
        source_kinds: list[str],
    ) -> dict[str, Any]:
        """Return `{label, summary, structural_hint, domain_hints}` for a cluster."""


_STRUCTURAL_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Conserved", ("total", "sum", "supply", "conservation", "balance_before", "net")),
    ("NonNegative", ("balance", "withdraw", "debit", "available", ">= 0", "> 0", "nonneg")),
    (
        "Bounded",
        ("capacity", "limit", "max", "min", "quota", "threshold", "rate", "slippage", "<=", "<"),
    ),
    (
        "Monotonic",
        ("epoch", "term", "nonce", "seq", "version", "offset", "height", "timestamp", "monotonic"),
    ),
    ("Exclusive", ("owner", "holder", "lease", "lock", "leader", "exclusive")),
    ("Idempotent", ("idempoten", "retry", "dedup", "processed", "seen")),
    ("Referential", ("foreign", "references", "exists", "valid", "parent", "index")),
    ("DisjointAlloc", ("disjoint", "overlap", "interval", "slot", "booking", "exclude")),
    ("RoundTrip", ("encode", "decode", "roundtrip", "serialize", "deserialize")),
    ("Frame", ("tenant", "isolated", "untouched", "frame", "partition")),
)


class DeterministicClusterSynthesizer:
    """Rule-based placeholder labeller used until a cluster has been reviewed.

    It only looks at whole name tokens and at operators, never at substrings of identifiers
    (so `borrow_rate` does not make a cluster "rate limiting"). Its labels are prefixed
    `Unreviewed:`; curated labels, noise tags and canonical links come from the reviewed label
    file applied by `cluster_review.apply_cluster_labels`.
    """

    def synthesize(
        self,
        *,
        cluster_id: str,
        member_vars: list[str],
        sample_exprs: list[str],
        source_kinds: list[str],
    ) -> dict[str, Any]:
        """Synthesize placeholder metadata from name-token frequency and operators."""
        var_counts = Counter(member_vars)
        top_vars = [v for v, _ in var_counts.most_common(4)]
        var_set = set(member_vars)
        joined = " ".join(sample_exprs).lower()

        structural_hint = "Bounded"
        for pattern, cues in _STRUCTURAL_RULES:
            word_cues = {c for c in cues if c.isidentifier()}
            symbol_cues = [c for c in cues if not c.isidentifier()]
            if var_set.intersection(word_cues) or any(c in joined for c in symbol_cues):
                structural_hint = pattern
                break

        domains: list[str] = []
        for dom, kws in DOMAIN_SIGNAL_KEYWORDS.items():
            if var_set.intersection(kws):
                domains.append(dom)
        if not domains:
            domains = ["general"]

        kind_summary = ", ".join(k for k, _ in Counter(source_kinds).most_common(2))
        var_desc = ", ".join(top_vars[:3]) if top_vars else "state fields"
        label = f"Unreviewed: {structural_hint} guard on {var_desc}"
        summary = (
            f"Unreviewed cluster ({kind_summary}) whose most frequent names are {var_desc}. "
            f"Representative expressions: {'; '.join(sample_exprs[:2])[:220]}"
        )
        return {
            "label": label[:120],
            "summary": summary,
            "structural_hint": structural_hint,
            "domain_hints": domains[:4],
        }


class OpenAICompatibleSynthesizer:
    """Optional LLM-backed cluster synthesizer with deterministic fallback."""

    def __init__(
        self,
        api_key: str,
        model: str = "gpt-4o-mini",
        base_url: str = "https://api.openai.com/v1",
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.base_url = base_url.rstrip("/")
        self._fallback = DeterministicClusterSynthesizer()

    def synthesize(
        self,
        *,
        cluster_id: str,
        member_vars: list[str],
        sample_exprs: list[str],
        source_kinds: list[str],
    ) -> dict[str, Any]:
        """Call chat completions for cluster labeling, falling back safely on error."""
        prompt = {
            "cluster_id": cluster_id,
            "top_variables": [v for v, _ in Counter(member_vars).most_common(8)],
            "source_kinds": list(set(source_kinds)),
            "samples": sample_exprs[:6],
        }
        try:
            with httpx.Client(timeout=20.0) as client:
                resp = client.post(
                    f"{self.base_url}/chat/completions",
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    json={
                        "model": self.model,
                        "response_format": {"type": "json_object"},
                        "messages": [
                            {
                                "role": "system",
                                "content": (
                                    "Return JSON with keys: label, summary, structural_hint, "
                                    "domain_hints (list of short lowercase domain strings)."
                                ),
                            },
                            {"role": "user", "content": json.dumps(prompt)},
                        ],
                    },
                )
                resp.raise_for_status()
                content = resp.json()["choices"][0]["message"]["content"]
                parsed = json.loads(content)
                if "label" in parsed and "summary" in parsed:
                    return {
                        "label": str(parsed["label"])[:120],
                        "summary": str(parsed["summary"]),
                        "structural_hint": str(parsed.get("structural_hint", "Bounded")),
                        "domain_hints": list(parsed.get("domain_hints", ["general"])),
                    }
        except (httpx.HTTPError, KeyError, ValueError):
            pass
        return self._fallback.synthesize(
            cluster_id=cluster_id,
            member_vars=member_vars,
            sample_exprs=sample_exprs,
            source_kinds=source_kinds,
        )


def cluster_predicates(
    conn: duckdb.DuckDBPyConnection,
    *,
    min_cluster_size: int = 8,
    min_samples: int = 3,
    synthesizer: ClusterSynthesizer | None = None,
) -> dict[str, int]:
    """Run HDBSCAN over `mined_predicates.embedding`, synthesize labels, and persist clusters."""
    rows = conn.execute(
        """
        SELECT
            predicate_id,
            source_kind,
            COALESCE(raw_expression, normalized_expr) AS expr_text,
            variable_names,
            embedding
        FROM mined_predicates
        WHERE embedding IS NOT NULL
        ORDER BY predicate_id ASC
        """
    ).fetchall()
    if not rows:
        return {"predicates": 0, "clusters": 0, "memberships": 0}

    synth = synthesizer or DeterministicClusterSynthesizer()
    pred_ids = [r[0] for r in rows]
    source_kinds = [r[1] for r in rows]
    exprs = [r[2] or "" for r in rows]
    var_lists = [r[3] or [] for r in rows]
    mat = np.array([r[4] for r in rows], dtype=np.float32)

    if len(rows) >= min_cluster_size:
        eff_min_samples = min(min_samples, max(1, min_cluster_size - 1))
        clusterer = HDBSCAN(
            min_cluster_size=min_cluster_size,
            min_samples=eff_min_samples,
            metric="euclidean",
            copy=True,
        )
        labels = clusterer.fit_predict(mat)
    else:
        labels = np.zeros(len(rows), dtype=int)

    # Clear previous cluster state cleanly
    conn.execute("DELETE FROM invariant_cluster_links")
    conn.execute("DELETE FROM cluster_memberships")
    conn.execute("DELETE FROM invariant_clusters")

    grouped: dict[int, list[int]] = {}
    for idx, lbl in enumerate(labels.tolist()):
        if lbl < 0:
            continue
        grouped.setdefault(lbl, []).append(idx)

    cluster_rows: list[tuple[Any, ...]] = []
    membership_rows: list[tuple[Any, ...]] = []

    for lbl, indices in sorted(grouped.items()):
        sub_mat = mat[indices]
        centroid = sub_mat.mean(axis=0)
        norm = float(np.linalg.norm(centroid))
        if norm > 0:
            centroid = centroid / norm
        centroid_list = centroid.astype(np.float32).tolist()

        member_vars = [v for i in indices for v in var_lists[i]]
        sample_exprs = [exprs[i] for i in indices[:6]]
        member_kinds = [source_kinds[i] for i in indices]

        # The id is derived from the full member set, so it is independent of HDBSCAN's label
        # numbering and changes whenever membership changes: a reviewed label can never be
        # applied silently to a different set of predicates.
        member_key = "|".join(sorted(pred_ids[i] for i in indices))
        cid_hash = hashlib.sha256(f"members:{member_key}".encode()).hexdigest()[:12]
        cluster_id = f"cluster:{cid_hash}"
        meta = synth.synthesize(
            cluster_id=cluster_id,
            member_vars=member_vars,
            sample_exprs=sample_exprs,
            source_kinds=member_kinds,
        )
        cluster_rows.append(
            (
                cluster_id,
                "hdbscan",
                meta["label"],
                meta["summary"],
                meta["structural_hint"],
                meta["domain_hints"],
                len(indices),
                centroid_list,
            )
        )

        # Confidence = cosine similarity to normalized centroid (since rows are L2-normalized)
        for i in indices:
            vec = mat[i]
            vnorm = float(np.linalg.norm(vec))
            conf = float(np.dot(vec / vnorm, centroid)) if vnorm > 0 else 0.5
            membership_rows.append((cluster_id, pred_ids[i], max(0.0, min(1.0, conf))))

    if cluster_rows:
        conn.executemany(
            """
            INSERT INTO invariant_clusters (
                cluster_id, algorithm, label, summary, structural_hint,
                domain_hints, member_count, centroid
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            cluster_rows,
        )
    if membership_rows:
        conn.executemany(
            """
            INSERT INTO cluster_memberships (cluster_id, predicate_id, confidence)
            VALUES (?, ?, ?)
            """,
            membership_rows,
        )

    return {
        "predicates": len(rows),
        "clusters": len(cluster_rows),
        "memberships": len(membership_rows),
    }


def link_clusters_to_canonical(
    conn: duckdb.DuckDBPyConnection,
    *,
    min_confidence_ratio: float = 0.75,
) -> int:
    """Link high-affinity empirical clusters to curated Tier 1 `canonical_invariants`."""
    clusters = conn.execute(
        """
        SELECT cluster_id, label, structural_hint, domain_hints, summary
        FROM invariant_clusters
        ORDER BY member_count DESC
        """
    ).fetchall()
    canonicals = conn.execute(
        """
        SELECT invariant_id, structural_pattern, domains, when_to_use, summary
        FROM canonical_invariants
        ORDER BY invariant_id ASC
        """
    ).fetchall()

    links: list[tuple[str, str, str]] = []
    for cid, label, hint, dom_hints, c_summary in clusters:
        c_tokens = set((label + " " + (c_summary or "")).lower().split())
        c_domains = set(dom_hints or [])
        best_inv: str | None = None
        best_score = 0.0
        for inv_id, pattern, domains, when_to_use, inv_summary in canonicals:
            score = 0.0
            if hint and pattern and hint == pattern:
                score += 0.5
            if c_domains.intersection(domains or []):
                score += 0.25
            w_tokens = {w.lower() for w in (when_to_use or [])}
            if c_tokens.intersection(w_tokens):
                score += 0.25
            if score > best_score:
                best_score = score
                best_inv = inv_id
        if best_inv is not None and best_score >= min_confidence_ratio:
            links.append(
                (
                    best_inv,
                    cid,
                    f"Auto-linked via structural_pattern + domain overlap (score={best_score:.2f})",
                )
            )

    if links:
        conn.executemany(
            """
            INSERT OR IGNORE INTO invariant_cluster_links (invariant_id, cluster_id, support_notes)
            VALUES (?, ?, ?)
            """,
            links,
        )
    return len(links)
