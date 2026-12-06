"""Tests for Stage 5 CVE fix-diff guard mining (`mine_fix_guards.py`)."""

from __future__ import annotations

import base64
import io
import json
import sqlite3
import urllib.error
from email.message import Message
from pathlib import Path
from typing import Any

import archive_patches
import collect_advisories
import duckdb
import pytest
from mine_fix_guards import (
    MINED_PREDICATES_COLUMNS,
    GitHubCommitFetcher,
    diff_added_line_ranges,
    enforce_adr7,
    export_parquet,
    is_mineable_source,
    main,
    mine_commit,
    patch_added_line_ranges,
    run,
)

from invariant_miner.models import MinedPredicate
from invariant_miner.normalizer import is_abstracted_shape


def _http_error(code: int, body: bytes = b"", **headers: str) -> urllib.error.HTTPError:
    msg = Message()
    for name, value in headers.items():
        msg[name.replace("_", "-")] = value
    return urllib.error.HTTPError("https://api.github.com/x", code, "err", msg, io.BytesIO(body))


class _FakeHTTPResponse:
    def __init__(self, body: bytes, content_type: str = "application/json") -> None:
        self._body = body
        self.headers = Message()
        self.headers["content-type"] = content_type

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def read(self) -> bytes:
        return self._body


class _FakeFetcher:
    """In-memory `CommitFetcher` test double recording every requested resource."""

    def __init__(
        self,
        *,
        licenses: dict[str, str | None] | None = None,
        commits: dict[tuple[str, str], tuple[int, dict[str, Any] | None]] | None = None,
        files: dict[tuple[str, str, str], tuple[int, bytes | None]] | None = None,
        fail_on_commit: tuple[str, str] | None = None,
        fail_on_license: str | None = None,
    ) -> None:
        self.licenses = dict(licenses or {})
        self.commits = dict(commits or {})
        self.files = dict(files or {})
        self.fail_on_commit = fail_on_commit
        self.fail_on_license = fail_on_license
        self.license_calls: list[str] = []
        self.commit_calls: list[tuple[str, str]] = []
        self.file_calls: list[tuple[str, str, str]] = []

    def get_repo_license(self, repo: str) -> str | None:
        self.license_calls.append(repo)
        if self.fail_on_license == repo:
            raise RuntimeError("rate limit persisted")
        return self.licenses.get(repo)

    def get_commit(self, repo: str, sha: str) -> tuple[int, dict[str, Any] | None]:
        self.commit_calls.append((repo, sha))
        if self.fail_on_commit == (repo, sha):
            raise RuntimeError("rate limit persisted")
        return self.commits.get((repo, sha), (404, None))

    def get_file(self, repo: str, path: str, ref: str) -> tuple[int, bytes | None]:
        self.file_calls.append((repo, path, ref))
        return self.files.get((repo, path, ref), (404, None))


def _make_advisories_db(
    path: Path,
    rows: list[tuple[str, str, str, str]],
) -> Path:
    """Create a minimal `advisories.sqlite` with `(repo, sha, ghsa_id, cwes)` entries."""
    conn = sqlite3.connect(path)
    conn.executescript(collect_advisories.SCHEMA)
    for repo, sha, ghsa_id, cwes in rows:
        conn.execute(
            "INSERT OR IGNORE INTO advisories VALUES (?,?,?,?,?,?,?,?,?,?)",
            (ghsa_id, "CVE-2025-0001", "high", "summary", "https://example", cwes, "pip", "has_commit", 1, 10),
        )
        conn.execute("INSERT OR IGNORE INTO fix_commits VALUES (?,?,?)", (repo, sha, ghsa_id))
    conn.commit()
    conn.close()
    return path


