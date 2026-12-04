"""Tests for the archive stage: rate limits, permanent failures, resuming, source counts."""

from __future__ import annotations

import io
import json
import sqlite3
import types
import urllib.error
from email.message import Message
from pathlib import Path

import pytest

import collect_advisories
from archive_patches import MAX_ATTEMPTS, GitHub, rate_limit_wait, run


def _http_error(code: int, body: bytes = b"", **headers: str) -> urllib.error.HTTPError:
    message = Message()
    for name, value in headers.items():
        message[name.replace("_", "-")] = value
    return urllib.error.HTTPError(
        "https://api.github.com/x", code, "err", message, io.BytesIO(body)
    )


class _Response:
    def __init__(self) -> None:
        self.headers: dict = {}

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def read(self) -> bytes:
        return b"{}"


def test_rate_limit_wait_tells_limits_from_refusals() -> None:
    now = 1_000.0
    assert rate_limit_wait(_http_error(403, retry_after="30"), b"", now) == 31
    primary = _http_error(403, x_ratelimit_remaining="0", x_ratelimit_reset="1100")
    assert rate_limit_wait(primary, b"", now) == 105
    secondary = _http_error(403, x_ratelimit_remaining="4000")
    assert rate_limit_wait(secondary, b"You have exceeded a secondary rate limit", now) == 60
    assert rate_limit_wait(_http_error(429), b"", now) == 60
    blocked = _http_error(403, x_ratelimit_remaining="4000")
    assert rate_limit_wait(blocked, b"Repository access blocked", now) is None
    assert rate_limit_wait(_http_error(404), b"", now) is None


def test_get_waits_out_a_secondary_limit_then_succeeds() -> None:
    """Quota remaining and a `retry-after`: wait and retry, do not report a failure."""
    replies = [_http_error(403, x_ratelimit_remaining="4000", retry_after="7"), _Response()]
    slept: list[float] = []

    def opener(_req, timeout=0):
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    gh = GitHub(None, log=lambda *_: None, sleep=slept.append, opener=opener)
    _headers, body = gh.get("/repos/o/r/commits/abc")
    assert body == b"{}"
    assert slept == [8]


def test_get_returns_a_real_refusal_without_retrying() -> None:
    slept: list[float] = []

    def opener(_req, timeout=0):
        raise _http_error(403, b"Repository access blocked", x_ratelimit_remaining="4000")

    gh = GitHub(None, log=lambda *_: None, sleep=slept.append, opener=opener)
    status, body = gh.get("/repos/o/r/commits/abc")
    assert (status.code, body, slept) == (403, b"", [])


def test_get_raises_when_the_limit_never_lifts() -> None:
    """A throttled run must stop, not record every remaining commit as failed."""
    slept: list[float] = []

    def opener(_req, timeout=0):
        raise _http_error(429, retry_after="1")

    gh = GitHub(None, log=lambda *_: None, sleep=slept.append, opener=opener)
    with pytest.raises(RuntimeError, match="giving up"):
        gh.get("/repos/o/r/commits/abc")
    assert len(slept) == MAX_ATTEMPTS


class _FakeGitHub(GitHub):
    def __init__(self, responses: dict) -> None:
        super().__init__(None, log=lambda *_: None)
        self.responses = responses
        self.seen: list[str] = []

    def get(self, path: str, raw: bool = False):
        self.seen.append(path)
        value = self.responses[path]
        if isinstance(value, int):
            return types.SimpleNamespace(code=value), b""
        return {}, json.dumps(value).encode()


def _commit(*files: str) -> dict:
    return {
        "commit": {"message": "Fix the check\n\nbody", "author": {"date": "2024-01-01T00:00:00Z"}},
        "files": [
            {"filename": name, "additions": 2, "deletions": 1, "patch": "@@ -1 +1,2 @@\n-a\n+b\n+c"}
            for name in files
        ],
    }


def _catalog(tmp_path: Path, *commits: tuple[str, str]) -> Path:
    path = tmp_path / "advisories.sqlite"
    conn = sqlite3.connect(path)
    conn.executescript(collect_advisories.SCHEMA)
    for repo, sha in commits:
        conn.execute("INSERT INTO fix_commits VALUES (?,?,?)", (repo, sha, f"GHSA-{sha}"))
    conn.commit()
    conn.close()
    return path


def test_run_stores_statuses_and_retries_transient_errors(tmp_path: Path) -> None:
    _catalog(tmp_path, ("o/mit", "aaa"), ("o/mit", "bbb"), ("o/mit", "ccc"), ("o/gpl", "ddd"))
    db = tmp_path / "patches.sqlite"
    gh = _FakeGitHub(
        {
            "/repos/o/mit": {"license": {"spdx_id": "MIT"}},
            "/repos/o/gpl": {"license": {"spdx_id": "GPL-3.0"}},
            "/repos/o/mit/commits/aaa": _commit(
                "src/app.py", "node_modules/x/index.js", "README.md"
            ),
            "/repos/o/mit/commits/bbb": 403,
            "/repos/o/mit/commits/ccc": 404,
            "/repos/o/gpl/commits/ddd": _commit("lib/core.go"),
        }
    )
    assert run(db, log=lambda *_: None, gh=gh) == {"ok": 2, "forbidden": 1, "not_found": 1}

    conn = sqlite3.connect(db)
    rows = dict(conn.execute("SELECT sha, status FROM patches").fetchall())
    assert rows == {"aaa": "ok", "bbb": "forbidden", "ccc": "not_found", "ddd": "ok"}
    n_files, n_source, subject = conn.execute(
        "SELECT n_files, n_source_files, subject FROM patches WHERE sha = 'aaa'"
    ).fetchone()
    assert (n_files, n_source, subject) == (3, 1, "Fix the check")
    # The file index is kept for permissive repositories only; diffs are stored for all.
    assert conn.execute("SELECT repo, file_path FROM touched_sources").fetchall() == [
        ("o/mit", "src/app.py")
    ]
    assert conn.execute("SELECT patch FROM patches WHERE sha = 'ddd'").fetchone()[0]

    # A row an earlier run left as `error` is fetched again; permanent answers are not.
    conn.execute("UPDATE patches SET status = 'error', patch = NULL WHERE sha = 'ddd'")
    conn.commit()
    conn.close()
    gh.seen.clear()
    assert run(db, log=lambda *_: None, gh=gh) == {"ok": 1}
    assert gh.seen == ["/repos/o/gpl/commits/ddd"]
