"""Enumerate every GitHub-reviewed security advisory into a SQLite table.

Collection stage of the CVE corpus (see `CVE_CORPUS_PLAN.md`). This is the first of four
stages; the outputs are `cve/advisories.sqlite` (enumerated advisories + one row per fix
commit) and `cve/coverage.json` (the coverage table by CWE and by existing catalog card).

Design notes:

* The list endpoint is cursor-paginated. `page=N` is silently ignored, so a paged crawler
  returns the same page 200 times and looks successful. We follow the `rel="next"` link.
* Unauthenticated requests are limited to 60/hour; we resolve a token from the environment
  or `gh auth token`, and persist the cursor so a run can resume across rate-limit windows.
* An advisory counts as "fix-linked" when its description or references contain a GitHub
  `/commit/<sha>` URL. A `/pull/`-only link is a weaker signal and counted separately.
* Nothing is judged here beyond "does a link exist". Whether a commit is mineable (permissive
  licence, touches source, states a relation) is decided by the archive stage.
* Scope: GitHub's reviewed advisories cover package ecosystems (npm, pip, Maven, Go, ...).
  C and C++ projects, and CVEs GitHub has not reviewed, are not in this corpus.
* The tables are SQLite files (`advisories.sqlite`), read with the standard library.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

API = "https://api.github.com"
ADVISORY_LIST = f"{API}/advisories?per_page=100&type=reviewed"

#: Matches https://github.com/<owner>/<repo>/commit/<sha> anywhere in text.
COMMIT_RE = re.compile(
    r"https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/commit/([0-9a-fA-F]{7,40})",
    re.IGNORECASE,
)
#: Matches https://github.com/<owner>/<repo>/pull/<n>.
PR_RE = re.compile(
    r"https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/pull/\d+",
    re.IGNORECASE,
)
#: Advisory text that admits the fix is too small to carry an invariant.
SMALL_FIX_RE = re.compile(
    r"\b(?:one[- ]line|single[- ]line|a line|tiny patch|small patch|minimal patch|"
    r"too small|cannot be used to demonstrate)\b",
    re.IGNORECASE,
)

#: CWE -> catalog card (invariant_id). Only CWEs whose weakness *is* a violation of the card's
#: invariant are listed; this is the relevance label of the blind evaluation, so a loose
#: entry turns word overlap into a "hit". Some umbrella CWEs remain coarse: CWE-770 covers
#: size caps as well as rate limits, CWE-400 covers both CPU/algorithmic DoS and memory/byte
#: exhaustion (mapped to `security.bounded_resource_allocation`, distinct from interval
#: booking `allocation.capacity_and_disjoint_bookings`), CWE-200 spans several disclosure
#: channels, and CWE-20 is a broad input-validation umbrella.
#:
#: Deliberately not mapped, because no current card states that property:
#:
#: * CWE-78 / CWE-89 / CWE-94 (OS command, SQL, and code injection) await parameterized-sink cards.
#: * CWE-502 (deserialising untrusted data) and CWE-838 are not a codec round-trip law.
#: * CWE-601 (open redirect) is not tenant isolation.
#: * CWE-190/191/1339 (integer and precision errors) are not non-negative balances.
#: * CWE-287/306 (missing or broken authentication) are not capability revocation.
CWE_TO_CARD = {
    "CWE-863": "auth.no_privilege_escalation",
    "CWE-862": "auth.no_privilege_escalation",
    "CWE-613": "auth.capability_revocation",
    "CWE-639": "auth.tenant_isolation",
    "CWE-566": "auth.tenant_isolation",
    "CWE-770": "discovered.rate_limit_token_bucket",
    "CWE-79": "security.xss_output_encoding",
    "CWE-22": "security.path_traversal_containment",
    "CWE-23": "security.path_traversal_containment",
    "CWE-59": "security.path_traversal_containment",
    "CWE-400": "security.bounded_resource_allocation",
    "CWE-200": "security.info_exposure_non_leakage",
    "CWE-20": "security.strict_input_validation",
}

#: CWE -> the structural pattern from InvariantDB.Core.Patterns it exercises, for CWEs that
#: have no card today. Used to plan catalog growth rather than to score retrieval.
CWE_TO_PATTERN = {
    "CWE-78": "EscapedInput (candidate)",
    "CWE-89": "EscapedInput (candidate)",
    "CWE-94": "EscapedInput (candidate)",
}


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------


def resolve_token() -> tuple[str | None, str]:
    """Return (token, source). Never blocks on failure."""
    for var in ("GITHUB_TOKEN", "GH_TOKEN"):
        if os.environ.get(var):
            return os.environ[var].strip(), f"env:{var}"
    try:
        out = subprocess.run(
            ["gh", "auth", "token"], capture_output=True, text=True, check=False, timeout=5
        )
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip(), "gh auth token"
    except OSError:
        pass
    return None, "unauthenticated"


def existing_or_legacy(path: Path) -> Path:
    """`path`, or its pre-rename `.duckdb` twin when only that exists.

    The tables were first written with a `.duckdb` suffix although they are SQLite files; an
    archive built then keeps working without a rename.
    """
    legacy = path.with_suffix(".duckdb")
    return legacy if not path.exists() and legacy.exists() else path


def _request(url: str, token: str | None) -> tuple[dict, bytes]:
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "invariant-db-cve-corpus"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=120) as resp:
        # email.message.Message is case-insensitive; a plain dict is not (GitHub sends `Link`).
        return resp.headers, resp.read()


def _next_link(link_header: str | None) -> str | None:
    """Extract the `rel="next"` URL from a GitHub Link header."""
    if not link_header:
        return None
    for part in link_header.split(","):
        if 'rel="next"' in part:
            return part.split("<", 1)[1].split(">", 1)[0]
    return None


def fetch_all_advisories(
    token: str | None, dump_path: Path, log=print, max_pages: int = 0
) -> list[dict]:
    """Follow cursor pagination to the end; return every reviewed advisory.

    Writes each page to `dump_path` as newline-delimited JSON immediately, so an interrupted
    run leaves partial data that a later stage can consume.
    """
    advisories: list[dict] = []
    url: str | None = ADVISORY_LIST
    pages = 0
    with dump_path.open("w", encoding="utf-8") as dump:
        while url:
            for _attempt in range(6):
                try:
                    headers, body = _request(url, token)
                    break
                except urllib.error.HTTPError as exc:
                    if exc.code in (403, 429):
                        reset = int(exc.headers.get("x-ratelimit-reset") or 0)
                        wait = max(10, reset - int(time.time()) + 5)
                        log(f"  rate-limited ({exc.code}); sleeping {wait}s")
                        time.sleep(min(wait, 3700))
                        continue
                    raise
            else:
                raise RuntimeError(f"giving up on {url}")

            page = json.loads(body)
            if not page:
                break
            for adv in page:
                dump.write(json.dumps(adv) + "\n")
            advisories.extend(page)
            pages += 1
            if pages % 50 == 0:
                log(f"  {pages} pages, {len(advisories):,} advisories")
            url = _next_link(headers.get("link"))
            if max_pages and pages >= max_pages:
                url = None
    log(f"  {pages} pages, {len(advisories):,} advisories")
    return advisories


# ---------------------------------------------------------------------------
# Normalisation
# ---------------------------------------------------------------------------


def _ref_urls(adv: dict) -> list[str]:
    """References are plain URL strings in the REST payload (not {"url": ...} objects).

    Both shapes are tolerated so a schema drift cannot silently empty this list again: an
    earlier version read `.get("url")` off strings and classified every advisory as linkless.
    """
    out = []
    for ref in adv.get("references") or []:
        if isinstance(ref, dict):
            out.append(ref.get("url") or "")
        elif isinstance(ref, str):
            out.append(ref)
    return out


def _blob(adv: dict) -> str:
    """All advisory text that may carry a fix link or a "too small" note."""
    return f"{adv.get('description') or ''} {' '.join(_ref_urls(adv))}"


def classify(adv: dict) -> tuple[str, list[tuple[str, str]]]:
    """Return (bucket, [(repo, sha)]) for one advisory.

    Buckets: `has_commit`, `pr_only`, `small_no_link`, `no_link`.
    """
    text = _blob(adv)
    commits = list(
        dict.fromkeys((m.group(1).lower(), m.group(2).lower()) for m in COMMIT_RE.finditer(text))
    )
    if commits:
        return "has_commit", commits
    if PR_RE.search(text):
        return "pr_only", []
    if SMALL_FIX_RE.search(adv.get("description") or ""):
        return "small_no_link", []
    return "no_link", []


def ecosystem_map(adv: dict) -> dict[str, int]:
    out: dict[str, int] = {}
    for vuln in adv.get("vulnerabilities") or []:
        pkg = vuln.get("package") or {}
        eco = pkg.get("ecosystem") or "unknown"
        out[eco] = out.get(eco, 0) + 1
    return out


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS advisories (
    ghsa_id VARCHAR PRIMARY KEY,
    cve_id VARCHAR,
    severity VARCHAR,
    summary VARCHAR,
    html_url VARCHAR,
    cwes VARCHAR,
    ecosystems VARCHAR,
    bucket VARCHAR,
    n_commit_links INTEGER,
    description_len INTEGER
);
CREATE TABLE IF NOT EXISTS fix_commits (
    repo VARCHAR,
    sha VARCHAR,
    ghsa_id VARCHAR,
    PRIMARY KEY (repo, sha, ghsa_id)
);
"""