def _make_patches_db(
    path: Path,
    rows: list[tuple[str, str, str, str | None, int | None, int | None, str | None]],
    repo_meta: dict[str, str | None] | None = None,
) -> Path:
    """Create a minimal `patches.sqlite`."""
    conn = sqlite3.connect(path)
    conn.executescript(archive_patches.SCHEMA)
    for repo, lic in (repo_meta or {}).items():
        conn.execute(
            "INSERT INTO repo_meta (repo, license, primary_lang, stars, archived, default_branch) "
            "VALUES (?,?,?,?,?,?)",
            (repo, lic, "Python", 100, 0, "main"),
        )
    for repo, sha, status, lic, n_files, n_source, patch in rows:
        conn.execute(
            "INSERT INTO patches (repo, sha, status, license, n_files, n_source_files, patch) "
            "VALUES (?,?,?,?,?,?,?)",
            (repo, sha, status, lic, n_files, n_source, patch),
        )
    conn.commit()
    conn.close()
    return path


OLD_PY = (
    "def withdraw(account_balance: int, withdraw_amount: int, daily_limit: int) -> int:\n"
    "    if withdraw_amount <= 0:\n"
    "        raise ValueError('bad amount')\n"
    "    return account_balance - withdraw_amount\n"
)

NEW_PY = (
    "def withdraw(account_balance: int, withdraw_amount: int, daily_limit: int) -> int:\n"
    "    if withdraw_amount <= 0:\n"
    "        raise ValueError('bad amount')\n"
    "    if withdraw_amount > account_balance:\n"
    "        raise ValueError('insufficient funds')\n"
    "    assert withdraw_amount <= daily_limit\n"
    "    return account_balance - withdraw_amount\n"
)

PY_PATCH = (
    "@@ -1,4 +1,7 @@ def withdraw(account_balance, withdraw_amount, daily_limit):\n"
    " def withdraw(account_balance: int, withdraw_amount: int, daily_limit: int) -> int:\n"
    "     if withdraw_amount <= 0:\n"
    "         raise ValueError('bad amount')\n"
    "+    if withdraw_amount > account_balance:\n"
    "+        raise ValueError('insufficient funds')\n"
    "+    assert withdraw_amount <= daily_limit\n"
    "     return account_balance - withdraw_amount\n"
)


# ---------------------------------------------------------------------------
# Path filtering and patch range parsing
# ---------------------------------------------------------------------------


def test_is_mineable_source_filters_tests_vendored_generated_and_unsupported() -> None:
    assert is_mineable_source("src/auth/check.py")
    assert is_mineable_source("pkg/ledger/transfer.go")
    assert is_mineable_source("contracts/Vault.sol")
    assert is_mineable_source("src/storage/wal.zig")
    assert is_mineable_source("db/migrations/001.sql")

    # Unit tests, vendored deps, generated files, docs, and unsupported languages are rejected.
    assert not is_mineable_source("tests/test_auth.py")
    assert not is_mineable_source("src/auth/check_test.go")
    assert not is_mineable_source("src/auth/check.spec.ts")
    assert not is_mineable_source("vendor/github.com/foo/bar.go")
    assert not is_mineable_source("node_modules/pkg/index.js")
    assert not is_mineable_source("pkg/api/service.pb.go")
    assert not is_mineable_source("dist/bundle.min.js")
    assert not is_mineable_source("README.md")
    assert not is_mineable_source("app/controllers/users.rb")
    assert not is_mineable_source("src/index.php")
    assert not is_mineable_source("")


def test_patch_added_line_ranges_handles_github_patches_and_dashes() -> None:
    assert patch_added_line_ranges(PY_PATCH) == [(4, 6)]

    # Removed lines starting with `--` / `---` and added lines starting with `+++` inside a hunk.
    tricky = (
        "--- a/src/a.py\n"
        "+++ b/src/a.py\n"
        "@@ -10,4 +10,5 @@\n"
        " ctx1\n"
        "---removed_dashes\n"
        "+++added_pluses\n"
        "+second_added\n"
        " ctx2\n"
        "@@ -30,2 +31,1 @@\n"
        " ctx3\n"
        "-only_removed\n"
    )
    assert patch_added_line_ranges(tricky) == [(11, 12)]

    # Pure fallback via difflib agrees with unified patch ranges.
    assert diff_added_line_ranges(OLD_PY, NEW_PY) == [(4, 6)]


# ---------------------------------------------------------------------------
# Whole-file guard extraction, filtering, and edge-case commits
# ---------------------------------------------------------------------------


