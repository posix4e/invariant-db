"""Tests for the static GitHub Pages bundle builder (`site_builder`) and the `web/` assets."""

import json
import re
from pathlib import Path

import pytest

from invariant_miner.db import init_db
from invariant_miner.query import suggest_invariants
from invariant_miner.sampler import is_permissive_license
from invariant_miner.site_builder import (
    DEMO_LIMIT,
    DEMO_SNIPPET,
    build_site,
    build_site_payload,
    lean_library_stats,
    safe_permalink,
)
from invariant_miner.snapshots import rebuild_db

REPO_ROOT = Path(__file__).resolve().parents[2]
WEB_DIR = REPO_ROOT / "web"
SITE_BUILDER = REPO_ROOT / "miner" / "src" / "invariant_miner" / "site_builder.py"
SHA = "0123456789abcdef0123456789abcdef01234567"
PERMALINK_RE = re.compile(
    r"^https://github\.com/[\w.-]+/[\w.-]+(/blob/[0-9a-f]{7,40}/[^?#\s]+(#L\d+)?)?$"
)


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> tuple[Path, dict, dict]:
    """Build the real site once; returns (output dir, build summary, data.json payload)."""
    out_dir = tmp_path_factory.mktemp("site") / "_site"
    conn = rebuild_db(":memory:", data_dir=REPO_ROOT / "data")
    try:
        summary = build_site(
            conn,
            out_dir=out_dir,
            web_dir=WEB_DIR,
            lean_dir=REPO_ROOT / "lean",
            data_dir=REPO_ROOT / "data",
            fixtures_path=REPO_ROOT / "benchmarks" / "fixtures.json",
        )
        expected_counts = {
            "repos": conn.execute("SELECT COUNT(*) FROM repos").fetchone()[0],
            "mined_predicates": conn.execute("SELECT COUNT(*) FROM mined_predicates").fetchone()[0],
            "total_clusters": conn.execute("SELECT COUNT(*) FROM invariant_clusters").fetchone()[0],
            "canonical_invariants": conn.execute(
                "SELECT COUNT(*) FROM canonical_invariants"
            ).fetchone()[0],
            "lean_bindings": conn.execute("SELECT COUNT(*) FROM lean_bindings").fetchone()[0],
            "unmapped_signal_clusters": conn.execute(
                "SELECT COUNT(*) FROM v_agent_unmapped_clusters"
            ).fetchone()[0],
        }
        demo_now = suggest_invariants(conn, DEMO_SNIPPET, limit=DEMO_LIMIT)
    finally:
        conn.close()
    payload = json.loads((out_dir / "data.json").read_text(encoding="utf-8"))
    payload["_expected_counts"] = expected_counts
    payload["_demo_now"] = demo_now
    return out_dir, summary, payload


def _all_evidence(payload: dict) -> list[dict]:
    entries: list[dict] = []
    for item in payload["canonical_invariants"]:
        entries.extend(item["evidence"])
    for item in payload["unmapped_clusters"]:
        entries.extend(item["samples"])
    return entries


def test_build_site_generates_complete_bundle_and_data_json(built) -> None:
    """`build_site` copies the web assets and writes a data.json that matches the database."""
    out_dir, summary, payload = built
    for fname in ("index.html", "paper.html", "styles.css", "app.js", "paper.js", "data.json",
                  ".nojekyll", "favicon.svg", "favicon.ico"):  # fmt: skip
        assert (out_dir / fname).is_file(), f"Missing {fname}"
    assert "./paper.html" in (WEB_DIR / "index.html").read_text(encoding="utf-8")

    expected = payload["_expected_counts"]
    for key, value in expected.items():
        assert payload["summary"][key] == value, key
    assert summary["canonical_invariants"] == expected["canonical_invariants"]
    assert summary["unmapped_clusters"] == expected["unmapped_signal_clusters"]
    assert summary["mined_predicates"] == expected["mined_predicates"]
    assert len(payload["canonical_invariants"]) == expected["canonical_invariants"]
    assert payload["summary"]["queryable_concepts"] == (
        expected["canonical_invariants"] + expected["unmapped_signal_clusters"]
    )

    # Lean snippets are embedded for canonical templates.
    ledger_item = next(
        x for x in payload["canonical_invariants"] if x["id"] == "ledger.conserved_total_supply"
    )
    assert any(t["snippet"] for t in ledger_item["lean_templates"])