def write_db(advisories: list[dict], db_path: Path) -> dict[str, int]:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = db_path.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    conn = sqlite3.connect(tmp)
    conn.executescript(SCHEMA)
    buckets: dict[str, int] = {}
    for adv in advisories:
        bucket, commits = classify(adv)
        buckets[bucket] = buckets.get(bucket, 0) + 1
        cwes = ",".join(
            (c if isinstance(c, str) else (c or {}).get("cwe_id") or "")
            for c in (adv.get("cwes") or [])
        )
        conn.execute(
            "INSERT OR REPLACE INTO advisories VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                adv["ghsa_id"],
                adv.get("cve_id"),
                adv.get("severity"),
                (adv.get("summary") or "")[:500],
                adv.get("html_url"),
                cwes,
                ",".join(sorted(ecosystem_map(adv))),
                bucket,
                len(commits),
                len(adv.get("description") or ""),
            ),
        )
        for repo, sha in commits:
            conn.execute(
                "INSERT OR IGNORE INTO fix_commits VALUES (?,?,?)", (repo, sha, adv["ghsa_id"])
            )
    conn.commit()
    conn.close()
    tmp.replace(db_path)
    # Guard against the silent-empty-bucket failure: if the references schema changed again,
    # every advisory lands in `no_link` and the crawl still looks successful.
    n = max(len(advisories), 1)
    if buckets.get("has_commit", 0) / n < 0.10:
        raise RuntimeError(
            f"only {buckets.get('has_commit', 0)}/{n} advisories classified as fix-linked; "
            "expected >10% -- check the references/description parsing before trusting this run"
        )
    return buckets