def test_mine_commit_extracts_only_new_guards_and_filters_non_mineable_files() -> None:
    sha = "a" * 40
    parent = "b" * 40
    fetcher = _FakeFetcher(
        commits={
            ("org/wallet", sha[:10]): (
                200,
                {
                    "sha": sha,
                    "parents": [{"sha": parent}],
                    "files": [
                        {
                            "filename": "src/wallet.py",
                            "status": "modified",
                            "additions": 3,
                            "deletions": 0,
                            "patch": PY_PATCH,
                        },
                        {
                            "filename": "tests/test_wallet.py",
                            "status": "modified",
                            "additions": 5,
                            "patch": "@@ -1,1 +1,2 @@\n+assert x > y\n",
                        },
                        {
                            "filename": "vendor/dep/lib.py",
                            "status": "modified",
                            "additions": 2,
                            "patch": "@@ -1,1 +1,2 @@\n+assert z > 0\n",
                        },
                        {
                            "filename": "src/new_file.py",
                            "status": "added",
                            "additions": 5,
                            "patch": "@@ -0,0 +1,2 @@\n+assert a > b\n",
                        },
                        {
                            "filename": "src/deleted.py",
                            "status": "removed",
                            "additions": 0,
                            "deletions": 5,
                        },
                    ],
                },
            )
        },
        files={
            ("org/wallet", "src/wallet.py", parent): (200, OLD_PY.encode()),
            ("org/wallet", "src/wallet.py", sha): (200, NEW_PY.encode()),
        },
    )

    res = mine_commit(fetcher, repo="org/wallet", sha=sha[:10], license_="MIT")
    assert res["status"] == "ok"
    assert res["resolved_sha"] == sha
    assert res["parent_sha"] == parent
    assert res["is_permissive"] is True
    assert res["files_examined"] == 1
    # Only the modified authored non-test source file triggered content fetches.
    assert fetcher.file_calls == [
        ("org/wallet", "src/wallet.py", parent),
        ("org/wallet", "src/wallet.py", sha),
    ]

    guards = res["guards"]
    assert len(guards) == 2
    assert all(g.source_kind == "bugfix_diff" for g in guards)
    assert all(g.repo_id == "gh:org/wallet" for g in guards)
    assert all(g.commit_sha == sha for g in guards)
    assert all(g.language == "Python" for g in guards)
    norms = {g.normalized_expr for g in guards}
    # Pre-existing `withdraw_amount <= 0` guard is NOT emitted.
    assert "not (withdraw_amount > account_balance)" in norms
    assert "withdraw_amount <= daily_limit" in norms
    assert all(g.raw_expression is not None and g.context_snippet is not None for g in guards)


def test_mine_commit_handles_renamed_and_patchless_modified_files() -> None:
    sha = "1" * 40
    parent = "2" * 40
    fetcher = _FakeFetcher(
        commits={
            ("org/repo", sha): (
                200,
                {
                    "sha": sha,
                    "parents": [{"sha": parent}],
                    "files": [
                        {
                            "filename": "src/ledger_v2.py",
                            "previous_filename": "src/ledger_v1.py",
                            "status": "renamed",
                            "changes": 3,
                            "additions": 3,
                            # Omit `patch` to exercise `diff_added_line_ranges` fallback.
                        }
                    ],
                },
            )
        },
        files={
            ("org/repo", "src/ledger_v1.py", parent): (200, OLD_PY.encode()),
            ("org/repo", "src/ledger_v2.py", sha): (200, NEW_PY.encode()),
        },
    )
    res = mine_commit(fetcher, repo="org/repo", sha=sha, license_="Apache-2.0")
    assert res["status"] == "ok"
    assert len(res["guards"]) == 2
    assert fetcher.file_calls == [
        ("org/repo", "src/ledger_v1.py", parent),
        ("org/repo", "src/ledger_v2.py", sha),
    ]