def test_benchmark_is_reported_per_split_without_a_headline(built) -> None:
    _, _, payload = built
    bench = payload["benchmark"]
    assert set(bench["splits"]) == {
        "lexical",
        "paraphrase",
        "negative",
        "negative_long",
        "cluster_positive",
    }
    # The page's fixture count is what fixtures.json holds, not the queries sampled at run time.
    assert bench["num_fixtures"] < bench["num_tasks"]
    assert "full_hybrid" not in json.dumps(bench)
    assert "fixtures" not in bench  # per-fixture rows stay out of the page payload
    for split in ("lexical", "paraphrase"):
        assert "hybrid" in bench["splits"][split]["methods"]
    assert "false_positive_rate" in bench["splits"]["negative"]["methods"]["hybrid"]


def test_demo_is_the_rankers_actual_output(built) -> None:
    _, _, payload = built
    demo = payload["demo"]
    now = payload["_demo_now"]
    assert DEMO_SNIPPET in demo["command"]
    assert demo["no_confident_match"] == now["no_confident_match"]
    assert [(h["id"], h["score"], h["confident"]) for h in demo["results"]] == [
        (h["id"], h["score"], h["confident"]) for h in now["results"]
    ]
    # The page has no hand-written terminal transcript left to drift from it.
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    assert 'id="demo-output"' in html
    assert "Tier 1 Match" not in html and "zero_net_supply" not in html


def test_real_payload_links_and_licences(built) -> None:
    _, _, payload = built
    entries = _all_evidence(payload)
    assert entries
    for entry in entries:
        if entry["permalink"] is not None:
            assert PERMALINK_RE.match(entry["permalink"]), entry["permalink"]
        if is_permissive_license(entry["license"]):
            assert entry["reproduced"] is True and entry["expression"]
        else:
            assert entry["reproduced"] is False and entry["expression"] is None
            assert entry["permalink"] is not None
    # No card shows the same expression (or the same bare link) twice.
    for item in payload["canonical_invariants"] + payload["unmapped_clusters"]:
        shown = item.get("evidence", item.get("samples", []))
        keys = [e["expression"] or e["permalink"] for e in shown]
        assert len(keys) == len(set(keys)), item["id"]
    for milestone in payload["milestones"]:
        assert set(milestone) == {"id", "title", "url", "summary"}
        assert not re.search(r"\d", milestone["summary"].replace("Lean 4", ""))


@pytest.mark.parametrize(
    "url",
    [
        "javascript:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "http://github.com/owner/repo",
        "https://github.com.evil.example/owner/repo",
        "https://evil.example/owner/repo",
        "https://user:pw@github.com/owner/repo",
        "https://github.com/owner",
        "https://github.com/owner/repo/",
        "https://github.com/owner/repo/extra",
        "https://github.com/owner/repo?x=1",
        "https://github.com/owner/repo#frag",
        "https://github.com/owner/re po",
        "https://github.com/owner/repo\n",
        "https://github.com/../..",
        " https://github.com/owner/repo",
        "",
        None,
        42,
    ],
)
def test_untrusted_repo_urls_produce_no_link(url) -> None:
    assert safe_permalink(url, SHA, "src/lib.rs", 10) is None


def test_permalink_paths_are_encoded_and_bad_parts_degrade_to_the_repo_link() -> None:
    repo = "https://github.com/Open-Zeppelin/openzeppelin.contracts_v2"
    assert safe_permalink(repo, SHA, "src/lib.rs", 10) == f"{repo}/blob/{SHA}/src/lib.rs#L10"
    assert safe_permalink(repo, SHA, "src/lib.rs", None) == f"{repo}/blob/{SHA}/src/lib.rs"
    assert (
        safe_permalink(repo, SHA, "docs/a b#c?d%e/ü.sol", 3)
        == f"{repo}/blob/{SHA}/docs/a%20b%23c%3Fd%25e/%C3%BC.sol#L3"
    )
    # Anything odd about the commit or the path falls back to the validated repository URL.
    for sha in (None, "", "main", "ZZZ", f"{SHA}/../../x", "abc"):
        assert safe_permalink(repo, sha, "src/lib.rs", 10) == repo
    for path in (None, "", "/etc/passwd", "../secret", "a/../b", "a//b", "a\\b"):
        assert safe_permalink(repo, SHA, path, 10) == repo
    for line in (0, -4, True, "12", 1.5):
        assert safe_permalink(repo, SHA, "src/lib.rs", line) == f"{repo}/blob/{SHA}/src/lib.rs"