def _cwe_num(cwe: str) -> int:
    """Sort CWE ids numerically (lexicographic order puts CWE-1004 before CWE-79)."""
    m = re.fullmatch(r"CWE-(\d+)", cwe or "")
    return int(m.group(1)) if m else 10**9


def coverage(advisories: list[dict]) -> dict:
    """Coverage table: advisories and fix commits per CWE, per card, per ecosystem."""
    per_cwe: dict[str, dict[str, int]] = {}
    per_card: dict[str, int] = {}
    per_eco: dict[str, int] = {}
    repos: set[str] = set()
    for adv in advisories:
        bucket, commits = classify(adv)
        if bucket != "has_commit":
            continue
        for repo, _ in commits:
            repos.add(repo)
        cwes = [
            (c if isinstance(c, str) else (c or {}).get("cwe_id") or "")
            for c in (adv.get("cwes") or [])
        ]
        for cwe in filter(None, cwes):
            entry = per_cwe.setdefault(cwe, {"advisories": 0, "with_fix_commit": 0})
            entry["advisories"] += 1
            entry["with_fix_commit"] += 1
            card = CWE_TO_CARD.get(cwe)
            if card:
                per_card[card] = per_card.get(card, 0) + 1
        for eco in ecosystem_map(adv):
            per_eco[eco] = per_eco.get(eco, 0) + 1
    return {
        "fix_commit_repos": len(repos),
        "by_cwe": dict(
            sorted(per_cwe.items(), key=lambda kv: (-kv[1]["with_fix_commit"], _cwe_num(kv[0])))
        ),
        "by_card": dict(sorted(per_card.items(), key=lambda kv: -kv[1])),
        "by_ecosystem": dict(sorted(per_eco.items(), key=lambda kv: -kv[1])),
        "cwe_to_card": CWE_TO_CARD,
        "cwe_to_pattern": CWE_TO_PATTERN,
    }


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out-dir", default="cve")
    parser.add_argument("--limit-pages", type=int, default=0, help="smoke test: stop after N pages")
    parser.add_argument(
        "--from-jsonl",
        action="store_true",
        help="reclassify an existing advisories.jsonl instead of crawling again",
    )
    args = parser.parse_args(argv)

    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    token, source = resolve_token()
    print(f"GitHub token: {source}")

    if args.from_jsonl:
        dump = out / "advisories.jsonl"
        lines = dump.read_text(encoding="utf-8").splitlines()
        advisories = [json.loads(line) for line in lines if line]
        print(f"  reclassified {len(advisories):,} advisories from {dump}")
    else:
        advisories = fetch_all_advisories(
            token, out / "advisories.jsonl", max_pages=args.limit_pages
        )

    buckets = write_db(advisories, out / "advisories.sqlite")
    cov = coverage(advisories)
    cov["bucket_totals"] = buckets
    cov["total_advisories"] = len(advisories)
    cov["distinct_cves"] = len({a.get("cve_id") for a in advisories if a.get("cve_id")})
    with (out / "coverage.json").open("w", encoding="utf-8") as fh:
        json.dump(cov, fh, indent=2)  # no sort_keys: it would undo the numeric CWE ordering

    print(f"\nTotal advisories: {len(advisories):,}")
    for bucket, count in sorted(buckets.items(), key=lambda kv: -kv[1]):
        print(f"  {bucket:14s} {count:7,}  {count / max(len(advisories), 1):6.1%}")
    print(f"Distinct fixing repos: {cov['fix_commit_repos']:,}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
