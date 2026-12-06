"""Regression tests for the CVE corpus collectors.

Each test pins one of the parsing assumptions whose violation previously produced a
successful-looking run with wrong numbers (see `benchmarks/cve_corpus/REPORT.md`, "Bugs found").
"""

from __future__ import annotations

import json
from email.message import Message
from pathlib import Path

import pytest
from collect_advisories import (
    ADVISORY_LIST,
    COMMIT_RE,
    CWE_TO_CARD,
    _blob,
    _cwe_num,
    _next_link,
    classify,
    coverage,
    existing_or_legacy,
    fetch_all_advisories,
    write_db,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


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


def test_next_link_is_extracted() -> None:
    link = '<https://api.github.com/advisories?after=1>; rel="next", <https://x>; rel="last"'
    assert _next_link(link) == "https://api.github.com/advisories?after=1"
    assert _next_link(None) is None


class _Page:
    """What `urlopen` returns: headers as GitHub sends them (`Link`, capitalised) and a body."""

    def __init__(self, ghsa: str, next_url: str | None) -> None:
        self.headers = Message()
        if next_url:
            self.headers["Link"] = f'<{next_url}>; rel="next"'
        self._body = json.dumps([{"ghsa_id": ghsa}]).encode()

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def read(self) -> bytes:
        return self._body


def test_crawl_follows_a_capitalised_link_header(tmp_path: Path, monkeypatch) -> None:
    """Copying the headers into a plain dict loses `Link` and stops after the first page."""
    second = "https://api.github.com/advisories?after=1"
    pages = {ADVISORY_LIST: _Page("GHSA-1", second), second: _Page("GHSA-2", None)}
    monkeypatch.setattr(
        "collect_advisories.urllib.request.urlopen", lambda req, timeout=0: pages[req.full_url]
    )
    got = fetch_all_advisories(None, tmp_path / "a.jsonl", log=lambda *_: None)
    assert [a["ghsa_id"] for a in got] == ["GHSA-1", "GHSA-2"]
    assert len((tmp_path / "a.jsonl").read_text().splitlines()) == 2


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
        write_db(advisories, tmp_path / "a.sqlite")


def test_coverage_maps_cwes_to_cards() -> None:
    adv = _adv(
        references=["https://github.com/o/r/commit/abc1234"],
        cwes=["CWE-862", "CWE-79", "CWE-22", "CWE-23", "CWE-59", "CWE-400", "CWE-200", "CWE-20"],
    )
    cov = coverage([adv])
    assert cov["by_card"]["auth.no_privilege_escalation"] == 1
    assert cov["by_card"]["security.xss_output_encoding"] == 1
    assert cov["by_card"]["security.path_traversal_containment"] == 3
    assert cov["by_card"]["security.bounded_resource_allocation"] == 1
    assert cov["by_card"]["security.info_exposure_non_leakage"] == 1
    assert cov["by_card"]["security.strict_input_validation"] == 1


def test_every_mapped_card_exists_in_the_catalog() -> None:
    """A label naming a card that is not in the catalog can never be retrieved."""
    cards = REPO_ROOT / "data" / "canonical" / "canonical_invariants.jsonl"
    known = {json.loads(line)["invariant_id"] for line in cards.read_text().splitlines() if line}
    assert set(CWE_TO_CARD.values()) <= known
    assert set(CWE_TO_CARD).isdisjoint(set(coverage([])["cwe_to_pattern"]))


def test_existing_or_legacy_prefers_the_new_name(tmp_path: Path) -> None:
    new, legacy = tmp_path / "patches.sqlite", tmp_path / "patches.duckdb"
    assert existing_or_legacy(new) == new
    legacy.touch()
    assert existing_or_legacy(new) == legacy
    new.touch()
    assert existing_or_legacy(new) == new
