"""Stage 5: mine newly introduced guard predicates from archived CVE fix commits.

Reads fix commits from `cve/patches.sqlite` (and optionally `cve/advisories.sqlite`),
fetches whole pre-fix (parent commit) and post-fix files for authored, non-test source
files supported by `invariant_miner.extractors`, and extracts guards that were added on
changed lines and absent before the fix (`invariant_miner.diff_miner.new_guards_between`).

Licence policy (ADR-7) is enforced strictly before any row is persisted to SQLite or
exported to Parquet:

* For repositories on `invariant_miner.sampler.PERMISSIVE_LICENSES`, `raw_expression`,
  `normalized_expr`, `context_snippet`, and `variable_names` are stored as extracted.
* For all other repositories (including missing, unknown, or `NOASSERTION` licences),
  `raw_expression` and `context_snippet` are strictly `NULL`, `normalized_expr` holds
  only an identifier-abstracted shape verified with `is_abstracted_shape`, and
  `variable_names` is sorted alphabetically.

Whole fetched source files are held only in memory and never persisted to disk. Output
databases and optional Parquet files should stay under git-ignored `cve/` (or another
out-of-git path) unless explicitly selected for catalog import.
"""

from __future__ import annotations

import argparse
import base64
import difflib
import json
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
sys.path.insert(0, str(REPO_ROOT / "miner" / "src"))
sys.path.insert(0, str(HERE))

import duckdb
from archive_patches import (
    API,
    MAX_ATTEMPTS,
    MAX_WAIT_SECONDS,
    PERMANENT_STATUS,
    rate_limit_wait,
)
from collect_advisories import existing_or_legacy, resolve_token
from eval_blind import _blocks
from paths import is_query_source, is_vendored

from invariant_miner.diff_miner import MAX_FILES_PER_COMMIT, new_guards_between
from invariant_miner.extractors import EXT_LANGUAGE, is_unit_test_path
from invariant_miner.harvest import DEFAULT_MAX_FILE_BYTES
from invariant_miner.models import MinedPredicate
from invariant_miner.normalizer import (
    abstract_identifiers,
    enrich_predicate,
    extract_variable_names,
    is_abstracted_shape,
)
from invariant_miner.sampler import is_permissive_license
from invariant_miner.snapshots import quote_sql_str

_HUNK_HEADER_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
_FULL_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_GENERIC_CWE_PREFIX = ("NVD-CWE-noinfo", "NVD-CWE-Other")

#: Commit statuses considered complete on `--resume` (transient `error` is always retried;
#: `skipped_license` is retried when running without `--permissive-only`).
TERMINAL_STATUSES = frozenset(
    {
        "ok",
        "no_guards",
        "no_parent",
        "no_mineable_files",
        "too_many_files",
        "not_found",
        "unprocessable",
        "forbidden",
    }
)

