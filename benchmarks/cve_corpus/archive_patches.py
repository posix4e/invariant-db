"""Stage 2: archive the diff of every fix commit the catalogue references.

For each `(repo, sha)` in `fix_commits`, this records the commit's unified diff and a few
counts, into a local SQLite file.

Licence: the diff is stored for **every** repository, whatever its licence, and a diff is
verbatim source. The archive is therefore a local working copy only: `cve/` is git-ignored
and must not be published. Nothing from a repository outside the permissive allow-list may
be copied from it into the catalog except as an identifier-abstracted shape (ADR-7). The
licence is resolved here, per repository, so later stages can enforce that. This stage does
not fetch whole files; `touched_sources` is an index of changed source files, not their text.

Getting the diff for an arbitrary commit without cloning: GitHub's
`GET /repos/{repo}/commits/{sha}` returns the commit and, for commits with up to 300 changed
files, a `files[]` array of patches. That is one API call per commit against 26k commits, so
the stage is rate-limit-aware and resumable: results go to SQLite immediately, one row per
commit, and a rerun fetches only what is missing or previously failed with a transient error.

Fields the later stages need:

* `subject` — is this a real fix or a re-export?
* `n_files`, `n_source_files`, `n_added`, `n_removed` — the "too small" gate.
* `patch` — the diff.
* `license` — from the repo API, cached once per repo.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "miner" / "src"))
sys.path.insert(0, str(HERE))

from collect_advisories import existing_or_legacy, resolve_token
from paths import is_source, language_ext

from invariant_miner.sampler import is_permissive_license

API = "https://api.github.com"
MAX_ATTEMPTS = 8
MAX_WAIT_SECONDS = 3700

SCHEMA = """
CREATE TABLE IF NOT EXISTS patches (
    repo VARCHAR NOT NULL,
    sha VARCHAR NOT NULL,
    -- ok | too_large | not_found | unprocessable | forbidden | error (error is retried)
    status VARCHAR NOT NULL,
    subject VARCHAR,
    author_date VARCHAR,
    n_files INTEGER,
    n_source_files INTEGER,
    n_added INTEGER,
    n_removed INTEGER,
    license VARCHAR,
    patch TEXT,
    fetched_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (repo, sha)
);
CREATE TABLE IF NOT EXISTS repo_meta (
    repo VARCHAR PRIMARY KEY,
    license VARCHAR,
    primary_lang VARCHAR,
    stars INTEGER,
    archived INTEGER,
    default_branch VARCHAR,
    fetched_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS touched_sources (
    repo VARCHAR NOT NULL,
    sha VARCHAR NOT NULL,
    file_path VARCHAR NOT NULL,
    language VARCHAR,
    additions INTEGER,
    deletions INTEGER,
    PRIMARY KEY (repo, sha, file_path)
);
"""

#: HTTP status -> stored status, for answers that are permanent for this (repo, sha).
PERMANENT_STATUS = {404: "not_found", 422: "unprocessable", 403: "forbidden", 451: "forbidden"}


def rate_limit_wait(exc: urllib.error.HTTPError, body: bytes, now: float) -> int | None:
    """Seconds to wait before retrying, or None when the error is not a rate limit.

    GitHub signals its primary limit with `x-ratelimit-remaining: 0` and a reset time, and
    its secondary limit with a `retry-after` header or, failing that, a message that says
    so. A 403 with none of these is a real refusal for this object and is not retried.
    """
    if exc.code not in (403, 429):
        return None
    headers = exc.headers
    retry_after = (headers.get("retry-after") or "").strip()
    if retry_after.isdigit():
        return int(retry_after) + 1
    if headers.get("x-ratelimit-remaining") == "0":
        reset = int(headers.get("x-ratelimit-reset") or 0)
        return max(10, reset - int(now) + 5)
    if exc.code == 429 or b"rate limit" in body.lower():
        return 60
    return None


class GitHub:
    """Tiny rate-limit-aware GitHub client."""

    def __init__(self, token: str | None, log=print, sleep=time.sleep, opener=None) -> None:
        self.token = token
        self.log = log
        self.calls = 0
        self._sleep = sleep
        self._open = opener or urllib.request.urlopen

    def get(self, path: str, raw: bool = False):
        """Return (headers, body), or (HTTPError, b"") for an answer retrying cannot change.

        Rate limits and server errors are waited out. If they persist the call raises, so a
        throttled run stops with nothing recorded for this commit instead of marking it failed.
        """
        url = path if path.startswith("https://") else f"{API}{path}"
        headers = {
            "Accept": "application/vnd.github.v3.diff" if raw else "application/vnd.github+json",
            "User-Agent": "invariant-db-cve-corpus",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        for _ in range(MAX_ATTEMPTS):
            req = urllib.request.Request(url, headers=headers)
            try:
                with self._open(req, timeout=120) as resp:
                    self.calls += 1
                    return resp.headers, resp.read()
            except urllib.error.HTTPError as exc:
                wait = rate_limit_wait(exc, exc.read() or b"", time.time())
                if wait is not None:
                    self.log(f"    rate-limited; sleeping {min(wait, MAX_WAIT_SECONDS)}s")
                    self._sleep(min(wait, MAX_WAIT_SECONDS))
                elif exc.code in PERMANENT_STATUS:
                    return exc, b""
                elif exc.code >= 500:
                    self._sleep(5)
                else:
                    raise
        raise RuntimeError(f"giving up on {url}")

    def get_json(self, path: str):
        status, body = self.get(path)
        code = getattr(status, "code", 200)
        if code >= 400 or not body:
            return None
        return json.loads(body)


def _call_raw_diff(gh: GitHub, repo: str, sha: str) -> str | None:
    """Fallback for commits whose patch GitHub omits because the diff is too large."""
    status, body = gh.get(f"/repos/{repo}/commits/{sha}", raw=True)
    if getattr(status, "code", 200) >= 400 or not body:
        return None
    text = body.decode("utf-8", "replace")
    return text if len(text) <= 2_000_000 else None


def _repo_license(conn: sqlite3.Connection, gh: GitHub, repo: str) -> str | None:
    """The repository's SPDX id, fetched once and kept in `repo_meta`."""
    row = conn.execute("SELECT license FROM repo_meta WHERE repo = ?", [repo]).fetchone()
    if row is not None:
        return row[0]
    data = gh.get_json(f"/repos/{repo}") or {}
    spdx = (data.get("license") or {}).get("spdx_id") or None
    conn.execute(
        "INSERT OR REPLACE INTO repo_meta "
        "(repo, license, primary_lang, stars, archived, default_branch) VALUES (?,?,?,?,?,?)",
        (
            repo,
            spdx,
            data.get("language"),
            data.get("stargazers_count"),
            int(bool(data.get("archived"))),
            data.get("default_branch"),
        ),
    )
    return spdx


def _store_commit(
    conn: sqlite3.Connection, gh: GitHub, repo: str, sha: str, body: bytes, license_: str | None
) -> str:
    """Store one fetched commit; return the status written to its row."""
    commit = json.loads(body)
    files = commit.get("files") or []
    patch = "\n".join(
        f"diff --git a/{f.get('filename')} b/{f.get('filename')}\n{f.get('patch') or ''}"
        for f in files
        if f.get("patch")
    )
    if not patch:
        patch = _call_raw_diff(gh, repo, sha) or ""
    sources = [f for f in files if is_source(f.get("filename") or "")]
    message = (commit.get("commit") or {}).get("message") or ""
    status = "ok" if files else "too_large"
    conn.execute(
        "INSERT OR REPLACE INTO patches "
        "(repo, sha, status, subject, author_date, n_files, n_source_files, n_added, n_removed, "
        "license, patch) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (
            repo,
            sha,
            status,
            message.splitlines()[0][:300] if message else "",
            ((commit.get("commit") or {}).get("author") or {}).get("date"),
            len(files),
            len(sources),
            sum(f.get("additions") or 0 for f in files),
            sum(f.get("deletions") or 0 for f in files),
            license_,
            patch[:400_000] or None,
        ),
    )
    for f in sources if is_permissive_license(license_) else ():
        if not f.get("patch"):
            continue
        name = f["filename"]
        conn.execute(
            "INSERT OR REPLACE INTO touched_sources "
            "(repo, sha, file_path, language, additions, deletions) VALUES (?,?,?,?,?,?)",
            (repo, sha, name, language_ext(name), f.get("additions") or 0, f.get("deletions") or 0),
        )
    return status