def _seed_hostile_db(conn) -> None:
    conn.execute(
        """
        INSERT INTO repos (repo_id, url, license) VALUES
            ('ok', 'https://github.com/acme/ok', 'MIT'),
            ('gpl', 'https://github.com/acme/copyleft', 'GPL-3.0'),
            ('nolicense', 'https://github.com/acme/unknown', NULL),
            ('evil', 'javascript:alert(document.domain)', 'MIT')
        """
    )
    predicates = [
        ("p1", "ok", "a/b c.rs", "assert!(balance >= amount)"),
        ("p2", "ok", "a/other.rs", "assert!(balance >= amount)"),
        ("p3", "ok", "a/third.rs", "assert!(balance   >=   amount)"),
        ("p4", "gpl", "src/secret.c", "GPL_SECRET_EXPRESSION(x)"),
        ("p5", "nolicense", "src/hidden.c", "UNLICENSED_SECRET_EXPRESSION(y)"),
        ("p6", "evil", "x.rs", "require(total == sum)"),
        ("p7", "ok", "z/last.rs", "require(total == sum)"),
    ]
    conn.executemany(
        """
        INSERT INTO mined_predicates (
            predicate_id, repo_id, commit_sha, file_path, line_start, source_kind, language,
            raw_expression, normalized_expr
        ) VALUES (?, ?, ?, ?, 7, 'assertion', 'Rust', ?, ?)
        """,
        [(pid, repo, SHA, path, expr, f"[rust] {expr}") for pid, repo, path, expr in predicates],
    )
    conn.execute(
        """
        INSERT INTO invariant_clusters (
            cluster_id, algorithm, label, summary, structural_hint, domain_hints, member_count
        ) VALUES
            ('c-linked', 'hdbscan', 'Linked cluster', 'balance guard', 'NonNegative', ['ledger'], 7),
            ('c-open', 'hdbscan', 'Open cluster', 'sum equality', 'Conserved', ['ledger'], 2)
        """
    )
    conn.executemany(
        "INSERT INTO cluster_memberships VALUES (?, ?, ?)",
        [("c-linked", f"p{i}", 1.0 - i / 10) for i in range(1, 8)]
        + [("c-open", "p6", 0.9), ("c-open", "p5", 0.8)],
    )
    conn.execute(
        """
        INSERT INTO canonical_invariants (
            invariant_id, name, structural_pattern, domains, summary, when_to_use,
            common_exceptions, inductive_helpers
        ) VALUES (
            'ledger.test', 'Test invariant', 'NonNegative', ['ledger'], 'Balances stay non-negative.',
            ['balance'], ['overdraft accounts'], ['guard amount <= balance']
        )
        """
    )
    conn.execute("INSERT INTO invariant_cluster_links VALUES ('ledger.test', 'c-linked', 'test')")