#: Non-embedding columns of `mined_predicates` in `db/schema.sql` order.
MINED_PREDICATES_COLUMNS = (
    ("predicate_id", "VARCHAR"),
    ("repo_id", "VARCHAR"),
    ("commit_sha", "VARCHAR"),
    ("file_path", "VARCHAR"),
    ("line_start", "INTEGER"),
    ("line_end", "INTEGER"),
    ("source_kind", "VARCHAR"),
    ("language", "VARCHAR"),
    ("raw_expression", "VARCHAR"),
    ("normalized_expr", "VARCHAR"),
    ("context_snippet", "VARCHAR"),
    ("variable_names", "VARCHAR[]"),
    ("mined_at", "TIMESTAMP"),
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS repo_licenses (
    repo VARCHAR PRIMARY KEY,
    license VARCHAR,
    fetched_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS mined_commits (
    repo VARCHAR NOT NULL,
    sha VARCHAR NOT NULL,
    resolved_sha VARCHAR,
    parent_sha VARCHAR,
    license VARCHAR,
    is_permissive INTEGER NOT NULL DEFAULT 0,
    -- ok | no_guards | no_parent | no_mineable_files | too_many_files |
    -- skipped_license | not_found | unprocessable | forbidden | error
    status VARCHAR NOT NULL,
    files_examined INTEGER NOT NULL DEFAULT 0,
    files_skipped INTEGER NOT NULL DEFAULT 0,
    guards_found INTEGER NOT NULL DEFAULT 0,
    mined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (repo, sha)
);
CREATE TABLE IF NOT EXISTS mined_guards (
    predicate_id VARCHAR PRIMARY KEY,
    repo_id VARCHAR NOT NULL,
    repo VARCHAR NOT NULL,
    commit_sha VARCHAR NOT NULL,
    file_path VARCHAR NOT NULL,
    line_start INTEGER,
    line_end INTEGER,
    source_kind VARCHAR NOT NULL,
    language VARCHAR NOT NULL,
    license VARCHAR,
    is_permissive INTEGER NOT NULL DEFAULT 0,
    raw_expression VARCHAR,
    normalized_expr VARCHAR NOT NULL,
    context_snippet VARCHAR,
    variable_names_json VARCHAR NOT NULL,
    ghsa_ids_json VARCHAR NOT NULL DEFAULT '[]',
    cwes_json VARCHAR NOT NULL DEFAULT '[]',
    mined_at VARCHAR NOT NULL,
    CHECK (is_permissive = 1 OR (raw_expression IS NULL AND context_snippet IS NULL))
);
"""


# ---------------------------------------------------------------------------
# Filtering and diff line-range helpers
# ---------------------------------------------------------------------------


def is_mineable_source(path: str) -> bool:
    """True for authored, non-test source files supported by `invariant_miner.extractors`."""
    if not path:
        return False
    ext = Path(path).suffix.lower()
    if ext not in EXT_LANGUAGE:
        return False
    if is_query_source(path):
        return True
    # Cover extractor extensions absent from `paths.SOURCE_EXT` (e.g. .zig, .sql, .mts).
    return not is_vendored(path) and not is_unit_test_path(path)


def _coalesce_lines(line_numbers: list[int]) -> list[tuple[int, int]]:
    """Collapse sorted/unsorted positive 1-based line numbers into inclusive (start, end) ranges."""
    unique = sorted({n for n in line_numbers if n > 0})
    if not unique:
        return []
    ranges: list[tuple[int, int]] = []
    start = prev = unique[0]
    for num in unique[1:]:
        if num == prev + 1:
            prev = num
        else:
            ranges.append((start, prev))
            start = prev = num
    ranges.append((start, prev))
    return ranges


def patch_added_line_ranges(patch: str) -> list[tuple[int, int]]:
    """Extract exact added post-image 1-based line ranges from a single-file unified patch.

    Handles GitHub's `files[].patch` format (which omits `---`/`+++` headers) as well as
    standard `git diff` hunks. Only genuinely added (`+`) lines inside a hunk are emitted,
    ignoring unchanged context lines so context-only neighbours are not falsely matched.
    """
    added_lines: list[int] = []
    new_line: int | None = None
    for line in patch.splitlines():
        if line.startswith("diff --git "):
            new_line = None
            continue
        if line.startswith("@@"):
            match = _HUNK_HEADER_RE.match(line)
            if match:
                count = int(match.group(2)) if match.group(2) is not None else 1
                new_line = int(match.group(1)) if count > 0 else None
            else:
                new_line = None
            continue
        if new_line is None:
            continue
        if line.startswith("+"):
            added_lines.append(new_line)
            new_line += 1
        elif line.startswith("-"):
            continue
        elif line.startswith(" ") or not line:
            new_line += 1
        # `\ No newline at end of file` leaves `new_line` unchanged.
    return _coalesce_lines(added_lines)


def diff_added_line_ranges(old_text: str, new_text: str) -> list[tuple[int, int]]:
    """Fallback exact added 1-based line ranges computed directly from pre/post file text."""
    old_lines = old_text.splitlines()
    new_lines = new_text.splitlines()
    matcher = difflib.SequenceMatcher(a=old_lines, b=new_lines, autojunk=False)
    ranges: list[tuple[int, int]] = []
    for tag, _i1, _i2, j1, j2 in matcher.get_opcodes():
        if tag in ("insert", "replace") and j2 > j1:
            ranges.append((j1 + 1, j2))
    return ranges


def _clean_spdx(spdx: str | None) -> str | None:
    if not spdx:
        return None
    cleaned = spdx.strip()
    if not cleaned or cleaned.upper() == "NOASSERTION":
        return None
    return cleaned


def _clean_cwes(cwe_text: str | None) -> list[str]:
    return [c for c in (cwe_text or "").split(",") if c and not c.startswith(_GENERIC_CWE_PREFIX)]


def _normalize_repo_id(repo: str) -> str:
    return f"gh:{repo.strip()}"


def _is_binary_bytes(raw: bytes) -> bool:
    return b"\x00" in raw[:8192]


# ---------------------------------------------------------------------------
# ADR-7 enforcement
# ---------------------------------------------------------------------------


def enforce_adr7(pred: MinedPredicate, *, is_permissive: bool) -> MinedPredicate:
    """Validate and enforce ADR-7 licence rules on a `MinedPredicate`.

    For non-permissive repositories:
    - `raw_expression` and `context_snippet` are forced to `None`.
    - `normalized_expr` is guaranteed to satisfy `is_abstracted_shape`.
    - `variable_names` is sorted alphabetically.
    """
    if is_permissive:
        return pred

    raw_src = pred.raw_expression
    norm = pred.normalized_expr
    if norm is None:
        if raw_src is None:
            raise ValueError(f"predicate {pred.predicate_id} has neither raw nor normalized expr")
        norm = abstract_identifiers(raw_src)
    elif not is_abstracted_shape(norm):
        norm = abstract_identifiers(norm)

    if not is_abstracted_shape(norm):
        raise ValueError(
            f"ADR-7 violation: non-abstracted identifier survived in {pred.predicate_id}: {norm!r}"
        )

    vars_list = list(pred.variable_names)
    if not vars_list and raw_src:
        vars_list = extract_variable_names(raw_src)

    return pred.model_copy(
        update={
            "raw_expression": None,
            "context_snippet": None,
            "normalized_expr": norm,
            "variable_names": sorted(vars_list),
        }
    )


# ---------------------------------------------------------------------------
# Fetcher protocol and GitHub REST implementation
# ---------------------------------------------------------------------------


class CommitFetcher(Protocol):
    """Minimal dependency-injection interface for GitHub commit and whole-file fetching."""

    def get_repo_license(self, repo: str) -> str | None:
        """Return SPDX licence string for `repo`, or None when absent/unknown/inaccessible."""

    def get_commit(self, repo: str, sha: str) -> tuple[int, dict[str, Any] | None]:
        """Return `(http_status, commit_payload)` for `(repo, sha)`."""

    def get_file(self, repo: str, path: str, ref: str) -> tuple[int, bytes | None]:
        """Return `(http_status, raw_bytes)` for `path` at git `ref`."""


class GitHubCommitFetcher:
    """Rate-limit-aware GitHub REST fetcher reusing `archive_patches.rate_limit_wait`."""

    def __init__(
        self,
        token: str | None,
        *,
        log=print,
        sleep=time.sleep,
        opener=None,
        now=time.time,
        timeout: int = 120,
    ) -> None:
        self.token = token
        self.log = log
        self.calls = 0
        self._sleep = sleep
        self._open = opener or urllib.request.urlopen
        self._now = now
        self._timeout = timeout

    def request(self, path: str, *, accept: str = "application/vnd.github+json"):
        """Return `(headers, body)` on success or `(HTTPError, b"")` for permanent errors.

        Primary and secondary rate limits (403/429) and 5xx server errors are waited out
        and retried up to `MAX_ATTEMPTS`. Persistent throttling raises `RuntimeError` so a
        run stops without falsely marking remaining commits as failed.
        """
        url = path if path.startswith("https://") else f"{API}{path}"
        headers = {
            "Accept": accept,
            "User-Agent": "invariant-db-cve-corpus",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"

        for _ in range(MAX_ATTEMPTS):
            req = urllib.request.Request(url, headers=headers)
            try:
                with self._open(req, timeout=self._timeout) as resp:
                    self.calls += 1
                    return resp.headers, resp.read()
            except urllib.error.HTTPError as exc:
                body = exc.read() or b""
                wait = rate_limit_wait(exc, body, self._now())
                if wait is not None:
                    delay = min(wait, MAX_WAIT_SECONDS)
                    self.log(f"    rate-limited ({exc.code}); sleeping {delay}s")
                    self._sleep(delay)
                elif exc.code in PERMANENT_STATUS:
                    return exc, b""
                elif exc.code >= 500:
                    self._sleep(5)
                else:
                    raise
            except (urllib.error.URLError, TimeoutError) as exc:
                self.log(f"    transient network error ({exc}); sleeping 5s")
                self._sleep(5)
        raise RuntimeError(f"giving up on {url}")

    def get_repo_license(self, repo: str) -> str | None:
        status, body = self.request(f"/repos/{repo}")
        if getattr(status, "code", 200) >= 400 or not body:
            return None
        try:
            data = json.loads(body)
        except ValueError:
            return None
        if not isinstance(data, dict):
            return None
        return _clean_spdx((data.get("license") or {}).get("spdx_id"))

    def get_commit(self, repo: str, sha: str) -> tuple[int, dict[str, Any] | None]:
        status, body = self.request(f"/repos/{repo}/commits/{sha}")
        code = int(getattr(status, "code", 200))
        if code >= 400 or not body:
            return code, None
        try:
            data = json.loads(body)
        except ValueError:
            return 502, None
        return (200, data) if isinstance(data, dict) else (502, None)

    def get_file(self, repo: str, path: str, ref: str) -> tuple[int, bytes | None]:
        quoted_path = urllib.parse.quote(path.lstrip("/"), safe="/")
        quoted_ref = urllib.parse.quote(ref, safe="")
        status, body = self.request(
            f"/repos/{repo}/contents/{quoted_path}?ref={quoted_ref}",
            accept="application/vnd.github.raw+json",
        )
        code = int(getattr(status, "code", 200))
        if code >= 400:
            return code, None
        content_type = ""
        if hasattr(status, "get"):
            content_type = (status.get("content-type") or "").lower()
        # Handle standard GitHub Contents JSON envelope if a proxy/stub ignored raw media type.
        if "application/json" in content_type and body.lstrip().startswith(b"{"):
            try:
                obj = json.loads(body)
            except ValueError:
                obj = None
            if (
                isinstance(obj, dict)
                and obj.get("encoding") == "base64"
                and isinstance(obj.get("content"), str)
            ):
                return 200, base64.b64decode(obj["content"])
        return 200, body


# ---------------------------------------------------------------------------
# Per-commit extraction
# ---------------------------------------------------------------------------


def _extract_file_guards(
    old_text: str,
    new_text: str,
    added_ranges: list[tuple[int, int]],
    *,
    repo_id: str,
    rel_path: str,
    commit_sha: str,
    is_permissive: bool,
) -> list[MinedPredicate]:
    """Run `new_guards_between` + `enrich_predicate` and enforce ADR-7 on each record."""
    if not added_ranges:
        return []
    raw_preds = new_guards_between(
        old_text,
        new_text,
        added_ranges,
        repo_id=repo_id,
        rel_path=rel_path,
        commit_sha=commit_sha,
        is_permissive=is_permissive,
    )
    out: list[MinedPredicate] = []
    for pred in raw_preds:
        had_vars = bool(pred.variable_names)
        enriched = enrich_predicate(pred)
        # Do not back-fill synthetic placeholder names (`v1`, `v2`) on stripped rows that had none.
        if not is_permissive and not had_vars and pred.raw_expression is None:
            enriched = enriched.model_copy(update={"variable_names": []})
        out.append(enforce_adr7(enriched, is_permissive=is_permissive))
    return out


def mine_commit(
    fetcher: CommitFetcher,
    *,
    repo: str,
    sha: str,
    license_: str | None,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    max_files_per_commit: int = MAX_FILES_PER_COMMIT,
    skip_merges: bool = False,
) -> dict[str, Any]:
    """Fetch metadata and whole pre/post files for one fix commit and extract new guards.

    Returns a dict with keys `status`, `resolved_sha`, `parent_sha`, `is_permissive`,
    `files_examined`, `files_skipped`, and `guards` (`list[MinedPredicate]`).
    """
    permissive = is_permissive_license(license_)
    code, commit = fetcher.get_commit(repo, sha)
    if commit is None:
        status = PERMANENT_STATUS.get(code, "error")
        return {
            "status": status,
            "resolved_sha": None,
            "parent_sha": None,
            "is_permissive": permissive,
            "files_examined": 0,
            "files_skipped": 0,
            "guards": [],
        }

    raw_sha = str(commit.get("sha") or sha).strip().lower()
    resolved_sha = raw_sha if _FULL_SHA_RE.match(raw_sha) else sha.strip().lower()

    parents = [p for p in (commit.get("parents") or []) if isinstance(p, dict) and p.get("sha")]
    if not parents or (skip_merges and len(parents) > 1):
        return {
            "status": "no_parent",
            "resolved_sha": resolved_sha,
            "parent_sha": None,
            "is_permissive": permissive,
            "files_examined": 0,
            "files_skipped": 0,
            "guards": [],
        }
    parent_sha = str(parents[0]["sha"]).strip().lower()

    files = commit.get("files") or []
    if not files:
        return {
            "status": "no_mineable_files",
            "resolved_sha": resolved_sha,
            "parent_sha": parent_sha,
            "is_permissive": permissive,
            "files_examined": 0,
            "files_skipped": 0,
            "guards": [],
        }
    if len(files) > max_files_per_commit:
        return {
            "status": "too_many_files",
            "resolved_sha": resolved_sha,
            "parent_sha": parent_sha,
            "is_permissive": permissive,
            "files_examined": 0,
            "files_skipped": len(files),
            "guards": [],
        }

    candidates: list[dict[str, Any]] = []
    for entry in files:
        if not isinstance(entry, dict):
            continue
        file_status = str(entry.get("status") or "modified").lower()
        # Only edits to pre-existing files count as a fix introducing a guard.
        if file_status in ("added", "removed", "copied", "unchanged"):
            continue
        new_path = str(entry.get("filename") or "").strip()
        if not is_mineable_source(new_path):
            continue
        if file_status == "renamed" and not entry.get("patch") and (entry.get("changes") or 0) == 0:
            continue
        if entry.get("additions") == 0 and entry.get("patch"):
            continue
        candidates.append(entry)

    if not candidates:
        return {
            "status": "no_mineable_files",
            "resolved_sha": resolved_sha,
            "parent_sha": parent_sha,
            "is_permissive": permissive,
            "files_examined": 0,
            "files_skipped": 0,
            "guards": [],
        }

    repo_id = _normalize_repo_id(repo)
    collected: dict[str, MinedPredicate] = {}
    examined = 0
    skipped = 0
    transient_failures = 0

    for entry in candidates:
        new_path = str(entry["filename"]).strip()
        file_status = str(entry.get("status") or "modified").lower()
        old_path = (
            str(entry.get("previous_filename") or new_path).strip()
            if file_status == "renamed"
            else new_path
        )
        patch = entry.get("patch") or ""
        added = patch_added_line_ranges(patch) if patch else []
        if patch and not added:
            skipped += 1
            continue

        old_code, old_bytes = fetcher.get_file(repo, old_path, parent_sha)
        if old_bytes is None:
            skipped += 1
            if old_code not in PERMANENT_STATUS:
                transient_failures += 1
            continue
        if len(old_bytes) > max_file_bytes or _is_binary_bytes(old_bytes):
            skipped += 1
            continue

        new_code, new_bytes = fetcher.get_file(repo, new_path, resolved_sha)
        if new_bytes is None:
            skipped += 1
            if new_code not in PERMANENT_STATUS:
                transient_failures += 1
            continue
        if len(new_bytes) > max_file_bytes or _is_binary_bytes(new_bytes):
            skipped += 1
            continue

        old_text = old_bytes.decode("utf-8", "replace")
        new_text = new_bytes.decode("utf-8", "replace")
        if not patch:
            added = diff_added_line_ranges(old_text, new_text)
        if not added:
            skipped += 1
            continue

        examined += 1
        try:
            guards = _extract_file_guards(
                old_text,
                new_text,
                added,
                repo_id=repo_id,
                rel_path=new_path,
                commit_sha=resolved_sha,
                is_permissive=permissive,
            )
        except (RecursionError, ValueError):
            skipped += 1
            continue
        for guard in guards:
            collected.setdefault(guard.predicate_id, guard)

    if examined == 0 and transient_failures > 0:
        final_status = "error"
    elif collected:
        final_status = "ok"
    elif examined == 0:
        final_status = "no_mineable_files"
    else:
        final_status = "no_guards"

    return {
        "status": final_status,
        "resolved_sha": resolved_sha,
        "parent_sha": parent_sha,
        "is_permissive": permissive,
        "files_examined": examined,
        "files_skipped": skipped,
        "guards": list(collected.values()),
    }


# ---------------------------------------------------------------------------
# Input archive loading & license caching
# ---------------------------------------------------------------------------


def _load_advisory_links(
    advisories_db: Path | None,
) -> dict[tuple[str, str], tuple[list[str], list[str]]]:
    """Map `(repo, sha)` -> `(sorted_ghsa_ids, sorted_cwes)` when `advisories.sqlite` exists."""
    if advisories_db is None or not advisories_db.is_file():
        return {}
    conn = sqlite3.connect(advisories_db)
    try:
        ghsas: dict[tuple[str, str], set[str]] = {}
        cwes: dict[tuple[str, str], set[str]] = {}
        rows = conn.execute(
            """
            SELECT fc.repo, fc.sha, a.ghsa_id, a.cwes
            FROM fix_commits AS fc
            LEFT JOIN advisories AS a ON a.ghsa_id = fc.ghsa_id
            ORDER BY fc.repo, fc.sha, fc.ghsa_id
            """
        ).fetchall()
        for repo, sha, ghsa_id, cwe_text in rows:
            key = (str(repo), str(sha))
            if ghsa_id:
                ghsas.setdefault(key, set()).add(str(ghsa_id))
            for cwe in _clean_cwes(cwe_text):
                cwes.setdefault(key, set()).add(cwe)
        all_keys = set(ghsas) | set(cwes)
        return {k: (sorted(ghsas.get(k, ())), sorted(cwes.get(k, ()))) for k in all_keys}
    finally:
        conn.close()


def _load_input_commits(
    patches_db: Path | None,
    advisories_db: Path | None,
) -> tuple[list[dict[str, Any]], dict[str, str | None]]:
    """Load candidate fix commits and any cached repo licences from local SQLite archives."""
    cached_licenses: dict[str, str | None] = {}
    commits: list[dict[str, Any]] = []

    if patches_db is not None and patches_db.is_file():
        conn = sqlite3.connect(patches_db)
        try:
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            if "repo_meta" in tables:
                for repo, lic in conn.execute("SELECT repo, license FROM repo_meta"):
                    cached_licenses[str(repo)] = _clean_spdx(lic)
            for repo, sha, lic, n_files, n_source, patch in conn.execute(
                """
                SELECT repo, sha, license, n_files, n_source_files, patch
                FROM patches
                WHERE status = 'ok'
                ORDER BY repo, sha
                """
            ):
                repo_s = str(repo)
                clean_lic = _clean_spdx(lic)
                if clean_lic is not None and repo_s not in cached_licenses:
                    cached_licenses[repo_s] = clean_lic
                commits.append(
                    {
                        "repo": repo_s,
                        "sha": str(sha),
                        "license": clean_lic,
                        "has_license_record": (lic is not None) or (repo_s in cached_licenses),
                        "n_files": n_files,
                        "n_source_files": n_source,
                        "patch": patch,
                    }
                )
        finally:
            conn.close()
        return commits, cached_licenses

    if advisories_db is not None and advisories_db.is_file():
        conn = sqlite3.connect(advisories_db)
        try:
            for (repo, sha) in conn.execute(
                "SELECT DISTINCT repo, sha FROM fix_commits ORDER BY repo, sha"
            ):
                commits.append(
                    {
                        "repo": str(repo),
                        "sha": str(sha),
                        "license": None,
                        "has_license_record": False,
                        "n_files": None,
                        "n_source_files": None,
                        "patch": None,
                    }
                )
        finally:
            conn.close()
        return commits, cached_licenses

    missing = patches_db or advisories_db or Path("cve/patches.sqlite")
    raise SystemExit(
        f"archive not found: {missing} (run collect_advisories.py / archive_patches.py first)"
    )


def _patch_clearly_has_no_mineable_files(item: dict[str, Any]) -> bool:
    """True only when archived metadata proves no file in the commit is mineable."""
    patch = item.get("patch")
    n_files = item.get("n_files")
    n_source = item.get("n_source_files")
    if n_files == 0:
        return True
    if not patch or len(patch) >= 400_000:
        return False
    blocks = _blocks(patch)
    if not blocks:
        return False
    # Only skip locally if every file in the commit appeared in `patch` (or `n_source == 0`
    # and no block matches our extra extractor extensions).
    if n_files is not None and len(blocks) < int(n_files) and n_source != 0:
        return False
    return not any(is_mineable_source(path) for path, _body in blocks)


def _resolve_repo_license(
    out_conn: sqlite3.Connection,
    fetcher: CommitFetcher,
    repo: str,
    item: dict[str, Any],
    archive_licenses: dict[str, str | None],
) -> str | None:
    """Resolve and cache a repository's SPDX licence in `repo_licenses`."""
    row = out_conn.execute(
        "SELECT license FROM repo_licenses WHERE repo = ?", [repo]
    ).fetchone()
    if row is not None:
        return _clean_spdx(row[0])

    if item.get("has_license_record"):
        lic = item["license"] if item["license"] is not None else archive_licenses.get(repo)
    elif repo in archive_licenses:
        lic = archive_licenses[repo]
    else:
        lic = _clean_spdx(fetcher.get_repo_license(repo))

    out_conn.execute(
        "INSERT OR REPLACE INTO repo_licenses (repo, license) VALUES (?, ?)",
        (repo, lic),
    )
    return lic


# ---------------------------------------------------------------------------
# Parquet export (`mined_predicates` schema)
# ---------------------------------------------------------------------------


def export_parquet(db_path: Path, out_path: Path) -> int:
    """Export `mined_guards` from `db_path` to a ZSTD Parquet file matching `mined_predicates`.

    Verifies ADR-7 licence compliance on every non-permissive row before writing.
    """
    src = sqlite3.connect(db_path)
    try:
        rows = src.execute(
            """
            SELECT
                predicate_id,
                repo_id,
                commit_sha,
                file_path,
                line_start,
                line_end,
                source_kind,
                language,
                raw_expression,
                normalized_expr,
                context_snippet,
                variable_names_json,
                mined_at,
                license
            FROM mined_guards
            ORDER BY predicate_id ASC
            """
        ).fetchall()
    finally:
        src.close()

    records: list[tuple[Any, ...]] = []
    for (
        pid,
        repo_id,
        commit_sha,
        file_path,
        line_start,
        line_end,
        source_kind,
        language,
        raw_expr,
        norm_expr,
        ctx_snippet,
        var_json,
        mined_at,
        lic,
    ) in rows:
        vars_list = json.loads(var_json) if var_json else []
        if not is_permissive_license(lic):
            if raw_expr is not None or ctx_snippet is not None:
                raise ValueError(f"ADR-7 violation on export: verbatim text in {pid}")
            if not norm_expr or not is_abstracted_shape(norm_expr):
                raise ValueError(f"ADR-7 violation on export: non-abstracted expr in {pid}")
            vars_list = sorted(vars_list)
        records.append(
            (
                pid,
                repo_id,
                commit_sha,
                file_path,
                line_start,
                line_end,
                source_kind,
                language,
                raw_expr,
                norm_expr,
                ctx_snippet,
                vars_list,
                mined_at,
            )
        )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_name(f"{out_path.name}.tmp")
    tmp_path.unlink(missing_ok=True)
    duck = duckdb.connect(":memory:")
    try:
        ddl = ", ".join(f"{name} {dtype}" for name, dtype in MINED_PREDICATES_COLUMNS)
        duck.execute(f"CREATE TABLE mined_predicates ({ddl})")
        if records:
            placeholders = ", ".join("?" for _ in MINED_PREDICATES_COLUMNS)
            duck.executemany(f"INSERT INTO mined_predicates VALUES ({placeholders})", records)
        cols = ", ".join(name for name, _ in MINED_PREDICATES_COLUMNS)
        duck.execute(
            f"COPY (SELECT {cols} FROM mined_predicates ORDER BY predicate_id ASC) "
            f"TO {quote_sql_str(tmp_path)} (FORMAT PARQUET, COMPRESSION ZSTD)"
        )
    finally:
        duck.close()
    tmp_path.replace(out_path)
    return len(records)


# ---------------------------------------------------------------------------
# End-to-end resumable runner
# ---------------------------------------------------------------------------


def _store_guard(
    conn: sqlite3.Connection,
    guard: MinedPredicate,
    *,
    repo: str,
    license_: str | None,
    is_permissive: bool,
    ghsa_ids: list[str],
    cwes: list[str],
    mined_at: str,
) -> None:
    safe = enforce_adr7(guard, is_permissive=is_permissive)
    existing = conn.execute(
        "SELECT ghsa_ids_json, cwes_json FROM mined_guards WHERE predicate_id = ?",
        [safe.predicate_id],
    ).fetchone()
    if existing is not None:
        ghsa_ids = sorted({*json.loads(existing[0] or "[]"), *ghsa_ids})
        cwes = sorted({*json.loads(existing[1] or "[]"), *cwes})
    conn.execute(
        """
        INSERT OR REPLACE INTO mined_guards (
            predicate_id, repo_id, repo, commit_sha, file_path, line_start, line_end,
            source_kind, language, license, is_permissive, raw_expression, normalized_expr,
            context_snippet, variable_names_json, ghsa_ids_json, cwes_json, mined_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            safe.predicate_id,
            safe.repo_id,
            repo,
            safe.commit_sha or "",
            safe.file_path,
            safe.line_start,
            safe.line_end,
            safe.source_kind,
            safe.language,
            license_,
            1 if is_permissive else 0,
            safe.raw_expression,
            safe.normalized_expr,
            safe.context_snippet,
            json.dumps(safe.variable_names, ensure_ascii=False),
            json.dumps(ghsa_ids, ensure_ascii=False),
            json.dumps(cwes, ensure_ascii=False),
            mined_at,
        ),
    )


def run(
    *,
    patches_db: Path | None,
    out_db: Path,
    advisories_db: Path | None = None,
    limit: int = 0,
    resume: bool = True,
    permissive_only: bool = False,
    skip_merges: bool = False,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    max_files_per_commit: int = MAX_FILES_PER_COMMIT,
    export_parquet_path: Path | None = None,
    fetcher: CommitFetcher | None = None,
    log=print,
) -> dict[str, Any]:
    """Mine newly added guards from archived fix commits into `out_db`."""
    resolved_patches = existing_or_legacy(patches_db) if patches_db is not None else None
    if advisories_db is not None:
        resolved_advisories: Path | None = existing_or_legacy(advisories_db)
    elif resolved_patches is not None:
        candidate = existing_or_legacy(resolved_patches.parent / "advisories.sqlite")
        resolved_advisories = candidate if candidate.is_file() else None
    else:
        resolved_advisories = None

    commits, archive_licenses = _load_input_commits(resolved_patches, resolved_advisories)
    advisory_links = _load_advisory_links(resolved_advisories)

    out_db.parent.mkdir(parents=True, exist_ok=True)
    out_conn = sqlite3.connect(out_db)
    out_conn.execute("PRAGMA journal_mode=WAL")
    out_conn.execute("PRAGMA synchronous=NORMAL")
    out_conn.executescript(SCHEMA)

    try:
        done_statuses: dict[tuple[str, str], str] = {}
        if resume:
            done_statuses = {
                (str(r), str(s)): str(st)
                for r, s, st in out_conn.execute("SELECT repo, sha, status FROM mined_commits")
            }

        pending: list[dict[str, Any]] = []
        skipped_resumed = 0
        for item in commits:
            key = (item["repo"], item["sha"])
            prev = done_statuses.get(key)
            if prev in TERMINAL_STATUSES or (permissive_only and prev == "skipped_license"):
                skipped_resumed += 1
                continue
            pending.append(item)

        if limit > 0:
            pending = pending[:limit]

        log(f"{len(pending):,} commits to mine ({skipped_resumed:,} already completed)")

        if fetcher is None and pending:
            token, source = resolve_token()
            log(f"token: {source}")
            fetcher = GitHubCommitFetcher(token, log=log)

        statuses: Counter[str] = Counter()
        files_examined = 0
        files_skipped = 0
        guards_extracted = 0
        guards_permissive = 0
        guards_stripped = 0
        started = time.time()

        for idx, item in enumerate(pending, 1):
            repo = item["repo"]
            sha = item["sha"]
            assert fetcher is not None
            try:
                lic = _resolve_repo_license(out_conn, fetcher, repo, item, archive_licenses)
            except BaseException:
                # Persist all previously completed commits before stopping on throttling/interrupt.
                out_conn.commit()
                raise
            permissive = is_permissive_license(lic)

            if permissive_only and not permissive:
                out_conn.execute(
                    """
                    INSERT OR REPLACE INTO mined_commits
                        (repo, sha, license, is_permissive, status,
                         files_examined, files_skipped, guards_found)
                    VALUES (?, ?, ?, 0, 'skipped_license', 0, 0, 0)
                    """,
                    (repo, sha, lic),
                )
                statuses["skipped_license"] += 1
                continue

            if _patch_clearly_has_no_mineable_files(item):
                out_conn.execute(
                    """
                    INSERT OR REPLACE INTO mined_commits
                        (repo, sha, license, is_permissive, status,
                         files_examined, files_skipped, guards_found)
                    VALUES (?, ?, ?, ?, 'no_mineable_files', 0, 0, 0)
                    """,
                    (repo, sha, lic, 1 if permissive else 0),
                )
                statuses["no_mineable_files"] += 1
                continue

            try:
                result = mine_commit(
                    fetcher,
                    repo=repo,
                    sha=sha,
                    license_=lic,
                    max_file_bytes=max_file_bytes,
                    max_files_per_commit=max_files_per_commit,
                    skip_merges=skip_merges,
                )
            except BaseException:
                # Persist all previously completed commits before stopping on throttling/interrupt.
                out_conn.commit()
                raise
            now_iso = datetime.now(UTC).replace(tzinfo=None).isoformat(sep=" ", timespec="seconds")
            ghsa_ids, cwes = advisory_links.get((repo, sha), ([], []))
            guards: list[MinedPredicate] = result["guards"]
            for guard in guards:
                _store_guard(
                    out_conn,
                    guard,
                    repo=repo,
                    license_=lic,
                    is_permissive=permissive,
                    ghsa_ids=ghsa_ids,
                    cwes=cwes,
                    mined_at=now_iso,
                )

            out_conn.execute(
                """
                INSERT OR REPLACE INTO mined_commits (
                    repo, sha, resolved_sha, parent_sha, license, is_permissive, status,
                    files_examined, files_skipped, guards_found, mined_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    repo,
                    sha,
                    result["resolved_sha"],
                    result["parent_sha"],
                    lic,
                    1 if permissive else 0,
                    result["status"],
                    result["files_examined"],
                    result["files_skipped"],
                    len(guards),
                    now_iso,
                ),
            )
            statuses[result["status"]] += 1
            files_examined += result["files_examined"]
            files_skipped += result["files_skipped"]
            guards_extracted += len(guards)
            if permissive:
                guards_permissive += len(guards)
            else:
                guards_stripped += len(guards)

            if idx % 25 == 0:
                out_conn.commit()
                rate = idx / max(time.time() - started, 1e-6)
                eta = (len(pending) - idx) / rate / 60 if rate else 0
                log(
                    f"  {idx:,}/{len(pending):,}  guards={guards_extracted:,}  "
                    f"{rate * 3600:,.0f} commits/h  eta {eta:,.0f} min"
                )

        out_conn.commit()

        total_guards = int(out_conn.execute("SELECT COUNT(*) FROM mined_guards").fetchone()[0])
        total_stripped = int(
            out_conn.execute(
                "SELECT COUNT(*) FROM mined_guards WHERE is_permissive = 0"
            ).fetchone()[0]
        )
        by_language = dict(
            out_conn.execute(
                "SELECT language, COUNT(*) FROM mined_guards GROUP BY language ORDER BY 2 DESC, 1"
            ).fetchall()
        )
        cwe_counts: Counter[str] = Counter()
        for (cwes_json,) in out_conn.execute("SELECT cwes_json FROM mined_guards"):
            for cwe in json.loads(cwes_json or "[]"):
                cwe_counts[cwe] += 1
        by_cwe = dict(sorted(cwe_counts.items(), key=lambda kv: (-kv[1], kv[0])))
    finally:
        out_conn.close()

    parquet_rows: int | None = None
    if export_parquet_path is not None:
        parquet_rows = export_parquet(out_db, export_parquet_path)

    return {
        "commits_processed": len(pending),
        "commits_skipped_resumed": skipped_resumed,
        "commit_statuses": dict(sorted(statuses.items())),
        "files_examined": files_examined,
        "files_skipped": files_skipped,
        "guards_extracted_this_run": guards_extracted,
        "guards_permissive_this_run": guards_permissive,
        "guards_stripped_this_run": guards_stripped,
        "total_guards_in_db": total_guards,
        "total_stripped_in_db": total_stripped,
        "by_language": by_language,
        "by_cwe": by_cwe,
        "parquet_path": str(export_parquet_path) if export_parquet_path else None,
        "parquet_rows": parquet_rows,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--patches-db",
        default="cve/patches.sqlite",
        help="Stage 2 SQLite archive (falls back to --advisories-db if absent).",
    )
    parser.add_argument(
        "--advisories-db",
        default=None,
        help="Stage 1 SQLite catalogue (default: sibling advisories.sqlite if present).",
    )
    parser.add_argument(
        "--out-db",
        default="cve/fix_guards.sqlite",
        help="Output SQLite database for mined guards and resumable commit state.",
    )
    parser.add_argument("--limit", type=int, default=0, help="Process at most N pending commits.")
    parser.add_argument(
        "--resume",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Skip commits already recorded with a terminal status (default: enabled).",
    )
    parser.add_argument(
        "--permissive-only",
        action="store_true",
        help="Skip repositories outside `PERMISSIVE_LICENSES` instead of storing ADR-7 shapes.",
    )
    parser.add_argument(
        "--skip-merges",
        action="store_true",
        help="Skip merge commits (more than one parent SHA).",
    )
    parser.add_argument(
        "--max-file-bytes",
        type=int,
        default=DEFAULT_MAX_FILE_BYTES,
        help=f"Skip whole files larger than N bytes (default: {DEFAULT_MAX_FILE_BYTES}).",
    )
    parser.add_argument(
        "--max-files-per-commit",
        type=int,
        default=MAX_FILES_PER_COMMIT,
        help=f"Skip commits touching more than N files (default: {MAX_FILES_PER_COMMIT}).",
    )
    parser.add_argument(
        "--export-parquet",
        default=None,
        help="Optional out-of-git Parquet output path matching `mined_predicates` schema.",
    )
    parser.add_argument(
        "--summary-out",
        default=None,
        help="Optional JSON path to write the run summary.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print the run summary as JSON to stdout.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    summary = run(
        patches_db=Path(args.patches_db) if args.patches_db else None,
        out_db=Path(args.out_db),
        advisories_db=Path(args.advisories_db) if args.advisories_db else None,
        limit=args.limit,
        resume=args.resume,
        permissive_only=args.permissive_only,
        skip_merges=args.skip_merges,
        max_file_bytes=args.max_file_bytes,
        max_files_per_commit=args.max_files_per_commit,
        export_parquet_path=Path(args.export_parquet) if args.export_parquet else None,
        log=(lambda msg: print(msg, file=sys.stderr)) if args.json else print,
    )
    if args.summary_out:
        out_path = Path(args.summary_out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        statuses = ", ".join(f"{k}: {v:,}" for k, v in summary["commit_statuses"].items()) or "none"
        print(
            f"processed={summary['commits_processed']:,}  "
            f"guards_added={summary['guards_extracted_this_run']:,} "
            f"(permissive={summary['guards_permissive_this_run']:,}, "
            f"stripped={summary['guards_stripped_this_run']:,})  "
            f"total_in_db={summary['total_guards_in_db']:,}  "
            f"statuses=[{statuses}]"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
