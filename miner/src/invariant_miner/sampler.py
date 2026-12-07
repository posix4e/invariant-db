"""Rate-limit-aware GitHub repository sampler and SPDX license classifier."""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import duckdb
import httpx

from invariant_miner._version import __version__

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
        "PostgreSQL",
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


# Curated seed list (hand-picked, not a statistical sample) spanning the v1 domains.
# The corpus that is actually mined, with pinned commits and path exclusions, is
# `data/corpus_manifest.json`; this tuple only seeds new manifests.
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
            "User-Agent": f"invariant-db-miner/{__version__}",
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
        page: int = 1,
    ) -> list[dict[str, Any]]:
        """Search GitHub repositories with rate-limit handling."""
        data = self._get_json(
            "/search/repositories",
            params={
                "q": query,
                "sort": "stars",
                "order": "desc",
                "per_page": per_page,
                "page": page,
            },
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
                    "full_name": item["full_name"],
                    "url": item["html_url"],
                    "primary_lang": item.get("language"),
                    "license": spdx,
                    "stars": int(item.get("stargazers_count", 0)),
                    "archived": bool(item.get("archived", False)),
                    "fork": bool(item.get("fork", False)),
                    "default_branch": item.get("default_branch"),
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


_LICENSE_FILENAMES = (
    "LICENSE",
    "LICENSE.md",
    "LICENSE.txt",
    "LICENCE",
    "LICENCE.md",
    "COPYING",
    "COPYING.md",
    "COPYRIGHT",
)
_LICENSE_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("BUSL-1.1", ("business source license",)),
    ("AGPL-3.0", ("gnu affero general public license",)),
    ("LGPL-3.0", ("gnu lesser general public license",)),
    ("GPL-3.0", ("gnu general public license", "version 3")),
    ("GPL-2.0", ("gnu general public license", "version 2")),
    ("MPL-2.0", ("mozilla public license", "2.0")),
    ("Apache-2.0", ("apache license", "version 2.0")),
    ("PostgreSQL", ("postgresql",)),
    ("Unlicense", ("this is free and unencumbered software",)),
    ("ISC", ("isc license",)),
    ("BSD-3-Clause", ("redistribution and use in source and binary forms", "neither the name")),
    ("BSD-2-Clause", ("redistribution and use in source and binary forms",)),
    ("MIT", ("permission is hereby granted, free of charge",)),
)
_RESTRICTIVE_MARKERS = (
    "business source license",
    "commons clause",
    "server side public license",
    "elastic license",
    "functional source license",
)


def classify_license_text(text: str) -> str | None:
    """Classify license text into an SPDX id, or None when unrecognised.

    The license whose name appears *first* in the text wins, because long licenses name other
    licenses in their body (MPL-2.0 lists the GPL family as secondary licenses; BUSL names its
    change license).
    """
    norm = re.sub(r"\s+", " ", text.lower())
    best: tuple[int, int, int, str] | None = None
    for spdx, needles in _LICENSE_RULES:
        positions = [norm.find(n) for n in needles]
        if min(positions) < 0:
            continue
        # earliest mention wins; on a tie the more specific rule (more needles) wins
        candidate = (positions[0], -len(needles), positions[-1], spdx)
        if best is None or candidate[:3] < best[:3]:
            best = candidate
    if best is None:
        return None
    spdx = best[3]
    if is_permissive_license(spdx) and any(m in norm for m in _RESTRICTIVE_MARKERS):
        return None
    return spdx


def detect_license_from_tree(repo_dir: str | Path) -> str | None:
    """Best-effort SPDX id from a checkout's top-level license file.

    Used only when the hosting API reports no machine-readable license. The result is
    deliberately conservative: text that mentions a source-available license is never
    classified as permissive, and anything unrecognised stays unknown (`None`).
    """
    root = Path(repo_dir)
    for name in _LICENSE_FILENAMES:
        path = root / name
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")[:20_000]
        except OSError:
            continue
        return classify_license_text(text)
    return None


@dataclass(frozen=True)
class CorpusEntry:
    """One repository of the mined corpus, pinned to a commit."""

    repo: str  # "owner/name"
    domain_hint: str
    commit: str | None = None
    exclude: tuple[str, ...] = ()
    skip: str | None = None  # reason this repository is not mined
    note: str | None = None
    extra: dict[str, Any] = field(default_factory=dict, compare=False)

    @property
    def repo_id(self) -> str:
        """Primary key used in the `repos` table."""
        return f"gh:{self.repo}"

    @property
    def url(self) -> str:
        """Canonical GitHub repository URL."""
        return f"https://github.com/{self.repo}"

    @property
    def slug(self) -> str:
        """Directory name used for a local clone."""
        return self.repo.replace("/", "__")