def run(
    db_path: Path,
    max_commits: int = 0,
    log=print,
    catalog: Path | None = None,
    gh: GitHub | None = None,
) -> dict[str, int]:
    """Fetch every pending commit; return how many rows ended in each status."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.executescript(SCHEMA)
    catalog = catalog or existing_or_legacy(db_path.parent / "advisories.sqlite")
    if not catalog.is_file():
        raise SystemExit(f"catalogue not found: {catalog} (run collect_advisories.py first)")
    conn.execute("ATTACH DATABASE ? AS cat", [str(catalog)])

    # `error` rows are transient failures from an earlier run: fetch them again.
    pending = conn.execute(
        """
        SELECT DISTINCT fc.repo, fc.sha
        FROM cat.fix_commits fc
        LEFT JOIN patches p ON p.repo = fc.repo AND p.sha = fc.sha
        WHERE p.sha IS NULL OR p.status = 'error'
        ORDER BY fc.repo, fc.sha
        """
    ).fetchall()
    if max_commits:
        pending = pending[:max_commits]
    log(f"{len(pending):,} commits to fetch")

    if gh is None:
        token, source = resolve_token()
        log(f"token: {source}")
        gh = GitHub(token, log=log)
    outcome: dict[str, int] = {}
    started = time.time()
    for done, (repo, sha) in enumerate(pending, 1):
        license_ = _repo_license(conn, gh, repo)
        status, body = gh.get(f"/repos/{repo}/commits/{sha}")
        code = getattr(status, "code", 200)
        stored = PERMANENT_STATUS.get(code) or ("error" if code >= 400 or not body else None)
        if stored is None:
            try:
                stored = _store_commit(conn, gh, repo, sha, body, license_)
            except (ValueError, KeyError, TypeError, AttributeError) as exc:
                # One malformed payload must not stop the run; it is retried next time.
                stored = "error"
                log(f"    error on {repo}@{sha[:12]}: {type(exc).__name__}: {exc}")
        if stored not in ("ok", "too_large"):
            conn.execute(
                "INSERT OR REPLACE INTO patches (repo, sha, status, license) VALUES (?,?,?,?)",
                (repo, sha, stored, license_),
            )
        outcome[stored] = outcome.get(stored, 0) + 1
        if done % 50 == 0:
            conn.commit()  # batch: one fsync per 50 commits rather than per row
            rate = done / max(time.time() - started, 1)
            eta = (len(pending) - done) / rate / 60 if rate else 0
            log(f"  {done:,}/{len(pending):,}  {rate * 3600:,.0f}/h  eta {eta:,.0f} min")
    conn.commit()
    conn.close()
    return outcome


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", default="cve/patches.sqlite")
    parser.add_argument("--max-commits", type=int, default=0)
    args = parser.parse_args(argv)
    outcome = run(existing_or_legacy(Path(args.db)), max_commits=args.max_commits)
    print(", ".join(f"{status}: {count:,}" for status, count in sorted(outcome.items())))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