def test_payload_drops_untrusted_links_and_non_permissive_expressions(tmp_path: Path) -> None:
    conn = init_db(":memory:")
    try:
        _seed_hostile_db(conn)
        payload = build_site_payload(conn, lean_dir=tmp_path, data_dir=tmp_path, fixtures_path=None)
    finally:
        conn.close()

    dumped = json.dumps(payload)
    assert "javascript:" not in dumped
    assert "GPL_SECRET_EXPRESSION" not in dumped
    assert "UNLICENSED_SECRET_EXPRESSION" not in dumped
    assert payload["benchmark"] is None  # no fixtures: no made-up fallback numbers

    evidence = payload["canonical_invariants"][0]["evidence"]
    # p1, p2 and p3 are the same expression: shown once. p4 (GPL) is link-only.
    assert [e["expression"] for e in evidence] == [
        "assert!(balance >= amount)",
        None,
        None,
    ]
    assert evidence[0]["permalink"] == (f"https://github.com/acme/ok/blob/{SHA}/a/b%20c.rs#L7")
    assert evidence[1] == {
        "language": "Rust",
        "source_kind": "assertion",
        "license": "GPL-3.0",
        "reproduced": False,
        "expression": None,
        "permalink": f"https://github.com/acme/copyleft/blob/{SHA}/src/secret.c#L7",
    }
    assert evidence[2]["license"] == "UNKNOWN" and evidence[2]["reproduced"] is False

    samples = payload["unmapped_clusters"][0]["samples"]
    # The permissively licensed row with a hostile repo URL keeps its text and loses its link.
    assert samples[0]["expression"] == "require(total == sum)" and samples[0]["permalink"] is None
    assert samples[1]["expression"] is None and samples[1]["permalink"].startswith(
        "https://github.com/acme/unknown/blob/"
    )


def test_evidence_sorts_permissive_snippets_before_stripped_rows(tmp_path: Path) -> None:
    """Permissive rows with `raw_expression` sort ahead of higher-confidence stripped rows."""
    conn = init_db(":memory:")
    try:
        conn.execute(
            "INSERT INTO repos (repo_id, url, license) VALUES "
            "('gpl', 'https://github.com/acme/copyleft', 'GPL-3.0'), "
            "('mit', 'https://github.com/acme/permissive', 'MIT')"
        )
        for i in range(4):
            conn.execute(
                "INSERT INTO mined_predicates "
                "(predicate_id, repo_id, commit_sha, file_path, line_start, source_kind, "
                "language, raw_expression, normalized_expr) "
                "VALUES (?, 'gpl', ?, ?, ?, 'runtime_guard', 'Rust', NULL, ?)",
                [f"gpl-{i}", SHA, f"src/g{i}.rs", i + 1, f"v1 >= v{i + 2}"],
            )
        conn.execute(
            "INSERT INTO mined_predicates "
            "(predicate_id, repo_id, commit_sha, file_path, line_start, source_kind, "
            "language, raw_expression, normalized_expr) "
            "VALUES ('mit-0', 'mit', ?, 'src/m.rs', 1, 'runtime_guard', 'Rust', "
            "'assert!(bal >= amt)', 'bal >= amt')",
            [SHA],
        )
        conn.execute(
            "INSERT INTO invariant_clusters "
            "(cluster_id, algorithm, label, summary, structural_hint, domain_hints, member_count) "
            "VALUES ('c1', 'hdbscan', 'Cluster', 'summary', 'NonNegative', ['ledger'], 5)"
        )
        for i in range(4):
            conn.execute("INSERT INTO cluster_memberships VALUES ('c1', ?, ?)", [f"gpl-{i}", 0.99 - i * 0.01])
        conn.execute("INSERT INTO cluster_memberships VALUES ('c1', 'mit-0', 0.50)")
        conn.execute(
            "INSERT INTO canonical_invariants "
            "(invariant_id, name, structural_pattern, domains, summary) "
            "VALUES ('ledger.test', 'Test', 'NonNegative', ['ledger'], 'summary')"
        )
        conn.execute("INSERT INTO invariant_cluster_links VALUES ('ledger.test', 'c1', 'test')")

        payload = build_site_payload(conn, lean_dir=tmp_path, data_dir=tmp_path, fixtures_path=None)
    finally:
        conn.close()

    ev = payload["canonical_invariants"][0]["evidence"]
    assert ev[0]["reproduced"] is True
    assert ev[0]["expression"] == "assert!(bal >= amt)"