def test_mine_commit_handles_empty_and_parentless_commits() -> None:
    root_sha = "c" * 40
    empty_sha = "d" * 40
    parent_sha = "e" * 40
    fetcher = _FakeFetcher(
        commits={
            ("org/repo", root_sha): (
                200,
                {"sha": root_sha, "parents": [], "files": [{"filename": "src/a.py", "status": "added"}]},
            ),
            ("org/repo", empty_sha): (
                200,
                {"sha": empty_sha, "parents": [{"sha": parent_sha}], "files": []},
            ),
        }
    )

    root_res = mine_commit(fetcher, repo="org/repo", sha=root_sha, license_="MIT")
    assert root_res["status"] == "no_parent"
    assert root_res["guards"] == []

    empty_res = mine_commit(fetcher, repo="org/repo", sha=empty_sha, license_="MIT")
    assert empty_res["status"] == "no_mineable_files"
    assert empty_res["guards"] == []
    assert fetcher.file_calls == []


def test_mine_commit_skip_merges_and_too_many_files() -> None:
    sha = "f" * 40
    fetcher = _FakeFetcher(
        commits={
            ("org/repo", sha): (
                200,
                {
                    "sha": sha,
                    "parents": [{"sha": "1" * 40}, {"sha": "2" * 40}],
                    "files": [{"filename": f"src/f{i}.py", "status": "modified"} for i in range(5)],
                },
            )
        }
    )
    assert mine_commit(fetcher, repo="org/repo", sha=sha, license_="MIT", skip_merges=True)["status"] == "no_parent"
    assert (
        mine_commit(fetcher, repo="org/repo", sha=sha, license_="MIT", max_files_per_commit=3)["status"]
        == "too_many_files"
    )
    assert fetcher.file_calls == []


# ---------------------------------------------------------------------------
# Strict ADR-7 non-permissive stripping
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("lic", ["GPL-3.0", "AGPL-3.0", "LGPL-2.1", "NOASSERTION", None, ""])
def test_adr7_non_permissive_stripping_leaves_zero_verbatim_text(
    tmp_path: Path, lic: str | None
) -> None:
    sha = "9" * 40
    parent = "8" * 40
    secret_old = (
        "def authorize_tenant(session_tenant_id: str, target_secret_owner: str, secret_quota: int):\n"
        "    return True\n"
    )
    secret_new = (
        "def authorize_tenant(session_tenant_id: str, target_secret_owner: str, secret_quota: int):\n"
        "    if session_tenant_id != target_secret_owner:\n"
        "        raise PermissionError('proprietary tenant mismatch message')\n"
        "    assert secret_quota >= 1\n"
        "    return True\n"
    )
    patch = (
        "@@ -1,2 +1,5 @@\n"
        " def authorize_tenant(session_tenant_id: str, target_secret_owner: str, secret_quota: int):\n"
        "+    if session_tenant_id != target_secret_owner:\n"
        "+        raise PermissionError('proprietary tenant mismatch message')\n"
        "+    assert secret_quota >= 1\n"
        "     return True\n"
    )

    patches_db = _make_patches_db(
        tmp_path / "patches.sqlite",
        [("corp/privateish", sha, "ok", lic, 1, 1, f"diff --git a/src/auth.py b/src/auth.py\n{patch}")],
        repo_meta={"corp/privateish": lic},
    )
    _make_advisories_db(
        tmp_path / "advisories.sqlite",
        [("corp/privateish", sha, "GHSA-xxxx-yyyy-zzzz", "CWE-639,CWE-863")],
    )
    fetcher = _FakeFetcher(
        commits={
            ("corp/privateish", sha): (
                200,
                {
                    "sha": sha,
                    "parents": [{"sha": parent}],
                    "files": [
                        {"filename": "src/auth.py", "status": "modified", "additions": 3, "patch": patch}
                    ],
                },
            )
        },
        files={
            ("corp/privateish", "src/auth.py", parent): (200, secret_old.encode()),
            ("corp/privateish", "src/auth.py", sha): (200, secret_new.encode()),
        },
    )

    out_db = tmp_path / "fix_guards.sqlite"
    parquet_path = tmp_path / "mined_predicates.parquet"
    summary = run(
        patches_db=patches_db,
        out_db=out_db,
        export_parquet_path=parquet_path,
        fetcher=fetcher,
        log=lambda *_: None,
    )
    assert summary["guards_extracted_this_run"] == 2
    assert summary["guards_permissive_this_run"] == 0
    assert summary["guards_stripped_this_run"] == 2
    assert summary["parquet_rows"] == 2

    # Verify SQLite rows directly: zero verbatim expressions or upstream identifiers in expr.
    conn = sqlite3.connect(out_db)
    db_rows = conn.execute(
        "SELECT is_permissive, raw_expression, normalized_expr, context_snippet, "
        "variable_names_json, cwes_json FROM mined_guards"
    ).fetchall()
    conn.close()
    assert len(db_rows) == 2
    for is_perm, raw, norm, ctx, var_json, cwes_json in db_rows:
        assert is_perm == 0
        assert raw is None
        assert ctx is None
        assert norm is not None
        assert is_abstracted_shape(norm), f"leaked identifier in {norm!r}"
        assert "session_tenant_id" not in norm
        assert "target_secret_owner" not in norm
        assert "secret_quota" not in norm
        assert "proprietary" not in norm
        vars_list = json.loads(var_json)
        assert vars_list == sorted(vars_list)
        assert json.loads(cwes_json) == ["CWE-639", "CWE-863"]

    # Verify raw SQLite database bytes contain no literal error string from the source file.
    assert b"proprietary tenant mismatch message" not in out_db.read_bytes()

    # Verify exported Parquet schema matches `mined_predicates` and preserves ADR-7 stripping.
    duck = duckdb.connect(":memory:")
    try:
        desc = duck.execute(f"DESCRIBE SELECT * FROM '{parquet_path}'").fetchall()
        assert [(row[0], row[1]) for row in desc] == list(MINED_PREDICATES_COLUMNS)
        pq_rows = duck.execute(
            f"SELECT raw_expression, normalized_expr, context_snippet, variable_names "
            f"FROM '{parquet_path}'"
        ).fetchall()
        assert len(pq_rows) == 2
        for raw, norm, ctx, vars_list in pq_rows:
            assert raw is None
            assert ctx is None
            assert is_abstracted_shape(norm)
            assert vars_list == sorted(vars_list)
    finally:
        duck.close()