def load_corpus_manifest(path: str | Path) -> tuple[dict[str, Any], list[CorpusEntry]]:
    """Load `data/corpus_manifest.json` and return (settings, entries)."""
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    entries = []
    for item in payload.get("repos", []):
        extra = {
            k: item[k]
            for k in ("license", "stars", "primary_lang")
            if item.get(k) is not None
        }
        entries.append(
            CorpusEntry(
                repo=item["repo"],
                domain_hint=item.get("domain_hint", "general"),
                commit=item.get("commit"),
                exclude=tuple(item.get("exclude", ())),
                skip=item.get("skip"),
                note=item.get("note"),
                extra=extra,
            )
        )
    settings = {k: v for k, v in payload.items() if k != "repos"}
    return settings, entries


# Stratified search queries across invariant-rich domains and supported languages.
# Per-domain caps stay within the default `max_per_domain=160` ceiling (including baseline entries)
# so later languages in a domain are not starved behind Go/Rust queries.
STRATIFIED_DISCOVERY_QUERIES: tuple[tuple[str, str, int], ...] = (
    (
        "ledger",
        "topic:defi OR topic:smart-contracts language:Solidity stars:>150 archived:false fork:false",
        40,
    ),
    (
        "ledger",
        "ledger OR accounting OR billing OR payments language:Go stars:>200 archived:false fork:false",
        35,
    ),
    (
        "ledger",
        "ledger OR settlement OR payments language:Rust stars:>150 archived:false fork:false",
        35,
    ),
    (
        "ledger",
        "ledger OR accounting OR billing OR payments language:Java stars:>200 archived:false fork:false",
        35,
    ),
    (
        "auth",
        "oauth OR rbac OR authorization OR jwt language:Go stars:>300 archived:false fork:false",
        30,
    ),
    (
        "auth",
        "authentication OR authorization OR rbac language:Python stars:>300 archived:false fork:false",
        30,
    ),
    (
        "auth",
        "oauth OR rbac OR authz OR casbin language:TypeScript stars:>300 archived:false fork:false",
        30,
    ),
    (
        "auth",
        "oauth OR rbac OR authorization OR jwt language:Java stars:>300 archived:false fork:false",
        30,
    ),
    (
        "auth",
        "oauth OR rbac OR authorization OR jwt language:JavaScript stars:>400 archived:false fork:false",
        30,
    ),
    (
        "consensus",
        "raft OR paxos OR consensus OR distributed-database language:Go stars:>250 archived:false fork:false",
        40,
    ),
    (
        "consensus",
        "raft OR consensus OR distributed language:Rust stars:>200 archived:false fork:false",
        40,
    ),
    (
        "consensus",
        "distributed consensus OR replication language:C++ stars:>300 archived:false fork:false",
        35,
    ),
    (
        "consensus",
        "raft OR consensus OR distributed OR replication language:Java stars:>300 archived:false fork:false",
        35,
    ),
    (
        "storage",
        "storage-engine OR kv-store OR lsm OR database language:Rust stars:>300 archived:false fork:false",
        25,
    ),
    (
        "storage",
        "database OR cache OR sql engine language:Go stars:>400 archived:false fork:false",
        20,
    ),
    (
        "storage",
        "sql OR orm OR schema OR migration language:Python stars:>400 archived:false fork:false",
        25,
    ),
    (
        "storage",
        "cache OR serialization OR database language:C++ stars:>500 archived:false fork:false",
        20,
    ),
    (
        "storage",
        "database OR kv-store OR lsm OR cache OR btree language:C stars:>400 archived:false fork:false",
        25,
    ),
    (
        "storage",
        "database OR storage OR ledger OR parser OR cache language:Zig stars:>80 archived:false fork:false",
        15,
    ),
    (
        "storage",
        "schema OR migration OR postgresql OR constraints language:SQL stars:>50 archived:false fork:false",
        20,
    ),
    (
        "workflow",
        "workflow OR state-machine OR scheduler OR queue language:Go stars:>300 archived:false fork:false",
        45,
    ),
    (
        "workflow",
        "workflow OR state-machine OR orchestra language:TypeScript stars:>300 archived:false fork:false",
        45,
    ),
    (
        "workflow",
        "workflow OR state-machine OR queue OR scheduler language:JavaScript stars:>400 archived:false fork:false",
        45,
    ),
    (
        "allocation",
        "rate-limit OR load-balancer OR inventory OR booking language:Go stars:>200 archived:false fork:false",
        40,
    ),
    (
        "allocation",
        "rate-limit OR scheduler OR allocator language:Rust stars:>150 archived:false fork:false",
        40,
    ),
    (
        "allocation",
        "allocator OR rate-limit OR scheduler OR load-balancer language:C stars:>300 archived:false fork:false",
        40,
    ),
    (
        "allocation",
        "allocator OR scheduler OR queue OR runtime language:Zig stars:>80 archived:false fork:false",
        30,
    ),
    (
        "formal",
        "dafny OR verus OR formal-verification OR kani stars:>40 archived:false fork:false",
        55,
    ),
    (
        "formal",
        "property-based-testing OR quickcheck OR proptest OR hypothesis stars:>100 archived:false fork:false",
        50,
    ),
    (
        "formal",
        "tla OR lean4 OR mathlib OR smt-solver stars:>60 archived:false fork:false",
        50,
    ),
)


