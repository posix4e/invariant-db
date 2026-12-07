"""Deterministic DuckDB -> Markdown catalog exporter for invariant-db."""

from __future__ import annotations

import re
import shutil
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import quote

import duckdb

PATTERN_METADATA: dict[str, tuple[str, str, str]] = {
    "Conserved": (
        "`measure s' = measure s` across every step",
        "Sum decomposition over `Finsupp`/`Finset`; clearing/fee account conservation",
        "Explicit mint/burn operations; rounding dust",
    ),
    "NonNegative": (
        "`∀ k ∉ exempt, 0 ≤ val s k`",
        "Precondition guards on debits (`amount ≤ balance`)",
        "System/treasury/overdraft accounts in `exempt`",
    ),
    "Bounded": (
        "`lo ≤ measure s ∧ measure s ≤ hi`",
        "Capacity headroom (`allocated + req ≤ cap`)",
        "Soft limits or administrative overrides",
    ),
    "Frame": (
        "Untouched keys satisfy `proj s' k = proj s k`",
        "Explicit `touched : Act → Set Key` footprint",
        "Global sweeps, epoch rollovers, migrations",
    ),
    "Monotonic": (
        "`measure s ≤ measure s'` across every step",
        "Non-decreasing sequence numbers / timestamps",
        "Explicit resets in new epochs or admin rollbacks",
    ),
    "Exclusive": (
        "At most one principal holds resource `r`",
        "Lock-owner token or linear ownership check",
        "Shared read locks vs. exclusive write locks",
    ),
    "Idempotent": (
        "Repeating `a` from `s₁` keeps `s₂ = s₁`",
        "Deduplication key / idempotency token set",
        "Side-effecting audit logs or timestamps",
    ),
    "Referential": (
        "`refs s ⊆ valid s`",
        "Foreign-key checks on insert; cascade/restrict on delete",
        "Soft-deleted rows or asynchronous tombstones",
    ),
    "DisjointAlloc": (
        "`o₁ ≠ o₂ → Disjoint (alloc s o₁) (alloc s o₂)`",
        "Interval/slot non-overlap checks before allocation",
        "Read-only shared fixtures",
    ),
    "RoundTrip": (
        "`decode (encode a) = some a`",
        "Bijective field serialization + version tags",
        "Lossy normalization or deprecated fields",
    ),
}

DOMAIN_TITLES: dict[str, tuple[str, str]] = {
    "ledger": ("Financial Ledgers & Accounting", "InvariantDB.Domains.Ledger"),
    "accounting": ("Accounting & Bookkeeping", "InvariantDB.Domains.Ledger"),
    "auth": ("Auth, RBAC & Multi-Tenancy", "InvariantDB.Domains.Auth"),
    "workflow": ("Workflows & State Machines", "InvariantDB.Domains.Workflow"),
    "allocation": ("Resource Allocation, Inventory & Booking", "InvariantDB.Domains.Allocation"),
    "consensus": ("Distributed Protocols & Consensus", "InvariantDB.Domains.Consensus"),
    "storage": ("Caches, Storage & Serialization", "InvariantDB.Domains.Storage"),
    "security": ("Application Security & Boundary Safety", "InvariantDB.Domains.Security"),
    "pricing_slippage": ("Pricing, Slippage & Rollouts", "InvariantDB.Domains.Discovered"),
    "rate_limiting": ("Rate Limiting & Throttling", "InvariantDB.Domains.Discovered"),
    "replay_security": ("Replay Protection & Nonces", "InvariantDB.Domains.Discovered"),
    "discovered": ("Additional Hand-Written Templates", "InvariantDB.Domains.Discovered"),
}

_GITHUB_REPO_RE = re.compile(r"^https://github\.com/[\w.-]+/[\w.-]+$", re.ASCII)
_COMMIT_SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")