def test_enforce_adr7_strips_unstripped_predicate_and_export_rejects_tampered_row(
    tmp_path: Path,
) -> None:
    pred = MinedPredicate(
        predicate_id="p1",
        repo_id="gh:corp/gpl",
        commit_sha="a" * 40,
        file_path="src/x.py",
        line_start=5,
        line_end=5,
        source_kind="bugfix_diff",
        language="Python",
        raw_expression="assert zeta_val <= alpha_cap",
        normalized_expr="zeta_val <= alpha_cap",
        context_snippet="assert zeta_val <= alpha_cap",
        variable_names=["zeta", "val", "alpha", "cap"],
    )
    stripped = enforce_adr7(pred, is_permissive=False)
    assert stripped.raw_expression is None
    assert stripped.context_snippet is None
    assert stripped.normalized_expr == "v1 <= v2"
    assert is_abstracted_shape(stripped.normalized_expr)
    assert stripped.variable_names == ["alpha", "cap", "val", "zeta"]

    # Tampered row bypassing SQLite CHECK (e.g. non-abstracted normalized_expr) fails export.
    bad_db = tmp_path / "bad.sqlite"
    conn = sqlite3.connect(bad_db)
    conn.execute(
        "CREATE TABLE mined_guards (predicate_id VARCHAR, repo_id VARCHAR, commit_sha VARCHAR, "
        "file_path VARCHAR, line_start INT, line_end INT, source_kind VARCHAR, language VARCHAR, "
        "raw_expression VARCHAR, normalized_expr VARCHAR, context_snippet VARCHAR, "
        "variable_names_json VARCHAR, mined_at VARCHAR, license VARCHAR)"
    )
    conn.execute(
        "INSERT INTO mined_guards VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            "p1",
            "gh:corp/gpl",
            "a" * 40,
            "src/x.py",
            1,
            1,
            "bugfix_diff",
            "Python",
            None,
            "leaked_ident > 0",
            None,
            "[]",
            "2026-12-05 00:00:00",
            "GPL-3.0",
        ),
    )
    conn.commit()
    conn.close()
    with pytest.raises(ValueError, match="ADR-7 violation"):
        export_parquet(bad_db, tmp_path / "out.parquet")


