"""Rate-limit-aware GitHub repository sampler and SPDX license classifier."""

from __future__ import annotations

import os
import subprocess
import time
from dataclasses import dataclass
from typing import Any

import duckdb
import httpx

PERMISSIVE_LICENSES = frozenset(
    {
        "MIT",
        "Apache-2.0",
        "BSD-2-Clause",
        "BSD-3-Clause",
        "ISC",
        "Unlicense",
        "0BSD",
        "CC0-1.0",
        "Zlib",
        "MIT-0",
        "BSL-1.0",
    }
)


def is_permissive_license(spdx: str | None) -> bool:
    """Return True only if `spdx` is in the permissive SPDX allowlist."""
    if not spdx:
        return False
    return spdx.strip() in PERMISSIVE_LICENSES


def resolve_github_token() -> str | None:
    """Resolve a GitHub token from env vars or `gh auth token`."""
    for env_var in ("GITHUB_TOKEN", "GH_TOKEN"):
        token = os.environ.get(env_var)
        if token:
            return token.strip()
    try:
        res = subprocess.run(
            ["gh", "auth", "token"],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip()
    except OSError:
        pass
    return None


@dataclass(frozen=True)
class RepoTarget:
    """Seed or sampled GitHub repository specification."""

    full_name: str
    domain_hint: str
    primary_lang: str | None = None

    @property
    def url(self) -> str:
        """Canonical GitHub repository URL."""
        return f"https://github.com/{self.full_name}"


# Curated stratified seed corpus across Rust, TypeScript, Go, Python, Solidity,
# SQL, Java, TLA+, Dafny, Verus, and Lean — balancing domains and source kinds.
STRATIFIED_SEED_TARGETS: tuple[RepoTarget, ...] = (
    # Ledgers, Solidity, Rust & Financial systems
    RepoTarget("OpenZeppelin/openzeppelin-contracts", "ledger", "Solidity"),
    RepoTarget("transmissions11/solmate", "ledger", "Solidity"),
    RepoTarget("Vectorized/solady", "ledger", "Solidity"),
    RepoTarget("tigerbeetle/tigerbeetle", "ledger", "Zig"),
    RepoTarget("juspay/hyperswitch", "ledger", "Rust"),
    RepoTarget("ledger/ledger", "ledger", "C++"),
    # Auth, RBAC & Multi-Tenancy
    RepoTarget("casbin/casbin", "auth", "Go"),
    RepoTarget("casbin/pycasbin", "auth", "Python"),
    RepoTarget("supertokens/supertokens-core", "auth", "Java"),
    RepoTarget("ory/keto", "auth", "Go"),
    RepoTarget("open-policy-agent/opa", "auth", "Go"),
    # Workflows & State Machines
    RepoTarget("temporalio/samples-python", "workflow", "Python"),
    RepoTarget("statelyai/xstate", "workflow", "TypeScript"),
    RepoTarget("pytransitions/transitions", "workflow", "Python"),
    RepoTarget("PrefectHQ/prefect", "workflow", "Python"),
    # Resource Allocation, Inventory & Booking
    RepoTarget("calcom/cal.com", "allocation", "TypeScript"),
    RepoTarget("medusajs/medusa", "allocation", "TypeScript"),
    RepoTarget("hashicorp/nomad", "allocation", "Go"),
    # Distributed Protocols & Consensus
    RepoTarget("etcd-io/raft", "consensus", "Go"),
    RepoTarget("tikv/raft-rs", "consensus", "Rust"),
    RepoTarget("hashicorp/raft", "consensus", "Go"),
    RepoTarget("tlaplus/Examples", "consensus", "TLA+"),
    RepoTarget("Azure/azure-cosmos-tla", "consensus", "TLA+"),
    # Caches, Storage, SQL & Serialization
    RepoTarget("duckdb/duckdb", "storage", "C++"),
    RepoTarget("serde-rs/serde", "storage", "Rust"),
    RepoTarget("postgres/postgres", "storage", "SQL"),
    RepoTarget("pydantic/pydantic", "storage", "Python"),
    RepoTarget("colinhacks/zod", "storage", "TypeScript"),
    # Formal Specs & Property Testing Ecosystems
    RepoTarget("verus-lang/verus", "formal", "Rust"),
    RepoTarget("dafny-lang/dafny", "formal", "Dafny"),
    RepoTarget("Certora/Examples", "formal", "Solidity"),
    RepoTarget("HypothesisWorks/hypothesis", "formal", "Python"),
    RepoTarget("proptest-rs/proptest", "formal", "Rust"),
    RepoTarget("dubzzz/fast-check", "formal", "TypeScript"),
    RepoTarget("foundry-rs/forge-std", "formal", "Solidity"),
    RepoTarget("leanprover-community/batteries", "formal", "Lean"),
)


class GitHubSampler:
    """Rate-limit-aware GitHub repository metadata collector."""

    def __init__(
        self,
        token: str | None = None,
        client: httpx.Client | None = None,
        max_retries: int = 3,
    ) -> None:
        self.token = token if token is not None else resolve_github_token()
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "invariant-db-miner/0.1",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        self._owns_client = client is None
        self.client = client or httpx.Client(
            base_url="https://api.github.com",
            headers=headers,
            timeout=20.0,
            follow_redirects=True,
        )
        self.max_retries = max_retries

    def close(self) -> None:
        """Close the owned HTTP client."""
        if self._owns_client:
            self.client.close()

    def _get_json(self, path: str, params: dict[str, Any] | None = None) -> Any:
        backoff = 1.0
        for attempt in range(self.max_retries + 1):
            resp = self.client.get(path, params=params)
            if resp.status_code in (403, 429):
                remaining = resp.headers.get("X-RateLimit-Remaining")
                reset_ts = resp.headers.get("X-RateLimit-Reset")
                if remaining == "0" and reset_ts and attempt < self.max_retries:
                    wait = max(1.0, min(float(reset_ts) - time.time() + 1.0, 30.0))
                    time.sleep(wait)
                    continue
                if attempt < self.max_retries:
                    time.sleep(backoff)
                    backoff *= 2.0
                    continue
            if resp.status_code >= 500 and attempt < self.max_retries:
                time.sleep(backoff)
                backoff *= 2.0
                continue
            resp.raise_for_status()
            return resp.json()
        raise RuntimeError(f"Exhausted retries requesting {path}")

    def fetch_repo_metadata(
        self,
        full_name: str,
        domain_hint: str = "general",
        fallback_lang: str | None = None,
    ) -> dict[str, Any]:
        """Fetch repository metadata (license, stars, primary language) from GitHub API."""
        data = self._get_json(f"/repos/{full_name}")
        license_obj = data.get("license") or {}
        spdx = license_obj.get("spdx_id")
        if spdx == "NOASSERTION":
            spdx = None
        return {
            "repo_id": f"gh:{data['full_name']}",
            "url": data["html_url"],
            "primary_lang": data.get("language") or fallback_lang,
            "license": spdx,
            "stars": int(data.get("stargazers_count", 0)),
            "domain_hint": domain_hint,
        }

    def search_repos(
        self,
        query: str,
        domain_hint: str = "general",
        per_page: int = 10,
    ) -> list[dict[str, Any]]:
        """Search GitHub repositories with rate-limit handling."""
        data = self._get_json(
            "/search/repositories",
            params={"q": query, "sort": "stars", "order": "desc", "per_page": per_page},
        )
        results: list[dict[str, Any]] = []
        for item in data.get("items", []):
            license_obj = item.get("license") or {}
            spdx = license_obj.get("spdx_id")
            if spdx == "NOASSERTION":
                spdx = None
            results.append(
                {
                    "repo_id": f"gh:{item['full_name']}",
                    "url": item["html_url"],
                    "primary_lang": item.get("language"),
                    "license": spdx,
                    "stars": int(item.get("stargazers_count", 0)),
                    "domain_hint": domain_hint,
                }
            )
        return results


def upsert_repo(conn: duckdb.DuckDBPyConnection, repo: dict[str, Any]) -> None:
    """Resumably insert or ignore an already-crawled repository in `repos`."""
    existing = conn.execute(
        "SELECT 1 FROM repos WHERE repo_id = ?",
        [repo["repo_id"]],
    ).fetchone()
    if existing is not None:
        return
    conn.execute(
        """
        INSERT INTO repos (repo_id, url, primary_lang, license, stars, domain_hint)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        [
            repo["repo_id"],
            repo["url"],
            repo.get("primary_lang"),
            repo.get("license"),
            repo.get("stars"),
            repo.get("domain_hint"),
        ],
    )
