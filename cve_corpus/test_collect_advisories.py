"""Regression tests for the CVE corpus collectors.

Each test pins one of the parsing assumptions whose violation previously produced a
successful-looking run with wrong numbers (see `cve_corpus/REPORT.md`, "Bugs found").
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from collect_advisories import (  # noqa: E402
    COMMIT_RE,
    _blob,
    _cwe_num,
    _next_link,
    classify,
    coverage,
    write_db,
)


def _adv(description: str = "", references=None, cwes=None, cve_id="CVE-2020-1"):
    return {
        "ghsa_id": "GHSA-aaaa-bbbb-cccc",
        "cve_id": cve_id,
        "severity": "high",
        "summary": "x",
        "html_url": "https://github.com/advisories/GHSA-aaaa-bbbb-cccc",
        "description": description,
        "references": references or [],
        "cwes": cwes or [],
        "vulnerabilities": [{"package": {"ecosystem": "pip"}}],
    }


def test_references_may_be_plain_strings() -> None:
    """REST returns references as strings; reading .get("url") off them emptied every link."""
    adv = _adv(references=["https://github.com/o/r/commit/abc1234"])
    assert "abc1234" in _blob(adv)
    bucket, commits = classify(adv)
    assert bucket == "has_commit"
    assert commits == [("o/r", "abc1234")]


def test_references_may_be_objects() -> None:
    """The object shape must keep working if the payload ever changes back."""
    adv = _adv(references=[{"url": "https://github.com/o/r/commit/abc1234"}])
    assert classify(adv)[0] == "has_commit"


def test_commit_regex_requires_hex_sha() -> None:
    assert COMMIT_RE.search("https://github.com/o/r/commit/deadbeef")
    assert not COMMIT_RE.search("https://github.com/o/r/commit/not-a-sha")


def test_link_header_is_case_insensitive_and_follows_next() -> None:
    link = '<https://api.github.com/advisories?after=1>; rel="next", <https://x>; rel="last"'
    assert _next_link(link) == "https://api.github.com/advisories?after=1"
    assert _next_link(None) is None


def test_classify_buckets() -> None:
    assert classify(_adv(description="see https://github.com/o/r/pull/3"))[0] == "pr_only"
    assert classify(_adv(description="one line fix"))[0] == "small_no_link"
    assert classify(_adv(description="nothing here"))[0] == "no_link"


def test_cwe_sorts_numerically() -> None:
    assert _cwe_num("CWE-79") < _cwe_num("CWE-1004")


def test_write_db_refuses_a_degenerate_run(tmp_path: Path) -> None:
    """A parsing regression that classifies everything as linkless must fail loudly."""
    advisories = [_adv(description="no link", cve_id=f"CVE-2020-{i}") for i in range(100)]
    for i, adv in enumerate(advisories):
        adv["ghsa_id"] = f"GHSA-a{i:03d}"
    with pytest.raises(RuntimeError, match="fix-linked"):
        write_db(advisories, tmp_path / "a.duckdb")


def test_coverage_maps_cwes_to_cards() -> None:
    adv = _adv(references=["https://github.com/o/r/commit/abc1234"], cwes=["CWE-862"])
    cov = coverage([adv])
    assert cov["by_card"]["auth.no_privilege_escalation"] == 1