# ---------------------------------------------------------------------------
# Resumability, `--limit`, `--permissive-only`, advisories-only fallback, throttling
# ---------------------------------------------------------------------------


def test_run_resumes_retries_errors_and_honors_limit_and_permissive_only(tmp_path: Path) -> None:
    s1, s2, s3, s4 = "1" * 40, "2" * 40, "3" * 40, "4" * 40
    p0 = "0" * 40
    patches_db = _make_patches_db(
        tmp_path / "patches.sqlite",
        [
            ("o/mit", s1, "ok", "MIT", 1, 1, None),
            ("o/gpl", s2, "ok", "GPL-3.0", 1, 1, None),
            ("o/docs", s3, "ok", "MIT", 1, 0, "diff --git a/README.md b/README.md\n@@ -1 +1 @@\n-a\n+b\n"),
            ("o/err", s4, "ok", "MIT", 1, 1, None),
        ],
        repo_meta={"o/mit": "MIT", "o/gpl": "GPL-3.0", "o/docs": "MIT", "o/err": "MIT"},
    )
    good_commit = {
        "sha": s1,
        "parents": [{"sha": p0}],
        "files": [{"filename": "src/w.py", "status": "modified", "additions": 3, "patch": PY_PATCH}],
    }
    gpl_commit = {
        "sha": s2,
        "parents": [{"sha": p0}],
        "files": [{"filename": "src/w.py", "status": "modified", "additions": 3, "patch": PY_PATCH}],
    }
    fetcher = _FakeFetcher(
        commits={
            ("o/mit", s1): (200, good_commit),
            ("o/gpl", s2): (200, gpl_commit),
            ("o/err", s4): (502, None),  # transient error -> retried on resume
        },
        files={
            ("o/mit", "src/w.py", p0): (200, OLD_PY.encode()),
            ("o/mit", "src/w.py", s1): (200, NEW_PY.encode()),
            ("o/gpl", "src/w.py", p0): (200, OLD_PY.encode()),
            ("o/gpl", "src/w.py", s2): (200, NEW_PY.encode()),
        },
    )
    out_db = tmp_path / "guards.sqlite"

    # Run 1: `--permissive-only` skips GPL without fetching its commit; docs skipped locally; err recorded.
    r1 = run(
        patches_db=patches_db,
        out_db=out_db,
        permissive_only=True,
        fetcher=fetcher,
        log=lambda *_: None,
    )
    assert r1["commit_statuses"] == {
        "error": 1,
        "no_mineable_files": 1,
        "ok": 1,
        "skipped_license": 1,
    }
    assert r1["guards_extracted_this_run"] == 2
    assert ("o/docs", s3) not in fetcher.commit_calls
    assert ("o/gpl", s2) not in fetcher.commit_calls

    # Run 2: resume WITHOUT `--permissive-only` and `--limit 1` picks up `o/err` (sorted first).
    fetcher.commit_calls.clear()
    fetcher.commits[("o/err", s4)] = (404, None)
    r2 = run(
        patches_db=patches_db,
        out_db=out_db,
        limit=1,
        resume=True,
        permissive_only=False,
        fetcher=fetcher,
        log=lambda *_: None,
    )
    assert r2["commits_skipped_resumed"] == 2  # o/docs and o/mit stay skipped
    assert r2["commits_processed"] == 1
    assert fetcher.commit_calls == [("o/err", s4)]
    assert r2["commit_statuses"] == {"not_found": 1}

    # Run 3: resume picks up previously `skipped_license` GPL commit and strips it under ADR-7.
    fetcher.commit_calls.clear()
    r3 = run(
        patches_db=patches_db,
        out_db=out_db,
        resume=True,
        permissive_only=False,
        fetcher=fetcher,
        log=lambda *_: None,
    )
    assert fetcher.commit_calls == [("o/gpl", s2)]
    assert r3["guards_stripped_this_run"] == 2
    assert r3["total_guards_in_db"] == 4
    assert r3["total_stripped_in_db"] == 2

    # Run 4: fully complete; resume does zero API work.
    fetcher.commit_calls.clear()
    r4 = run(patches_db=patches_db, out_db=out_db, resume=True, fetcher=fetcher, log=lambda *_: None)
    assert r4["commits_processed"] == 0
    assert fetcher.commit_calls == []