def test_lean_stats_count_sorry_outside_comments(tmp_path: Path) -> None:
    lean = tmp_path / "lean"
    (lean / "InvariantDB" / "Domains").mkdir(parents=True)
    (lean / ".lake" / "packages").mkdir(parents=True)
    (lean / "lean-toolchain").write_text("leanprover/lean4:v9.9.9\n", encoding="utf-8")
    (lean / "InvariantDB" / "Domains" / "A.lean").write_text(
        "theorem a : True := by\n  sorry\n-- sorry in a line comment\n"
        "/- sorry in a block /- nested sorry -/ still comment sorry -/\n"
        "theorem not_sorry_at_all : True := trivial\ndef x := sorryAx\n"
        "theorem b : True := sorry\n",
        encoding="utf-8",
    )
    (lean / "InvariantDB" / "Domains" / "B.lean").write_text("def ok := 1\n", encoding="utf-8")
    (lean / ".lake" / "packages" / "Dep.lean").write_text("theorem c : True := sorry\n")
    stats = lean_library_stats(lean)
    assert stats == {
        "toolchain": "leanprover/lean4:v9.9.9",
        "source_files": 2,
        "domain_modules": 2,
        "sorry_count": 2,
    }


def test_build_site_refuses_to_wipe_an_unrelated_directory(tmp_path: Path) -> None:
    precious = tmp_path / "precious"
    precious.mkdir()
    (precious / "thesis.txt").write_text("do not delete", encoding="utf-8")
    conn = init_db(":memory:")
    try:
        with pytest.raises(ValueError, match="refusing to replace"):
            build_site(
                conn, out_dir=precious, web_dir=WEB_DIR, lean_dir=tmp_path, data_dir=tmp_path
            )
        assert (precious / "thesis.txt").read_text(encoding="utf-8") == "do not delete"

        # An empty directory or a previous bundle is replaced.
        out = tmp_path / "site"
        out.mkdir()
        build_site(conn, out_dir=out, web_dir=WEB_DIR, lean_dir=tmp_path, data_dir=tmp_path)
        (out / "stale.txt").write_text("old", encoding="utf-8")
        build_site(conn, out_dir=out, web_dir=WEB_DIR, lean_dir=tmp_path, data_dir=tmp_path)
        assert (out / "data.json").is_file() and not (out / "stale.txt").exists()
    finally:
        conn.close()


# Text that restates data-dependent facts. Each of these was hard-coded once and went stale.
HARD_CODED_CLAIMS = [
    (r"\d+\s*/\s*\d+\s+(?:Issues|Done|Closed|Complete)", "issue or milestone counts"),
    (r"Issues Closed|Milestones? Complete|M1\s*[–-]\s*M4 Complete", "completion claims"),
    (r"Explore\s+\d+", "a concept count in the call to action"),
    (r"\d+\s+sorrys?\b", "a sorry count"),
    (r"\d+\s+domain modules", "a module count"),
    (r"\d+(?:\.\d+)?\s*%\s*(?:Agent\s+)?(?:Recall|Exception|Helper)", "a recall percentage"),
    (r"\b[01]\.\d{3,4}\b", "a benchmark score"),
    (r"100\s*%", "a 100% claim"),
    (r"LSA-\d+", "an embedding dimension claim"),
    (r"\b\d{1,3}(?:,\d{3})+\b", "a formatted corpus count"),
    (
        (
            r"(?<!Tier )(?<!Lean )\b\d+\s+(?:repos|repositories|languages|predicates|clusters|"
            r"tasks|fixtures|symbols|syms|invariants|concepts|bindings|issues)\b"
        ),
        "a hard-coded count",
    ),
    (r"held-out", "a held-out claim"),
]


