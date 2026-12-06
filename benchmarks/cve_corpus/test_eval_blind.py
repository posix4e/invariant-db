"""Tests for the blind evaluation: diff parsing, query selection, fixtures and the summary."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import archive_patches
import collect_advisories
from eval_blind import (
    MAX_HUNKS,
    build_fixtures,
    evaluate,
    is_hit,
    query_hunks,
    split_hunks,
    summarise,
)

PRIV = "auth.no_privilege_escalation"
TENANT = "auth.tenant_isolation"

HUNK = (
    "@@ -1,3 +1,4 @@\n"
    " def pay(user, amount):\n"
    "-    send(amount)\n"
    "+    if amount > user.balance: raise ValueError\n"
    "+    send(amount)\n"
    "     return True"
)


def _github_patch(*files: tuple[str, str]) -> str:
    """The form the archive stores: a `diff --git` line per file, no `---`/`+++` headers."""
    return "\n".join(f"diff --git a/{path} b/{path}\n{body}" for path, body in files)


def test_split_hunks_keeps_only_pre_fix_text() -> None:
    (hunk,) = split_hunks(_github_patch(("src/pay.py", HUNK)))
    assert hunk.path == "src/pay.py"
    assert hunk.pre == "def pay(user, amount):\n    send(amount)\n    return True"
    assert (hunk.removed, hunk.added) == (1, 2)


def test_split_hunks_reads_git_headers_and_dashed_content() -> None:
    """File headers are skipped; a removed line that starts with `--` is content."""
    patch = (
        "diff --git a/db/q.sql b/db/q.sql\n"
        "index 1111111..2222222 100644\n"
        "--- a/db/q.sql\n"
        "+++ b/db/q.sql\n"
        "@@ -1,2 +1,2 @@\n"
        " SELECT 1;\n"
        "--- drop the old table\n"
        "+++ keep the old table\n"
        "\\ No newline at end of file\n"
    )
    (hunk,) = split_hunks(patch)
    assert hunk.path == "db/q.sql"
    assert hunk.pre == "SELECT 1;\n-- drop the old table"
    assert (hunk.removed, hunk.added) == (1, 1)


def test_query_hunks_filters_before_counting() -> None:
    """Docs sorted ahead of the code must not use up the hunk budget."""
    docs = [("CHANGELOG.md", HUNK)] * (MAX_HUNKS + 1)
    hunks = query_hunks(_github_patch(*docs, ("src/pay.py", HUNK)))
    assert [h.path for h in hunks] == ["src/pay.py"]


def test_query_hunks_skips_tests_vendored_and_generated_code() -> None:
    patch = _github_patch(
        ("dist/app.min.js", HUNK),
        ("node_modules/lib/index.js", HUNK),
        ("src/pay.py", HUNK),
        ("tests/test_pay.py", HUNK),
        ("src/new_file.py", "@@ -0,0 +1,2 @@\n+x = 1\n+y = 2"),
    )
    assert [h.path for h in query_hunks(patch)] == ["src/pay.py"]


def test_query_hunks_is_capped() -> None:
    patch = _github_patch(*[(f"src/m{i}.py", HUNK) for i in range(MAX_HUNKS + 2)])
    assert len(query_hunks(patch)) == MAX_HUNKS


def _archive(tmp_path: Path, advisories, links, patches) -> Path:
    cat = sqlite3.connect(tmp_path / "advisories.sqlite")
    cat.executescript(collect_advisories.SCHEMA)
    cat.executemany("INSERT INTO advisories (ghsa_id, cwes, severity) VALUES (?,?,?)", advisories)
    cat.executemany("INSERT INTO fix_commits VALUES (?,?,?)", links)
    cat.commit()
    cat.close()
    db_path = tmp_path / "patches.sqlite"
    db = sqlite3.connect(db_path)
    db.executescript(archive_patches.SCHEMA)
    db.executemany("INSERT INTO patches (repo, sha, status, patch) VALUES (?,?,'ok',?)", patches)
    db.commit()
    db.close()
    return db_path


def test_build_fixtures_scores_each_commit_once(tmp_path: Path) -> None:
    other = HUNK.replace("pay", "refund")
    db = _archive(
        tmp_path,
        advisories=[
            ("GHSA-1", "CWE-89,CWE-863", "medium"),
            ("GHSA-2", "CWE-502,NVD-CWE-noinfo", "critical"),
            ("GHSA-3", "CWE-639", "low"),
            ("GHSA-4", "CWE-89", "high"),
        ],
        links=[
            ("o/r", "a1", "GHSA-1"),  # one commit, two advisories, three specific CWEs
            ("o/r", "a1", "GHSA-2"),
            ("o/r", "b2", "GHSA-2"),  # a second commit of GHSA-2: same group as a1
            ("o/r", "c3", "GHSA-3"),  # a back-port: the same pre-fix text as a1
            ("o/r", "d4", "GHSA-4"),  # touches only docs
        ],
        patches=[
            ("o/r", "a1", _github_patch(("src/pay.py", HUNK))),
            ("o/r", "b2", _github_patch(("src/refund.py", other))),
            ("o/r", "c3", _github_patch(("src/pay.py", HUNK))),
            ("o/r", "d4", _github_patch(("docs/security.md", HUNK))),
        ],
    )
    fixtures, stats = build_fixtures(db)
    assert stats == {"commits_archived": 4, "no_source_hunk": 1, "duplicate_query": 1}
    by_sha = {f["sha"]: f for f in fixtures}
    assert sorted(by_sha) == ["a1", "b2"]

    first = by_sha["a1"]
    assert first["ghsa_ids"] == ["GHSA-1", "GHSA-2", "GHSA-3"]
    assert first["cwes"] == ["CWE-502", "CWE-639", "CWE-863", "CWE-89"]
    assert first["cards"] == [PRIV, TENANT]
    assert first["severity"] == "critical"
    assert (first["query_lines"], first["removed_lines"]) == (3, 1)

    second = by_sha["b2"]
    assert second["cards"] == []  # CWE-502 has no card: uncovered, not a miss
    assert second["group"] == first["group"]


def _row(cards, ranks, *, confident, lines, cwes=(), removed=1) -> dict:
    return {
        "cards": list(cards),
        "ranks": dict(zip(cards, ranks, strict=True)),
        "cwes": list(cwes),
        "confident": confident,
        "query_lines": lines,
        "removed_lines": removed,
    }


def test_summarise_reports_recall_next_to_its_baselines() -> None:
    rows = [
        _row([PRIV], [1], confident=True, lines=5, cwes=["CWE-863"]),
        _row([PRIV], [3], confident=False, lines=30, cwes=["CWE-862", "CWE-89"]),
        _row([TENANT], [None], confident=True, lines=30, cwes=["CWE-639"]),
        _row([], [], confident=True, lines=100, cwes=["CWE-89"], removed=0),
        _row([], [], confident=False, lines=5, cwes=["CWE-502"]),
    ]
    s = summarise(rows, n_cards=20, stats={"commits_archived": 7, "no_source_hunk": 2})
    assert (s["fixtures"], s["covered_fixtures"], s["uncovered_fixtures"]) == (5, 3, 2)
    assert (s["recall@1"], s["recall@3"]) == (0.3333, 0.6667)
    # One card in twenty by chance; the single most common card is right for 2 of 3.
    assert (s["random_recall@1"], s["random_recall@3"]) == (0.05, 0.15)
    assert s["most_common_card_recall@1"] == 0.6667
    assert s["most_common_cards_recall@3"] == 1.0
    assert s["fp_rate_on_uncovered"] == 0.5
    assert s["context_only_fixtures"] == 1
    assert s["by_query_lines"]["1-9"]["n"] == 2
    assert s["by_query_lines"]["1-9"]["confident"] == 0.5
    assert s["by_query_lines"]["80+"]["uncovered_confident"] == 1.0
    assert s["by_query_lines"]["20-39"]["covered_recall@1"] == 0.0
    assert s["by_cwe"]["CWE-863"] == {"n": 1, "hit@1": 1, "hit@3": 1, "answered": 1}
    assert s["by_cwe"]["CWE-862"] == {"n": 1, "hit@1": 0, "hit@3": 1, "answered": 0}
    assert "CWE-89" not in s["by_cwe"]


def test_a_fixture_hits_when_any_expected_card_ranks() -> None:
    row = _row([PRIV, TENANT], [None, 2], confident=True, lines=10)
    assert not is_hit(row, 1)
    assert is_hit(row, 3)


def test_evaluate_scores_a_fixture_against_the_real_catalog() -> None:
    fixture = {
        "repo": "o/r",
        "sha": "a1",
        "ghsa_ids": ["GHSA-1"],
        "group": "GHSA-1",
        "cwes": ["CWE-863"],
        "cards": [PRIV],
        "query": (
            "def grant_role(caller, user, role):\n"
            "    # privilege escalation: caller may grant a role above their own\n"
            "    user.roles.add(role)\n"
        ),
        "query_lines": 3,
        "removed_lines": 1,
    }
    (row,) = evaluate([fixture])
    assert set(row["ranks"]) == {PRIV}
    assert row["top"] is not None
    assert 0.0 < row["top_score"] < 1.0
    assert row["n_matched"] >= 1
    assert row["confident"] == (row["top_score"] >= 0.5)
    assert is_hit(row, 5)


def test_split_hunks_preserves_paths_containing_space_b_slash() -> None:
    """Paths containing ' b/' must not be truncated by a greedy diff --git header match."""
    patch = _github_patch(("src/part a/sub b/pay.py", HUNK))
    (hunk,) = split_hunks(patch)
    assert hunk.path == "src/part a/sub b/pay.py"


def test_build_fixtures_backport_dedup_keeps_min_group_and_highest_severity(tmp_path: Path) -> None:
    """Back-port deduplication must recompute group (min) and severity (highest)."""
    db = _archive(
        tmp_path,
        advisories=[
            ("GHSA-9", "CWE-863", "low"),
            ("GHSA-1", "CWE-639", "critical"),
        ],
        links=[
            ("o/r", "a1", "GHSA-9"),
            ("o/r", "b2", "GHSA-1"),  # back-port with same pre-fix text, higher severity, smaller group
        ],
        patches=[
            ("o/r", "a1", _github_patch(("src/pay.py", HUNK))),
            ("o/r", "b2", _github_patch(("src/pay.py", HUNK))),
        ],
    )
    (fixture,), stats = build_fixtures(db)
    assert stats["duplicate_query"] == 1
    assert fixture["ghsa_ids"] == ["GHSA-1", "GHSA-9"]
    assert fixture["group"] == "GHSA-1"
    assert fixture["severity"] == "critical"