def safe_permalink(
    url: str | None,
    sha: str | None,
    file_path: str | None,
    line_start: int | None,
) -> str | None:
    """Build a GitHub permalink, or return None when any part is not what we expect.

    The repository URL must be exactly `https://github.com/<owner>/<repo>`; the path is
    percent-encoded; a commit SHA that is not hexadecimal degrades to the repository link.
    """
    if not isinstance(url, str) or not _GITHUB_REPO_RE.fullmatch(url):
        return None
    if {".", ".."}.intersection(url.split("/")[3:]):
        return None
    if not isinstance(sha, str) or not _COMMIT_SHA_RE.fullmatch(sha):
        return url
    if not isinstance(file_path, str) or not file_path or file_path.startswith("/"):
        return url
    segments = file_path.split("/")
    if any(seg in {"", ".", ".."} for seg in segments) or "\\" in file_path:
        return url
    link = f"{url}/blob/{sha}/{quote(file_path, safe='/')}"
    if isinstance(line_start, int) and not isinstance(line_start, bool) and line_start > 0:
        link += f"#L{line_start}"
    return link


def fetch_evidence_rows(
    conn: duckdb.DuckDBPyConnection,
    *,
    invariant_id: str | None = None,
    cluster_id: str | None = None,
    limit: int | None = None,
) -> list[tuple[Any, ...]]:
    """Fetch evidence rows for a canonical invariant or an unmapped cluster, permissive first."""
    if (invariant_id is None) == (cluster_id is None):
        raise ValueError("Provide exactly one of invariant_id or cluster_id")
    limit_sql = f"LIMIT {int(limit)}" if limit is not None else ""
    if invariant_id is not None:
        join_sql = """
            FROM invariant_cluster_links AS icl
            JOIN cluster_memberships AS cm
                ON cm.cluster_id = icl.cluster_id
            JOIN mined_predicates AS mp
                ON mp.predicate_id = cm.predicate_id
            JOIN repos AS r
                ON r.repo_id = mp.repo_id
            WHERE icl.invariant_id = ?
        """
        param = invariant_id
    else:
        join_sql = """
            FROM cluster_memberships AS cm
            JOIN mined_predicates AS mp
                ON mp.predicate_id = cm.predicate_id
            JOIN repos AS r
                ON r.repo_id = mp.repo_id
            WHERE cm.cluster_id = ?
        """
        assert cluster_id is not None
        param = cluster_id
    return conn.execute(
        f"""
        SELECT
            mp.language,
            mp.source_kind,
            r.license,
            mp.raw_expression,
            mp.normalized_expr,
            r.url,
            mp.commit_sha,
            mp.file_path,
            mp.line_start
        {join_sql}
        ORDER BY (mp.raw_expression IS NULL), cm.confidence DESC NULLS LAST, mp.predicate_id ASC
        {limit_sql}
        """,
        [param],
    ).fetchall()


def _fetch_evidence_for_invariant(
    conn: duckdb.DuckDBPyConnection,
    invariant_id: str,
    limit: int = 5,
) -> list[tuple[str, str, str, str | None, str]]:
    """Distinct example predicates from the clusters linked to an invariant.

    Rows from permissively licensed repositories come first (their source text can be shown);
    for other repositories only the identifier-abstracted shape exists and it is marked as such.
    """
    rows = fetch_evidence_rows(conn, invariant_id=invariant_id)
    out: list[tuple[str, str, str, str | None, str]] = []
    seen: set[str] = set()
    for lang, kind, lic, raw, norm, url, sha, fp, ls in rows:
        expr = raw if raw is not None else f"{norm}  (identifier-abstracted shape)"
        if expr in seen:
            continue
        seen.add(expr)
        out.append((lang, kind, expr, safe_permalink(url, sha, fp, ls), lic or "UNKNOWN"))
        if len(out) >= limit:
            break
    return out


