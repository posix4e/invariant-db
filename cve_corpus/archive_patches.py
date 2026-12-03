"""Stage 2: archive the diff of every fix commit the catalogue references.

For each `(repo, sha)` in `fix_commits`, this records the commit's own unified diff (the
patch as the developer wrote it) and, where the repository licence permits, the pre-fix and
post-fix text of each touched source hunk. The diff itself is *metadata* produced by the
vulnerability response: it is stored for every repository, because it is the record of what
the advisory describes. Verbatim source is stored only for permissive repositories (ADR-7).

Getting the diff for an arbitrary commit without cloning: GitHub's
`GET /repos/{repo}/commits/{sha}` returns the commit and, for commits with up to 300 changed
files, a `files[]` array of patches. That is one API call per commit against 26k commits, so
the stage is rate-limit-aware and resumable: results go to SQLite immediately, one row per
commit, and a rerun skips what is already there.

Fields the later stages need:

* `subject` — is this a real fix or a re-export?
* `n_files`, `n_source_files`, `nadded`, `nremoved` — the "too small" gate.
* `patch` — the diff, for the guard extractor.
* `license` — from the repo API, cached once per repo.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from collect_advisories import resolve_token  # noqa: E402

API = "https://api.github.com"
SOURCE_EXT = {
    ".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".go", ".rs", ".java", ".kt",
    ".rb", ".php", ".c", ".h", ".cc", ".cpp", ".hpp", ".cs", ".sol", ".swift", ".scala",
    ".ex", ".exs", ".erl", ".ml", ".hs", ".lua", ".pl", ".sh",
}
VENDOR = ("node_modules/", "vendor/", "third_party/", "dist/", "build/", "/generated/")

SCHEMA = """
CREATE TABLE IF NOT EXISTS patches (
    repo VARCHAR NOT NULL,
    sha VARCHAR NOT NULL,
    status VARCHAR NOT NULL,          -- ok | not_found | too_large | error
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
    pre_source TEXT,      -- NULL unless the licence is permissive
    post_source TEXT,     -- NULL unless the licence is permissive
    PRIMARY KEY (repo, sha, file_path)
);
"""

PERMISSIVE = {
    "MIT", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause", "ISC", "Unlicense", "0BSD",
    "CC0-1.0", "Zlib", "MIT-0", "BSL-1.0", "PostgreSQL",
}


class GitHub:
    """Tiny resumable, rate-limit-aware GitHub client."""

    def __init__(self, token: str | None, log=print) -> None:
        self.token = token
        self.log = log
        self.calls = 0
        #: URLs GitHub answered 422 for. Retrying cannot help, so they are reported, not raised.
        self.unprocessable: set[str] = set()

    def get(self, path: str, raw: bool = False):
        url = path if path.startswith("https://") else f"{API}{path}"
        for _ in range(8):
            headers = {
                "Accept": "application/vnd.github.v3.diff" if raw else "application/vnd.github+json",
                "User-Agent": "invariant-db-cve-corpus",
            }
            if self.token:
                headers["Authorization"] = f"Bearer {self.token}"
            req = urllib.request.Request(url, headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=120) as resp:  # noqa: S310
                    self.calls += 1
                    body = resp.read()
                    return (resp.headers, body)
            except urllib.error.HTTPError as exc:
                if exc.code in (403, 429):
                    reset = int(exc.headers.get("x-ratelimit-reset") or 0)
                    remaining = exc.headers.get("x-ratelimit-remaining")
                    wait = max(10, reset - int(time.time()) + 5)
                    if remaining not in (None, "0") and exc.code == 403:
                        return exc, b""  # secondary abuse limit on this path
                    self.log(f"    rate-limited; sleeping {min(wait, 3700)}s")
                    time.sleep(min(wait, 3700))
                    continue
                if exc.code == 404:
                    return exc, b""
                if exc.code == 422:
                    # GitHub's "unprocessable" is permanent for this (repo, sha): the sha is
                    # usually a blob/tree object rather than a commit. Record, do not retry.
                    self.unprocessable.add(url)
                    return exc, b""
                if exc.code >= 500:
                    time.sleep(5)
                    continue
                raise
        raise RuntimeError(f"giving up on {url}")

    def get_json(self, path: str):
        status, body = self.get(path)
        code = getattr(status, "code", 200)
        if code >= 400 or not body:
            return None
        return json.loads(body)


def _lang_of(path: str) -> str | None:
    ext = Path(path).suffix.lower()
    return ext if ext in SOURCE_EXT else None


def _is_vendored(path: str) -> bool:
    low = "/" + path.lower()
    return any(v in low for v in VENDOR)


def _call_raw_diff(gh: GitHub, repo: str, sha: str) -> str | None:
    """Fallback for commits whose patch GitHub omits because the diff is too large."""
    status, body = gh.get(f"/repos/{repo}/commits/{sha}", raw=True)
    if getattr(status, "code", 200) >= 400 or not body:
        return None
    text = body.decode("utf-8", "replace")
    return text if len(text) <= 2_000_000 else None


def run(db_path: Path, patch_dir: Path, max_commits: int = 0, log=print, catalog: Path | None = None) -> None:
    token, source = resolve_token()
    log(f"token: {source}")
    db_path.parent.mkdir(parents=True, exist_ok=True)
    patch_dir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.executescript(SCHEMA)
    catalog = catalog or (db_path.parent / "advisories.duckdb")
    if not catalog.is_file():
        raise SystemExit(f"catalogue not found: {catalog} (run collect_advisories.py first)")
    conn.execute("ATTACH DATABASE ? AS cat", [str(catalog)])

    pending = conn.execute(
        """
        SELECT DISTINCT fc.repo, fc.sha
        FROM cat.fix_commits fc
        LEFT JOIN patches p ON p.repo = fc.repo AND p.sha = fc.sha
        WHERE p.sha IS NULL
        ORDER BY fc.repo, fc.sha
        """
    ).fetchall()
    if max_commits:
        pending = pending[:max_commits]
    log(f"{len(pending):,} commits to fetch")

    gh = GitHub(token, log=log)
    meta_cache: dict[str, dict] = {}
    done = 0
    started = time.time()
    for repo, sha in pending:
        meta = meta_cache.get(repo)
        if meta is None:
            meta = conn.execute(
                "SELECT license, primary_lang, stars, archived, default_branch FROM repo_meta WHERE repo = ?",
                [repo],
            ).fetchone()
            if meta is None:
                data = gh.get_json(f"/repos/{repo}") or {}
                lic = ((data.get("license") or {}).get("spdx_id")) or None
                meta = (
                    lic,
                    data.get("language"),
                    data.get("stargazers_count"),
                    int(bool(data.get("archived"))),
                    data.get("default_branch"),
                )
                conn.execute(
                    "INSERT OR REPLACE INTO repo_meta "
                    "(repo, license, primary_lang, stars, archived, default_branch) "
                    "VALUES (?,?,?,?,?,?)",
                    (repo, *meta),
                )
            meta_cache[repo] = {"license": meta[0]}
        license_ = meta[0] if isinstance(meta, tuple) else meta.get("license")

        status, body = gh.get(f"/repos/{repo}/commits/{sha}")
        code = getattr(status, "code", 200)
        if code == 404:
            conn.execute(
                "INSERT OR REPLACE INTO patches (repo, sha, status, license) VALUES (?,?,?,?)",
                (repo, sha, "not_found", license_),
            )
            done += 1
            continue
        if code == 422:
            conn.execute(
                "INSERT OR REPLACE INTO patches (repo, sha, status, license) VALUES (?,?,?,?)",
                (repo, sha, "unprocessable", license_),
            )
            done += 1
            continue
        if code >= 400 or not body:
            conn.execute(
                "INSERT OR REPLACE INTO patches (repo, sha, status, license) VALUES (?,?,?,?)",
                (repo, sha, "error", license_),
            )
            done += 1
            continue

        try:
            commit = json.loads(body)
            files = commit.get("files") or []
            patch = "\n".join(
                f"diff --git a/{f.get('filename')} b/{f.get('filename')}\n{f.get('patch') or ''}"
                for f in files
                if f.get("patch")
            )
            if not files or all(not f.get("patch") for f in files):
                patch = _call_raw_diff(gh, repo, sha) or ""

            n_source = sum(
                1
                for f in files
                if _lang_of(f.get("filename") or "") and not _is_vendored(f.get("filename") or "")
            )
            n_added = sum(f.get("additions") or 0 for f in files)
            n_removed = sum(f.get("deletions") or 0 for f in files)
            conn.execute(
                "INSERT OR REPLACE INTO patches "
                "(repo, sha, status, subject, author_date, n_files, n_source_files, n_added, n_removed, license, patch) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (
                    repo,
                    sha,
                    "ok" if files else "too_large",
                    (commit.get("commit") or {}).get("message", "").splitlines()[0][:300],
                    ((commit.get("commit") or {}).get("author") or {}).get("date"),
                    len(files),
                    n_source,
                    n_added,
                    n_removed,
                    license_,
                    patch[:400_000] or None,
                ),
            )
            if license_ in PERMISSIVE:
                for f in files:
                    fn = f.get("filename") or ""
                    lang = _lang_of(fn)
                    if not lang or _is_vendored(fn) or not f.get("patch"):
                        continue
                    conn.execute(
                        "INSERT OR REPLACE INTO touched_sources "
                        "(repo, sha, file_path, language, additions, deletions, pre_source, post_source) "
                        "VALUES (?,?,?,?,?,?,?,?)",
                        (
                            repo, sha, fn, lang,
                            f.get("additions") or 0, f.get("deletions") or 0,
                            None,  # filled by the evaluate stage from the same API payload
                            None,
                        ),
                    )
        except Exception as exc:  # noqa: BLE001 - one bad commit must not stop the run
            conn.execute(
                "INSERT OR REPLACE INTO patches (repo, sha, status, license) VALUES (?,?,?,?)",
                (repo, sha, "error", license_),
            )
            log(f"    error on {repo}@{sha[:12]}: {type(exc).__name__}: {exc}")
        done += 1
        if done % 50 == 0:
            conn.commit()  # batch: one fsync per 50 commits rather than per row
            rate = done / max(time.time() - started, 1)
            eta = (len(pending) - done) / rate / 60 if rate else 0
            log(f"  {done:,}/{len(pending):,}  {rate * 3600:,.0f}/h  eta {eta:,.0f} min")
    conn.commit()


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", default="cve/patches.duckdb")
    parser.add_argument("--out-dir", default="cve")
    parser.add_argument("--max-commits", type=int, default=0)
    args = parser.parse_args(argv)
    run(Path(args.db), Path(args.out_dir), max_commits=args.max_commits)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