def discover_permissive_repos(
    sampler: GitHubSampler,
    *,
    target_repos: int = 700,
    baseline_manifest: str | Path | None = None,
    queries: tuple[tuple[str, str, int], ...] = STRATIFIED_DISCOVERY_QUERIES,
    search_sleep_seconds: float = 2.2,
    max_per_domain: int = 160,
) -> dict[str, Any]:
    """Discover a stratified set of permissive repositories via GitHub search.

    `target_repos` counts active (non-`skip`) repositories; `skip`-marked baseline entries are
    preserved in the returned manifest and excluded from re-discovery without consuming budget.
    """
    repos: list[dict[str, Any]] = []
    seen: set[str] = set()
    domain_counts: dict[str, int] = defaultdict(int)
    active_count = 0

    if baseline_manifest is not None:
        base_payload = json.loads(Path(baseline_manifest).read_text(encoding="utf-8"))
        for item in base_payload.get("repos", []):
            name = item["repo"]
            key = name.lower()
            if key in seen:
                continue
            seen.add(key)
            repos.append(dict(item))
            if not item.get("skip"):
                domain_counts[item.get("domain_hint", "general")] += 1
                active_count += 1

    for q_idx, (domain_hint, query_str, max_results) in enumerate(queries):
        if active_count >= target_repos:
            break
        if domain_counts[domain_hint] >= max_per_domain:
            continue

        remaining_for_query = min(max_results, max_per_domain - domain_counts[domain_hint])
        per_page = 100
        max_pages = 3
        for page in range(1, max_pages + 1):
            if remaining_for_query <= 0 or active_count >= target_repos:
                break
            if q_idx > 0 or page > 1:
                time.sleep(search_sleep_seconds)
            try:
                hits = sampler.search_repos(
                    query_str,
                    domain_hint=domain_hint,
                    per_page=per_page,
                    page=page,
                )
            except (httpx.HTTPError, RuntimeError):
                break
            if not hits:
                break

            added_in_page = 0
            for item in hits:
                if item.get("archived") or item.get("fork"):
                    continue
                spdx = item.get("license")
                if not is_permissive_license(spdx):
                    continue
                full_name = item.get("full_name") or item["repo_id"].removeprefix("gh:")
                key = full_name.lower()
                if key in seen:
                    continue
                seen.add(key)
                repos.append(
                    {
                        "repo": full_name,
                        "domain_hint": domain_hint,
                        "license": spdx,
                        "stars": item.get("stars"),
                        "primary_lang": item.get("primary_lang"),
                    }
                )
                domain_counts[domain_hint] += 1
                active_count += 1
                remaining_for_query -= 1
                added_in_page += 1
                if (
                    active_count >= target_repos
                    or domain_counts[domain_hint] >= max_per_domain
                    or remaining_for_query <= 0
                ):
                    break

            if len(hits) < per_page or added_in_page == 0:
                break

    return {
        "version": 2,
        "description": "Auto-discovered permissive corpus manifest for Stage 1 scaling.",
        "max_predicates_per_repo": 2000,
        "max_files_per_repo": 6000,
        "repos": repos,
    }