def render_catalog(conn: duckdb.DuckDBPyConnection, out_dir: Path) -> dict[str, int]:
    """Render deterministic Markdown catalog into `out_dir`."""
    patterns_dir = out_dir / "patterns"
    domains_dir = out_dir / "domains"
    patterns_dir.mkdir(parents=True, exist_ok=True)
    domains_dir.mkdir(parents=True, exist_ok=True)

    catalog_rows = conn.execute(
        """
        SELECT
            invariant_id,
            name,
            structural_pattern,
            domains,
            summary,
            formal_sketch,
            when_to_use,
            common_exceptions,
            inductive_helpers,
            empirical_predicate_count,
            lean_symbols
        FROM v_agent_invariant_catalog
        ORDER BY invariant_id ASC
        """
    ).fetchall()

    unmapped_rows = conn.execute(
        """
        SELECT cluster_id, label, structural_hint, domain_hints, member_count, summary
        FROM v_agent_unmapped_clusters
        ORDER BY member_count DESC, cluster_id ASC
        LIMIT 20
        """
    ).fetchall()

    counts_row = conn.execute(
        """
        SELECT
            (SELECT COUNT(*) FROM repos),
            (SELECT COUNT(*) FROM mined_predicates),
            (SELECT COUNT(*) FROM invariant_clusters),
            (SELECT COUNT(*) FROM canonical_invariants),
            (SELECT COUNT(*) FROM lean_bindings),
            (SELECT COUNT(DISTINCT cluster_id) FROM invariant_cluster_links),
            (SELECT COUNT(*) FROM v_agent_unmapped_clusters),
            (SELECT COUNT(*) FROM invariant_clusters WHERE structural_hint = 'Noise'),
            (SELECT COUNT(DISTINCT predicate_id) FROM cluster_memberships),
            (SELECT COUNT(*) FROM cluster_memberships AS cm
               JOIN invariant_cluster_links AS icl USING (cluster_id)),
            (SELECT COUNT(*) FROM cluster_memberships AS cm
               JOIN invariant_clusters AS ic USING (cluster_id)
              WHERE ic.structural_hint = 'Noise'),
            (SELECT COUNT(*) FROM mined_predicates WHERE raw_expression IS NULL),
            (SELECT COUNT(*) FROM lean_bindings WHERE kind = 'theorem')
        """
    ).fetchone()
    (
        n_repos,
        n_preds,
        n_clusters,
        n_canon,
        n_bindings,
        n_linked_clusters,
        n_open_clusters,
        n_noise_clusters,
        n_clustered,
        n_linked_preds,
        n_noise_preds,
        n_stripped,
        n_theorems,
    ) = (int(x) for x in (counts_row or (0,) * 13))
    language_rows = conn.execute(
        "SELECT language, COUNT(*) AS n FROM mined_predicates GROUP BY 1 ORDER BY n DESC, 1"
    ).fetchall()
    kind_rows = conn.execute(
        "SELECT source_kind, COUNT(*) AS n FROM mined_predicates GROUP BY 1 ORDER BY n DESC, 1"
    ).fetchall()

    # Index by pattern and domain
    by_pattern: dict[str, list[tuple[Any, ...]]] = {p: [] for p in PATTERN_METADATA}
    by_domain: dict[str, list[tuple[Any, ...]]] = {}
    for row in catalog_rows:
        pat = row[2]
        by_pattern.setdefault(pat, []).append(row)
        for dom in row[3] or []:
            by_domain.setdefault(dom, []).append(row)

    # 1. Per-pattern docs
    for pat, (intuition, helpers, exceptions) in sorted(PATTERN_METADATA.items()):
        entries = by_pattern.get(pat, [])
        lines = [
            f"# Pattern: `{pat}`",
            "",
            f"- **Formal Intuition**: {intuition}",
            f"- **Common Inductive Helpers**: {helpers}",
            f"- **Typical Exceptions**: {exceptions}",
            "",
            "## Canonical Invariants Using This Pattern",
            "",
        ]
        if not entries:
            lines.append("_No canonical invariants registered yet._")
        else:
            lines.append("| Invariant ID | Name | Domains | Empirical Support | Lean Symbols |")
            lines.append("| --- | --- | --- | ---: | --- |")
            for row in entries:
                inv_id, name, _, doms, _, _, _, _, _, emp_cnt, lean_syms = row
                dom_str = ", ".join(f"`{d}`" for d in (doms or []))
                sym_str = ", ".join(f"`{s}`" for s in (lean_syms or [])) or "—"
                lines.append(f"| `{inv_id}` | {name} | {dom_str} | {emp_cnt} | {sym_str} |")
        (patterns_dir / f"{pat.lower()}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    # 2. Per-domain docs
    all_domains = sorted(set(DOMAIN_TITLES.keys()) | set(by_domain.keys()))
    for dom in all_domains:
        title, lean_mod = DOMAIN_TITLES.get(
            dom, (dom.replace("_", " ").title(), "InvariantDB.Domains")
        )
        entries = by_domain.get(dom, [])
        lines = [
            f"# Domain: {title} (`{dom}`)",
            "",
            f"- **Primary Lean 4 Module**: `{lean_mod}`",
            f"- **Canonical Invariants**: {len(entries)}",
            "",
        ]
        if not entries:
            lines.append("_No canonical invariants registered for this domain yet._")
        for row in entries:
            (
                inv_id,
                name,
                pat,
                _,
                summary,
                sketch,
                when_to_use,
                common_exceptions,
                inductive_helpers,
                emp_cnt,
                lean_syms,
            ) = row
            lines.extend(
                [
                    f"## {name} (`{inv_id}`)",
                    "",
                    f"- **Structural Pattern**: [`{pat}`](../patterns/{pat.lower()}.md)",
                    f"- **Empirical Predicate Support**: {emp_cnt}",
                    f"- **Summary**: {summary}",
                ]
            )
            if sketch:
                lines.append(f"- **Formal Sketch**: `{sketch}`")
            if lean_syms:
                lines.append(
                    "- **Verified Lean 4 Symbols**: " + ", ".join(f"`{s}`" for s in lean_syms)
                )
            lines.append("")
            lines.append("### When to Use (Trigger Signals)")
            for item in when_to_use or []:
                lines.append(f"- [ ] `{item}`")
            lines.append("")
            lines.append("### Common Exceptions")
            for item in common_exceptions or []:
                lines.append(f"- {item}")
            lines.append("")
            lines.append("### Inductive Helpers")
            for item in inductive_helpers or []:
                lines.append(f"- {item}")
            evidence = _fetch_evidence_for_invariant(conn, inv_id, limit=3)
            if evidence:
                lines.extend(["", "### Empirical GitHub Evidence", ""])
                for lang, kind, expr, link, lic in evidence:
                    short_expr = expr.replace("`", "'").replace("\n", " ")[:120]
                    source = f" — [source]({link})" if link else ""
                    lines.append(f"- **{lang}** (`{kind}`, `{lic}`): `{short_expr}`{source}")
            lines.append("")
        (domains_dir / f"{dom}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    # 3. Root catalog/README.md
    readme_lines = [
        "# Invariant Catalog",
        "",
        "Deterministically exported from DuckDB (`v_agent_invariant_catalog` and `v_agent_unmapped_clusters`).",
        "",
        "## Corpus Summary",
        "",
        f"- **Repositories mined** (pinned in `data/corpus_manifest.json`): {n_repos}",
        (
            f"- **Mined predicates**: {n_preds}"
            f" ({n_stripped} from repositories without a permissive license are stored as"
            " identifier-abstracted shapes only)"
        ),
        (
            f"- **Clusters**: {n_clusters} covering {n_clustered} predicates;"
            f" the other {n_preds - n_clustered} predicates are unclustered outliers"
        ),
        (
            f"  - linked to a Tier 1 invariant after review: {n_linked_clusters} clusters"
            f" ({n_linked_preds} predicates)"
        ),
        (
            f"  - open Tier 2 clusters with a coherent theme: {n_open_clusters} clusters"
            f" ({n_clustered - n_linked_preds - n_noise_preds} predicates)"
        ),
        (
            f"  - reviewed as having no coherent theme (`Noise`): {n_noise_clusters} clusters"
            f" ({n_noise_preds} predicates)"
        ),
        f"- **Tier 1 canonical invariants**: {n_canon}",
        (
            f"- **Lean 4 bindings**: {n_bindings} ({n_theorems} theorems);"
            " existence, kind and axioms are checked in CI"
        ),
        "",
        "| Language | Predicates |",
        "| --- | ---: |",
        *[f"| {lang} | {n} |" for lang, n in language_rows],
        "",
        "| Source kind | Predicates |",
        "| --- | ---: |",
        *[f"| `{kind}` | {n} |" for kind, n in kind_rows],
        "",
        (
            '"Empirical support" below is the number of predicates in clusters a reviewer linked to the'
            " invariant; see `data/curation/cluster_labels.json` for each link's rationale."
        ),
        "",
        "---",
        "",
        "## Layer 1: Structural Patterns (`InvariantDB.Core.Patterns`)",
        "",
        "| Pattern | Canonical Entries | Formal Intuition | Common Inductive Helpers | Typical Exceptions |",
        "| --- | ---: | --- | --- | --- |",
    ]
    for pat, (intuition, helpers, exceptions) in sorted(PATTERN_METADATA.items()):
        cnt = len(by_pattern.get(pat, []))
        readme_lines.append(
            f"| [`{pat}`](patterns/{pat.lower()}.md) | {cnt} | {intuition} | {helpers} | {exceptions} |"
        )

    readme_lines.extend(
        [
            "",
            "---",
            "",
            "## Layer 2: Domain Bundles (`InvariantDB.Domains`)",
            "",
            "| Domain | Lean Module | Canonical Entries | Empirical Support |",
            "| --- | --- | ---: | ---: |",
        ]
    )
    for dom in sorted(DOMAIN_TITLES.keys()):
        title, lean_mod = DOMAIN_TITLES[dom]
        entries = by_domain.get(dom, [])
        emp_total = sum(int(e[9] or 0) for e in entries)
        readme_lines.append(
            f"| [{title}](domains/{dom}.md) (`{dom}`) | `{lean_mod}` | {len(entries)} | {emp_total} |"
        )

    extra_domains = sorted(
        d for d, entries in by_domain.items() if d not in DOMAIN_TITLES and entries
    )
    for dom in extra_domains:
        entries = by_domain[dom]
        emp_total = sum(int(e[9] or 0) for e in entries)
        readme_lines.append(
            f"| [{dom.replace('_', ' ').title()}](domains/{dom}.md) (`{dom}`) | `InvariantDB.Domains` | {len(entries)} | {emp_total} |"
        )

    if unmapped_rows:
        readme_lines.extend(
            [
                "",
                "---",
                "",
                "## Top Open Empirical Clusters (`v_agent_unmapped_clusters`)",
                "",
                "| Cluster ID | Label | Structural Hint | Domains | Members |",
                "| --- | --- | --- | --- | ---: |",
            ]
        )
        for cid, label, hint, dom_hints, mem_cnt, _ in unmapped_rows:
            dom_s = ", ".join(f"`{d}`" for d in (dom_hints or []))
            readme_lines.append(f"| `{cid}` | {label} | `{hint}` | {dom_s} | {mem_cnt} |")

    (out_dir / "README.md").write_text("\n".join(readme_lines) + "\n", encoding="utf-8")

    return {
        "patterns": len(PATTERN_METADATA),
        "domains": len(all_domains),
        "canonical_invariants": n_canon,
        "unmapped_clusters": len(unmapped_rows),
    }


def verify_catalog_up_to_date(conn: duckdb.DuckDBPyConnection, catalog_dir: Path) -> list[str]:
    """Compare freshly rendered catalog against `catalog_dir` and return any mismatched paths."""
    diffs: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        render_catalog(conn, tmp_path)

        expected_files = {p.relative_to(tmp_path): p for p in sorted(tmp_path.rglob("*.md"))}
        actual_files = {p.relative_to(catalog_dir): p for p in sorted(catalog_dir.rglob("*.md"))}

        for rel in sorted(set(expected_files.keys()) | set(actual_files.keys())):
            exp_p = expected_files.get(rel)
            act_p = actual_files.get(rel)
            if exp_p is None or act_p is None:
                diffs.append(str(rel))
                continue
            if exp_p.read_text(encoding="utf-8") != act_p.read_text(encoding="utf-8"):
                diffs.append(str(rel))
    return diffs


def export_catalog_clean(conn: duckdb.DuckDBPyConnection, catalog_dir: Path) -> dict[str, int]:
    """Regenerate `catalog/` cleanly without leaving stale files behind."""
    for sub in ("patterns", "domains"):
        target = catalog_dir / sub
        if target.exists():
            shutil.rmtree(target)
    return render_catalog(conn, catalog_dir)