@pytest.mark.parametrize("path", [WEB_DIR / "index.html", WEB_DIR / "app.js", SITE_BUILDER])
def test_no_hard_coded_data_dependent_numbers(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    # For the page, check what a reader sees: drop comments, tags and their attributes
    # (SVG coordinates are not claims). Source files are checked as written.
    visible = text
    if path.suffix == ".html":
        visible = re.sub(r"<!--.*?-->", " ", visible, flags=re.DOTALL)
        visible = re.sub(r"<[^>]*>", " ", visible)
    for pattern, what in HARD_CODED_CLAIMS:
        match = re.search(pattern, visible)
        assert match is None, f"{path.name} hard-codes {what}: {match.group(0)!r}"

    if path == SITE_BUILDER:
        assert "FALLBACK_BENCHMARK" not in text
        assert not re.search(r'"(?:closed|total)"\s*:\s*\d', text)
        assert not re.search(r'"(?:recall@\d|mrr)"\s*:\s*[\d.]', text)
    if path.name == "index.html":
        # Counts in the funnel graphic are placeholders until data.json fills them in.
        for element_id in ("svg-preds", "svg-clusters", "svg-unmapped", "svg-linked", "svg-canon"):
            assert re.search(rf'id="{element_id}"[^>]*>—<', text), element_id
        assert re.search(r'id="kpi-predicates">—<', text)


@pytest.mark.parametrize(
    ("html_name", "expected_script"),
    [
        ("index.html", '<script src="./app.js" defer>'),
        ("paper.html", '<script src="./paper.js" defer>'),
    ],
)
def test_page_has_a_csp_and_no_inline_code(html_name: str, expected_script: str) -> None:
    html = (WEB_DIR / html_name).read_text(encoding="utf-8")
    csp = re.search(r'http-equiv="Content-Security-Policy"\s+content="([^"]+)"', html)
    assert csp is not None
    policy = dict(part.strip().split(" ", 1) for part in csp.group(1).split(";") if part.strip())
    assert policy["default-src"] == "'self'"
    assert policy["script-src"] == "'self'" and policy["style-src"] == "'self'"
    assert policy["object-src"] == "'none'" and policy["base-uri"] == "'none'"
    assert "unsafe-inline" not in csp.group(1) and "unsafe-eval" not in csp.group(1)

    # Nothing the policy would have to make an exception for.
    assert re.findall(r"<script\b[^>]*>", html) == [expected_script]
    assert "<style" not in html
    assert not re.search(r"\sstyle\s*=", html)
    assert not re.search(r"\son[a-z]+\s*=", html)
    assert 'rel="icon"' in html and (WEB_DIR / "favicon.svg").is_file()
    for link in re.findall(r'<a\b[^>]*target="_blank"[^>]*>', html):
        assert 'rel="noopener noreferrer"' in link
    for href in re.findall(r'href="([^"]+)"', html):
        assert href.startswith(("#", "./", "https://")), href


@pytest.mark.parametrize("js_name", ["app.js", "paper.js"])
def test_js_files_are_safe_and_csp_compliant(js_name: str) -> None:
    js = (WEB_DIR / js_name).read_text(encoding="utf-8")
    assert 'url.protocol === "https:"' in js
    assert js.count('setAttribute("href"') == 1
    guarded = re.search(
        r'const safe = safeHref\(v\);\s*if \(safe\) node\.setAttribute\("href", safe\);', js
    )
    assert guarded is not None
    assert not re.search(r"\.href\s*=[^=]", js)
    for forbidden in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
        assert forbidden not in js
    assert 'setAttribute("style"' not in js and "style:" not in js


def test_app_js_states_and_paper_ids_match_html() -> None:
    js = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    for needle in ("explorer-empty", "load-error", "modal-open", "lastFocus", "trapFocus"):
        assert needle in js
    css = (WEB_DIR / "styles.css").read_text(encoding="utf-8")
    assert "body.modal-open" in css and "minmax(0, 1fr)" in css

    paper_html = (WEB_DIR / "paper.html").read_text(encoding="utf-8")
    paper_js = (WEB_DIR / "paper.js").read_text(encoding="utf-8")
    referenced_ids = set(re.findall(r'(?:setText|getElementById)\("([^"]+)"', paper_js))
    assert referenced_ids
    for element_id in sorted(referenced_ids):
        assert f'id="{element_id}"' in paper_html, f"Missing id={element_id!r} in paper.html"


def _table_headers(html: str, table_id: str) -> list[str]:
    match = re.search(
        rf'<table\b[^>]*id="{re.escape(table_id)}"[^>]*>.*?<thead>(.*?)</thead>',
        html,
        flags=re.DOTALL,
    )
    assert match is not None, f"Missing table or thead for id={table_id!r}"
    return [
        " ".join(re.sub(r"<[^>]+>", "", cell).split())
        for cell in re.findall(r"<th\b[^>]*>(.*?)</th>", match.group(1), flags=re.DOTALL)
    ]


def test_paper_separates_negative_fpr_table_and_preserves_bundle_invariants(built) -> None:
    """`paper.html` / `paper.js` keep negative FPR rows out of `#paper-tbl-bench` and copy cleanly."""
    out_dir, _, payload = built
    paper_html = (WEB_DIR / "paper.html").read_text(encoding="utf-8")
    paper_js = (WEB_DIR / "paper.js").read_text(encoding="utf-8")

    # Built bundle matches web/ sources verbatim (CSP, scripts, markup).
    for fname in ("index.html", "paper.html", "app.js", "paper.js", "styles.css"):
        assert (out_dir / fname).read_bytes() == (WEB_DIR / fname).read_bytes(), fname

    # Table 2 holds recall/MRR columns only; Table 2b holds short-snippet abstention/FPR columns.
    assert _table_headers(paper_html, "paper-tbl-bench") == [
        "Split / Method",
        "Recall@1 (95% CI)",
        "Recall@3",
        "Recall@5",
        "MRR",
    ]
    assert _table_headers(paper_html, "paper-tbl-neg") == [
        "Configuration",
        "Threshold",
        "FPR (95% CI)",
        "False positives",
        "Max top score",
    ]
    assert len(_table_headers(paper_html, "paper-tbl-long-neg")) == 7
    assert _table_headers(paper_html, "paper-tbl-cluster-pos") == [
        "Source",
        "Queries (Clusters)",
        "Recall@1 (95% CI)",
        "Recall@3 / @5",
        "Confident (dual)",
        "Confident (0.50)",
    ]

    # `paper.js` must populate `#paper-tbl-bench` strictly from positive splits and hydrate
    # `#paper-tbl-neg` with the negative-split FPR and single-threshold ablation rows.
    bench_idx = paper_js.index('getElementById("paper-tbl-bench")')
    neg_idx = paper_js.index('getElementById("paper-tbl-neg")')
    long_idx = paper_js.index('getElementById("paper-tbl-long-neg")')
    cp_idx = paper_js.index('getElementById("paper-tbl-cluster-pos")')
    assert bench_idx < neg_idx < long_idx < cp_idx
    bench_block = paper_js[bench_idx:neg_idx]
    neg_block = paper_js[neg_idx:long_idx]
    cp_block = paper_js[cp_idx:]
    assert "false_positive_rate" not in bench_block
    assert "single_threshold" not in bench_block
    assert "splits.negative" not in bench_block
    for key in ("splits.negative", "false_positive_rate", "single_threshold", "max_top_score"):
        assert key in neg_block
    for key in ("splits.cluster_positive", "from_labels", "mined", "expected_confident"):
        assert key in cp_block

    # `data.json` carries every field `#paper-tbl-neg` and `#paper-tbl-cluster-pos` read.
    bench = payload["benchmark"]
    assert isinstance(bench["confidence_threshold"], (int, float))
    assert isinstance(bench["cluster_confidence_threshold"], (int, float))
    neg = bench["splits"]["negative"]
    for entry in (neg["methods"]["hybrid"], neg["methods"]["hybrid_with_clusters"], neg["single_threshold"]):
        for field in ("false_positive_rate", "false_positive_rate_ci95", "false_positives", "num_tasks"):
            assert field in entry
    cp_sources = bench["splits"]["cluster_positive"]["by_source"]
    for src_name in ("from_labels", "mined"):
        src = cp_sources[src_name]
        for field in ("num_tasks", "clusters_covered", "recall@1", "recall@1_ci95", "recall@3", "recall@5", "expected_confident"):
            assert field in src
        assert "expected_confident" in src["single_threshold"]

    # Continuous section 3 numbering with `#cve-blind` anchor kept intact, and CI-aligned pytest runs.
    assert 'href="#cve-blind">3.2 ' in paper_html
    assert 'id="cve-blind">3.2 ' in paper_html
    assert "3.3 " not in paper_html
    assert "stage1-scale-tier2" not in paper_html
    assert "pytest miner benchmarks" not in paper_html
    assert "pytest miner\npytest benchmarks/cve_corpus" in paper_html
    assert "--embedding-model sentence-transformers/all-MiniLM-L6-v2" in paper_html
    assert "--min-repos 2 --min-distinct-exprs 3" in paper_html
