"""Tests for GitHub repository sampler and SPDX license classifier."""

import json
from collections import defaultdict
from pathlib import Path

import httpx

from invariant_miner.db import init_db
from invariant_miner.sampler import (
    STRATIFIED_DISCOVERY_QUERIES,
    GitHubSampler,
    discover_permissive_repos,
    is_permissive_license,
    upsert_repo,
)


def test_is_permissive_license() -> None:
    """Permissive SPDX IDs pass; copyleft/unknown licenses fail."""
    assert is_permissive_license("MIT") is True
    assert is_permissive_license("Apache-2.0") is True
    assert is_permissive_license("BSD-3-Clause") is True
    assert is_permissive_license("GPL-3.0") is False
    assert is_permissive_license("AGPL-3.0") is False
    assert is_permissive_license("MPL-2.0") is False
    assert is_permissive_license(None) is False


def test_sampler_with_mock_transport_and_resumable_upsert() -> None:
    """Sampler fetches repo metadata, searches, and upserts idempotently."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/repos/org/demo":
            return httpx.Response(
                200,
                json={
                    "full_name": "org/demo",
                    "html_url": "https://github.com/org/demo",
                    "language": "Rust",
                    "license": {"spdx_id": "MIT"},
                    "stargazers_count": 321,
                },
            )
        if request.url.path == "/search/repositories":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "full_name": "org/gpl-repo",
                            "html_url": "https://github.com/org/gpl-repo",
                            "language": "Python",
                            "license": {"spdx_id": "GPL-3.0"},
                            "stargazers_count": 50,
                        }
                    ]
                },
            )
        return httpx.Response(404)

    client = httpx.Client(base_url="https://api.github.com", transport=httpx.MockTransport(handler))
    sampler = GitHubSampler(token="dummy", client=client)
    meta = sampler.fetch_repo_metadata("org/demo", domain_hint="ledger")
    searched = sampler.search_repos("ledger stars:>10", domain_hint="ledger")

    conn = init_db(":memory:")
    try:
        upsert_repo(conn, meta)
        upsert_repo(conn, meta)  # resumable duplicate ignored
        upsert_repo(conn, searched[0])
        cnt = conn.execute("SELECT COUNT(*) FROM repos").fetchone()
        assert cnt == (2,)
    finally:
        conn.close()
        client.close()


def test_discover_permissive_repos_ignores_skipped_baseline_for_target(tmp_path: Path) -> None:
    """`skip`-marked baseline entries stay preserved and deduped but do not count toward target."""
    baseline = tmp_path / "base.json"
    baseline.write_text(
        json.dumps(
            {
                "repos": [
                    {"repo": "org/active0", "domain_hint": "ledger", "commit": "a" * 40},
                    {"repo": "org/skip1", "domain_hint": "ledger", "skip": "non-permissive"},
                    {"repo": "org/skip2", "domain_hint": "storage", "skip": "archived mirror"},
                    {"repo": "org/skip3", "domain_hint": "auth", "skip": "too large"},
                ]
            }
        ),
        encoding="utf-8",
    )

    def _hit(name: str, domain: str) -> dict[str, object]:
        return {
            "repo_id": f"gh:{name}",
            "full_name": name,
            "url": f"https://github.com/{name}",
            "primary_lang": "Java",
            "license": "Apache-2.0",
            "stars": 500,
            "archived": False,
            "fork": False,
            "domain_hint": domain,
        }

    class FakeSampler:
        def search_repos(
            self, query: str, domain_hint: str = "general", per_page: int = 10, page: int = 1
        ) -> list[dict[str, object]]:
            del query, per_page
            if page > 1:
                return []
            return [
                _hit("org/skip1", domain_hint),  # must stay skipped, not re-added
                _hit("org/new1", domain_hint),
                _hit("org/new2", domain_hint),
                _hit("org/new3", domain_hint),
            ]

    sampler: GitHubSampler = FakeSampler()  # type: ignore[assignment]
    out = discover_permissive_repos(
        sampler,
        target_repos=3,
        baseline_manifest=baseline,
        queries=(("storage", "database language:Java stars:>10", 10),),
        search_sleep_seconds=0.0,
    )
    active = [r["repo"] for r in out["repos"] if not r.get("skip")]
    skipped = [r["repo"] for r in out["repos"] if r.get("skip")]
    assert skipped == ["org/skip1", "org/skip2", "org/skip3"]
    assert active == ["org/active0", "org/new1", "org/new2"]
    assert len(out["repos"]) == 6


def test_stratified_discovery_queries_cover_all_imperative_and_sql_languages() -> None:
    """Discovery queries span Java, C, Zig, JavaScript, SQL and fit inside default domain caps."""
    tokens = {tok for _domain, q, _cap in STRATIFIED_DISCOVERY_QUERIES for tok in q.split()}
    for lang in (
        "Solidity",
        "Go",
        "Rust",
        "Python",
        "TypeScript",
        "C++",
        "Java",
        "C",
        "Zig",
        "JavaScript",
        "SQL",
    ):
        assert f"language:{lang}" in tokens

    per_domain: dict[str, int] = defaultdict(int)
    for domain, query, max_results in STRATIFIED_DISCOVERY_QUERIES:
        assert max_results > 0
        assert "archived:false" in query
        assert "fork:false" in query
        per_domain[domain] += max_results
    assert all(total <= 160 for total in per_domain.values()), dict(per_domain)