def test_run_merges_advisory_and_cwe_links_across_backport_commits(tmp_path: Path) -> None:
    s1, s2, p0 = "1" * 40, "2" * 40, "0" * 40
    patches_db = _make_patches_db(
        tmp_path / "patches.sqlite",
        [("o/mit", s1, "ok", "MIT", 1, 1, None), ("o/mit", s2, "ok", "MIT", 1, 1, None)],
        repo_meta={"o/mit": "MIT"},
    )
    _make_advisories_db(
        tmp_path / "advisories.sqlite",
        [("o/mit", s1, "GHSA-aaaa", "CWE-863"), ("o/mit", s2, "GHSA-bbbb", "CWE-639")],
    )
    fetcher = _FakeFetcher(
        commits={
            ("o/mit", s1): (
                200,
                {
                    "sha": s1,
                    "parents": [{"sha": p0}],
                    "files": [
                        {"filename": "src/w.py", "status": "modified", "additions": 3, "patch": PY_PATCH}
                    ],
                },
            ),
            ("o/mit", s2): (
                200,
                {
                    "sha": s2,
                    "parents": [{"sha": p0}],
                    "files": [
                        {"filename": "src/w.py", "status": "modified", "additions": 3, "patch": PY_PATCH}
                    ],
                },
            ),
        },
        files={
            ("o/mit", "src/w.py", p0): (200, OLD_PY.encode()),
            ("o/mit", "src/w.py", s1): (200, NEW_PY.encode()),
            ("o/mit", "src/w.py", s2): (200, NEW_PY.encode()),
        },
    )
    out_db = tmp_path / "guards.sqlite"
    summary = run(patches_db=patches_db, out_db=out_db, fetcher=fetcher, log=lambda *_: None)
    # Both commits emit the same 2 predicate_ids -> deduplicated to 2 rows with merged labels.
    assert summary["guards_extracted_this_run"] == 4
    assert summary["total_guards_in_db"] == 2
    conn = sqlite3.connect(out_db)
    rows = conn.execute("SELECT ghsa_ids_json, cwes_json FROM mined_guards").fetchall()
    conn.close()
    assert all(json.loads(g) == ["GHSA-aaaa", "GHSA-bbbb"] for g, _ in rows)
    assert all(json.loads(c) == ["CWE-639", "CWE-863"] for _, c in rows)


@pytest.mark.parametrize("fail_at", ["commit", "license"])
def test_run_persists_completed_commits_before_reraising_rate_limit_failure(
    tmp_path: Path, fail_at: str
) -> None:
    s1, s2 = "a" * 40, "b" * 40
    p0 = "0" * 40
    adv_db = _make_advisories_db(
        tmp_path / "advisories.sqlite",
        [("o/a", s1, "GHSA-1", "CWE-863"), ("o/b", s2, "GHSA-2", "CWE-639")],
    )
    fetcher = _FakeFetcher(
        licenses={"o/a": "MIT", "o/b": "MIT"},
        commits={
            ("o/a", s1): (
                200,
                {
                    "sha": s1,
                    "parents": [{"sha": p0}],
                    "files": [
                        {"filename": "src/w.py", "status": "modified", "additions": 3, "patch": PY_PATCH}
                    ],
                },
            )
        },
        files={
            ("o/a", "src/w.py", p0): (200, OLD_PY.encode()),
            ("o/a", "src/w.py", s1): (200, NEW_PY.encode()),
        },
        fail_on_commit=("o/b", s2) if fail_at == "commit" else None,
        fail_on_license="o/b" if fail_at == "license" else None,
    )
    out_db = tmp_path / "guards.sqlite"
    with pytest.raises(RuntimeError, match="rate limit persisted"):
        run(
            patches_db=tmp_path / "missing_patches.sqlite",
            advisories_db=adv_db,
            out_db=out_db,
            fetcher=fetcher,
            log=lambda *_: None,
        )

    # First commit's guards & terminal status were persisted; second commit was NOT marked failed.
    conn = sqlite3.connect(out_db)
    rows = conn.execute("SELECT repo, status, guards_found FROM mined_commits").fetchall()
    guard_count = conn.execute("SELECT COUNT(*) FROM mined_guards").fetchone()[0]
    cached_repos = [r[0] for r in conn.execute("SELECT repo FROM repo_licenses ORDER BY repo")]
    conn.close()
    assert rows == [("o/a", "ok", 2)]
    assert guard_count == 2
    assert cached_repos == (["o/a"] if fail_at == "license" else ["o/a", "o/b"])


