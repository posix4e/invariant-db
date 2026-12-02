"""Tests for GitHub repository sampler and SPDX license classifier."""

import httpx

from invariant_miner.db import init_db
from invariant_miner.sampler import GitHubSampler, is_permissive_license, upsert_repo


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