# ---------------------------------------------------------------------------
# HTTP secondary 403 / 429 rate-limit backoff & base64 contents fallback
# ---------------------------------------------------------------------------


def test_github_fetcher_waits_out_secondary_403_and_decodes_raw_and_base64() -> None:
    encoded = base64.b64encode(b"assert x <= y\n").decode()
    replies: list[Any] = [
        _http_error(403, b"You have exceeded a secondary rate limit", x_ratelimit_remaining="4000"),
        _FakeHTTPResponse(b'{"license": {"spdx_id": "MIT"}}'),
        _http_error(403, b"", retry_after="9", x_ratelimit_remaining="3999"),
        _FakeHTTPResponse(b"def f(): pass\n", content_type="application/vnd.github.raw+json"),
        _http_error(429, b"", retry_after="4"),
        _FakeHTTPResponse(
            json.dumps({"encoding": "base64", "content": encoded}).encode(),
            content_type="application/json; charset=utf-8",
        ),
    ]
    slept: list[float] = []
    seen_urls: list[str] = []

    def opener(req, timeout=0):
        seen_urls.append(req.full_url)
        item = replies.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    gh = GitHubCommitFetcher("tok", log=lambda *_: None, sleep=slept.append, opener=opener)
    assert gh.get_repo_license("o/r") == "MIT"
    assert gh.get_file("o/r", "src/my file.py", "abc123") == (200, b"def f(): pass\n")
    assert gh.get_file("o/r", "src/b.py", "abc123") == (200, b"assert x <= y\n")
    assert slept == [60, 10, 5]
    assert any("src/my%20file.py?ref=abc123" in u for u in seen_urls)


def test_github_fetcher_distinguishes_permanent_403_and_raises_on_persistent_429() -> None:
    slept: list[float] = []

    def blocked(_req, timeout=0):
        raise _http_error(403, b"Repository access blocked", x_ratelimit_remaining="4500")

    gh_blocked = GitHubCommitFetcher(None, log=lambda *_: None, sleep=slept.append, opener=blocked)
    assert gh_blocked.get_commit("o/r", "abc") == (403, None)
    assert slept == []

    def always_429(_req, timeout=0):
        raise _http_error(429, b"", retry_after="2")

    gh_throttled = GitHubCommitFetcher(
        None, log=lambda *_: None, sleep=slept.append, opener=always_429
    )
    with pytest.raises(RuntimeError, match="giving up"):
        gh_throttled.get_file("o/r", "src/a.py", "abc")
    assert len(slept) == archive_patches.MAX_ATTEMPTS


def test_github_fetcher_retries_transient_timeout_then_succeeds() -> None:
    slept: list[float] = []
    replies: list[Any] = [
        urllib.error.URLError(TimeoutError("handshake timed out")),
        _FakeHTTPResponse(b'{"license": {"spdx_id": "Apache-2.0"}}'),
    ]

    def opener(_req, timeout=0):
        item = replies.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    gh = GitHubCommitFetcher(None, log=lambda *_: None, sleep=slept.append, opener=opener)
    assert gh.get_repo_license("o/r") == "Apache-2.0"
    assert slept == [5]


def test_cli_missing_archive_exits_with_helpful_message(tmp_path: Path) -> None:
    with pytest.raises(SystemExit, match="archive not found"):
        main(["--patches-db", str(tmp_path / "nope.sqlite"), "--out-db", str(tmp_path / "out.sqlite")])
