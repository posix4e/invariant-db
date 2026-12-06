"""Tests for agent-in-the-loop cluster review (dump_clusters_for_review & apply_cluster_labels)."""

import json
from pathlib import Path

import httpx
import pytest

from invariant_miner.cli import main as cli_main
from invariant_miner.cluster_labeler import (
    label_clusters_batch,
    validate_and_normalize_entry,
    validate_batch_entries,
)
from invariant_miner.cluster_review import (
    apply_cluster_labels,
    dump_clusters_for_review,
    sample_clusters_for_audit,
)
from invariant_miner.db import init_db

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_dump_and_apply_cluster_labels_with_noise_exclusion(tmp_path: Path) -> None:
    """`dump_clusters_for_review` and `apply_cluster_labels` update labels and filter Noise."""
    conn = init_db(":memory:")
    try:
        conn.execute(
            """
            INSERT INTO repos (repo_id, url, primary_lang, license)
            VALUES ('r1', 'https://github.com/example/r1', 'Solidity', 'MIT');

            INSERT INTO mined_predicates (
                predicate_id, repo_id, file_path, line_start, line_end,
                source_kind, language, raw_expression, variable_names
            )
            VALUES
                ('p1', 'r1', 'Vault.sol', 10, 10, 'runtime_guard', 'Solidity', 'require(balance >= amt)', ['balance', 'amt']),
                ('p2', 'r1', 'Test.t.sol', 5, 5, 'property_test', 'Solidity', 'fc.assert(true)', ['fc', 'assert']);

            INSERT INTO invariant_clusters (
                cluster_id, algorithm, label, structural_hint, domain_hints, member_count
            )
            VALUES
                ('c-signal', 'hdbscan', 'Auto label', 'Bounded', ['general'], 10),
                ('c-unmapped', 'hdbscan', 'Auto unmapped', 'Bounded', ['general'], 6),
                ('c-noise', 'hdbscan', 'Auto noise', 'Bounded', ['general'], 15);

            INSERT INTO cluster_memberships (cluster_id, predicate_id, confidence)
            VALUES
                ('c-signal', 'p1', 0.95),
                ('c-noise', 'p2', 0.90);

            INSERT INTO canonical_invariants (
                invariant_id, name, structural_pattern, domains, summary
            )
            VALUES (
                'ledger.non_negative_balances', 'Non-Negative', 'NonNegative', ['ledger'], 'Balances >= 0'
            );

            INSERT INTO invariant_cluster_links (invariant_id, cluster_id, support_notes)
            VALUES ('ledger.non_negative_balances', 'c-noise', 'stale auto-link');
            """
        )

        dump_path = tmp_path / "dump.json"
        cnt = dump_clusters_for_review(conn, dump_path)
        assert cnt == 3
        dumped = json.loads(dump_path.read_text(encoding="utf-8"))
        assert dumped[0]["cluster_id"] == "c-noise"  # sorted by member_count DESC
        sig_entry = next(d for d in dumped if d["cluster_id"] == "c-signal")
        assert sig_entry["samples"] == ["require(balance >= amt)"]

        labels_path = tmp_path / "labels.json"
        labels_path.write_text(
            json.dumps(
                [
                    {
                        "cluster_id": "c-signal",
                        "label": "Sufficient balance guard",
                        "summary": "Prevents overdrafts.",
                        "structural_hint": "NonNegative",
                        "domain_hints": ["ledger"],
                        "canonical_invariant_id": "ledger.non_negative_balances",
                        "rationale": "Every sample requires balance >= amount before a debit.",
                        "is_noise": False,
                    },
                    {
                        "cluster_id": "c-unmapped",
                        "label": "New arithmetic range guard",
                        "summary": "Bounds integer shift width.",
                        "structural_hint": "Bounded",
                        "domain_hints": ["arithmetic"],
                        "canonical_invariant_id": None,
                        "is_noise": False,
                    },
                    {
                        "cluster_id": "c-noise",
                        "label": "Noise: test harness",
                        "summary": "Boilerplate test wrapper.",
                        "structural_hint": "Noise",
                        "domain_hints": ["noise"],
                        "canonical_invariant_id": None,
                        "is_noise": True,
                    },
                ]
            ),
            encoding="utf-8",
        )

        stats = apply_cluster_labels(conn, labels_path)
        assert stats == {"updated": 3, "noise_tagged": 1, "linked": 1, "unmapped_signal": 1}

        # Noise cluster must be unlinked AND excluded from v_agent_unmapped_clusters
        unmapped = conn.execute(
            "SELECT cluster_id, label FROM v_agent_unmapped_clusters"
        ).fetchall()
        assert unmapped == [("c-unmapped", "New arithmetic range guard")]

        linked = conn.execute(
            "SELECT invariant_id, cluster_id FROM invariant_cluster_links"
        ).fetchall()
        assert linked == [("ledger.non_negative_balances", "c-signal")]
    finally:
        conn.close()


def test_apply_cluster_labels_rejects_invalid_files(tmp_path: Path) -> None:
    """Unknown ids, bad patterns and unexplained links are rejected before anything changes."""
    import pytest

    from invariant_miner.db import init_db

    conn = init_db(":memory:")
    try:
        conn.execute(
            "INSERT INTO canonical_invariants (invariant_id, name, structural_pattern, summary) "
            "VALUES ('ledger.non_negative_balances', 'NonNeg', 'NonNegative', 's')"
        )
        conn.execute(
            "INSERT INTO invariant_clusters (cluster_id, algorithm, label, structural_hint) "
            "VALUES ('c1', 'hdbscan', 'old label', 'Bounded'), ('c2', 'hdbscan', 'old2', 'Bounded')"
        )
        bad = [
            {"cluster_id": "c1", "label": "x", "structural_hint": "NotAPattern"},
            {"cluster_id": "c-ghost", "label": "x", "structural_hint": "Bounded"},
            {
                "cluster_id": "c2",
                "label": "x",
                "structural_hint": "Bounded",
                "canonical_invariant_id": "does.not.exist",
            },
            {
                "cluster_id": "c2",
                "label": "",
                "structural_hint": "NonNegative",
                "canonical_invariant_id": "ledger.non_negative_balances",
            },
        ]
        path = tmp_path / "bad.json"
        path.write_text(json.dumps(bad), encoding="utf-8")
        with pytest.raises(ValueError) as err:
            apply_cluster_labels(conn, path)
        message = str(err.value)
        for needle in (
            "NotAPattern",
            "c-ghost: no such cluster",
            "does.not.exist",
            "listed more than once",
            "empty label",
            "needs a rationale",
        ):
            assert needle in message
        # nothing was changed
        assert conn.execute("SELECT label FROM invariant_clusters ORDER BY 1").fetchall() == [
            ("old label",),
            ("old2",),
        ]

        partial = tmp_path / "partial.json"
        partial.write_text(
            json.dumps([{"cluster_id": "c1", "label": "ok", "structural_hint": "Bounded"}]),
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match="c2: cluster has no entry"):
            apply_cluster_labels(conn, partial, require_full_coverage=True)

        (tmp_path / "junk.json").write_text('"just a string"', encoding="utf-8")
        with pytest.raises(ValueError):
            apply_cluster_labels(conn, tmp_path / "junk.json")
    finally:
        conn.close()


def _seed_stratified_db():
    conn = init_db(":memory:")
    conn.execute(
        "INSERT INTO repos (repo_id, url, primary_lang, license) "
        "VALUES ('r1', 'https://github.com/example/r1', 'Rust', 'MIT')"
    )
    conn.execute(
        """
        INSERT INTO canonical_invariants (
            invariant_id, name, structural_pattern, domains, summary
        )
        VALUES
            ('ledger.non_negative_balances', 'Non-Negative', 'NonNegative',
             ['ledger'], 'Balances remain >= 0'),
            ('consensus.monotonic_term', 'Monotonic Term', 'Monotonic',
             ['consensus'], 'Terms never decrease')
        """
    )
    specs = [
        ("Bounded", [6, 8, 10, 12, 20, 30, 60, 180]),
        ("NonNegative", [7, 11, 25, 80]),
        ("Monotonic", [9, 18, 55]),
        ("Referential", [5, 16]),
        ("Noise", [12, 35, 90]),
    ]
    idx = 0
    for hint, sizes in specs:
        for size in sizes:
            idx += 1
            cid = f"c-{hint.lower()}-{idx:02d}"
            conn.execute(
                """
                INSERT INTO invariant_clusters (
                    cluster_id, algorithm, label, structural_hint, domain_hints, member_count
                )
                VALUES (?, 'leiden', ?, ?, ['general'], ?)
                """,
                [cid, f"Unreviewed: {cid}", hint, size],
            )
            for s in range(3):
                pid = f"p-{idx:02d}-{s}"
                conn.execute(
                    """
                    INSERT INTO mined_predicates (
                        predicate_id, repo_id, file_path, source_kind, language,
                        raw_expression, normalized_expr, variable_names
                    )
                    VALUES (?, 'r1', 'src/lib.rs', 'runtime_guard', 'Rust', ?, ?, ['x', 'limit'])
                    """,
                    [pid, f"x_{idx}_{s} <= limit", f"x_{idx}_{s} <= limit"],
                )
                conn.execute("INSERT INTO cluster_memberships VALUES (?, ?, 0.9)", [cid, pid])
    return conn


def test_sample_clusters_for_audit_is_deterministic_and_stratified(tmp_path: Path) -> None:
    """`sample_clusters_for_audit` stratifies deterministically across hints and size buckets."""
    conn = _seed_stratified_db()
    try:
        out1 = tmp_path / "audit1.json"
        out2 = tmp_path / "audit2.json"
        s1 = sample_clusters_for_audit(conn, out1, sample_size=12, seed=42)
        s2 = sample_clusters_for_audit(conn, out2, sample_size=12, seed=42)
        assert s1["actual_sample_size"] == 12
        assert s1["population_size"] == 17  # 3 Noise clusters excluded by default
        assert s1["by_structural_hint"] == s2["by_structural_hint"]
        assert out1.read_bytes() == out2.read_bytes()

        doc = json.loads(out1.read_text(encoding="utf-8"))
        assert all(c["current_structural_hint"] != "Noise" for c in doc["clusters"])
        # All 12 non-empty (hint, size_bucket) strata get >= 1 sample when sample_size == 12.
        assert all(info["sampled"] >= 1 for info in doc["strata"].values())
        assert set(doc["by_structural_hint"]) == {
            "Bounded",
            "Monotonic",
            "NonNegative",
            "Referential",
        }

        # When sample_size < number of (hint, bucket) strata, cover all 4 distinct hints first.
        out_small = tmp_path / "audit_small.json"
        s_small = sample_clusters_for_audit(conn, out_small, sample_size=4, seed=42)
        assert s_small["actual_sample_size"] == 4
        assert all(info["sampled"] == 1 for info in s_small["by_structural_hint"].values())

        # Different seed keeps identical stratum allocations while remaining valid.
        out_alt = tmp_path / "audit_alt.json"
        s_alt = sample_clusters_for_audit(conn, out_alt, sample_size=12, seed=99)
        assert s_alt["by_structural_hint"] == s1["by_structural_hint"]
        assert s_alt["by_size_bucket"] == s1["by_size_bucket"]

        # include_noise=True brings Noise into population; oversize caps cleanly at 20.
        out_all = tmp_path / "audit_all.json"
        s_all = sample_clusters_for_audit(
            conn, out_all, sample_size=200, seed=42, include_noise=True
        )
        assert s_all["population_size"] == 20
        assert s_all["actual_sample_size"] == 20
        assert "Noise" in s_all["by_structural_hint"]
    finally:
        conn.close()


def test_label_clusters_dry_run_deterministic_without_api_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`--dry-run` emits deterministic OpenAI/Anthropic JSONL with zero API key or HTTP calls."""
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    conn = _seed_stratified_db()
    try:
        audit_path = tmp_path / "audit.json"
        sample_clusters_for_audit(conn, audit_path, sample_size=5, seed=42)
        audit_doc = json.loads(audit_path.read_text(encoding="utf-8"))
        first_cid = audit_doc["clusters"][0]["cluster_id"]

        req_a = tmp_path / "openai_a.jsonl"
        req_b = tmp_path / "openai_b.jsonl"
        rep_a = label_clusters_batch(
            conn,
            out_path=req_a,
            input_path=audit_path,
            provider="openai",
            batch_size=2,
            dry_run=True,
        )
        label_clusters_batch(
            conn,
            out_path=req_b,
            input_path=audit_path,
            provider="openai",
            batch_size=2,
            dry_run=True,
        )
        assert rep_a["status"] == "dry_run"
        assert rep_a["batches"] == 3
        assert rep_a["pending_clusters"] == 5
        assert req_a.read_bytes() == req_b.read_bytes()

        rows = [json.loads(line) for line in req_a.read_text(encoding="utf-8").splitlines()]
        assert [len(r["cluster_ids"]) for r in rows] == [2, 2, 1]
        assert rows[0]["url"] == "/v1/chat/completions"
        assert rows[0]["body"]["response_format"] == {"type": "json_object"}
        assert "ledger.non_negative_balances" in rows[0]["body"]["messages"][1]["content"]

        # Anthropic dialect + existing labels resume filter in dry-run mode.
        existing = tmp_path / "existing.json"
        existing.write_text(
            json.dumps(
                [
                    {
                        "cluster_id": first_cid,
                        "is_noise": False,
                        "label": "Already reviewed",
                        "summary": "Reviewed earlier.",
                        "structural_hint": "Bounded",
                        "domain_hints": ["general"],
                        "canonical_invariant_id": None,
                        "rationale": "Unlinked.",
                        "supporting_samples": 0,
                        "reviewed_samples": 3,
                    }
                ]
            ),
            encoding="utf-8",
        )
        anth_path = tmp_path / "anthropic.jsonl"
        rep_anth = label_clusters_batch(
            conn,
            out_path=anth_path,
            input_path=audit_path,
            existing_labels_path=existing,
            provider="anthropic",
            batch_size=2,
            dry_run=True,
        )
        assert rep_anth["skipped_existing"] == 1
        assert rep_anth["pending_clusters"] == 4
        assert rep_anth["batches"] == 2
        anth_rows = [json.loads(ln) for ln in anth_path.read_text(encoding="utf-8").splitlines()]
        assert anth_rows[0]["url"] == "/v1/messages"
        assert "system" in anth_rows[0]["body"]
        assert all(first_cid not in r["cluster_ids"] for r in anth_rows)
    finally:
        conn.close()


def _make_valid_entry(cid: str, *, mode: str = "open", samples: int = 3) -> dict[str, object]:
    if mode == "noise":
        return {
            "cluster_id": cid,
            "is_noise": True,
            "label": "Noise: unrelated boilerplate checks",
            "summary": "Mixed assertions sharing no single invariant.",
            "structural_hint": None,
            "domain_hints": ["noise"],
            "canonical_invariant_id": None,
            "rationale": "Noise: fewer than two-thirds share a theme.",
            "supporting_samples": 0,
            "reviewed_samples": samples,
        }
    if mode == "linked":
        return {
            "cluster_id": cid,
            "is_noise": False,
            "label": "Non-negative account balance check",
            "summary": "Every check asserts a balance stays >= 0.",
            "structural_hint": "NonNegative",
            "domain_hints": ["ledger"],
            "canonical_invariant_id": "ledger.non_negative_balances",
            "rationale": "All 3 of 3 samples assert non-negative balances before debit.",
            "supporting_samples": samples,
            "reviewed_samples": samples,
        }
    return {
        "cluster_id": cid,
        "is_noise": False,
        "label": "Upper bound check against limit",
        "summary": "Compares a variable against an upper limit.",
        "structural_hint": "Bounded",
        "domain_hints": ["allocation"],
        "canonical_invariant_id": None,
        "rationale": "Generic bound check; no exact canonical invariant.",
        "supporting_samples": 0,
        "reviewed_samples": samples,
    }


def test_label_clusters_openai_anthropic_retry_and_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mocked OpenAI/Anthropic runs handle 429 retries, `--resume`, and apply cleanly."""
    conn = init_db(":memory:")
    try:
        conn.execute(
            """
            INSERT INTO repos (repo_id, url, license) VALUES ('r1', 'https://example.com/r1', 'MIT');
            INSERT INTO canonical_invariants (
                invariant_id, name, structural_pattern, domains, summary
            )
            VALUES (
                'ledger.non_negative_balances', 'Non-Negative', 'NonNegative',
                ['ledger'], 'Balances >= 0'
            );
            INSERT INTO invariant_clusters (
                cluster_id, algorithm, label, structural_hint, domain_hints, member_count
            )
            VALUES
                ('c1', 'leiden', 'auto1', 'Bounded', ['general'], 30),
                ('c2', 'leiden', 'auto2', 'Bounded', ['general'], 20),
                ('c3', 'leiden', 'auto3', 'Bounded', ['general'], 10);
            INSERT INTO mined_predicates (
                predicate_id, repo_id, file_path, source_kind, language, raw_expression
            )
            VALUES
                ('p1a', 'r1', 'a.rs', 'runtime_guard', 'Rust', 'bal >= amt'),
                ('p1b', 'r1', 'a.rs', 'runtime_guard', 'Rust', 'bal >= 0'),
                ('p2a', 'r1', 'b.rs', 'runtime_guard', 'Rust', 'x <= limit'),
                ('p2b', 'r1', 'b.rs', 'runtime_guard', 'Rust', 'y <= limit'),
                ('p3a', 'r1', 'c.rs', 'runtime_guard', 'Rust', 'ok == true'),
                ('p3b', 'r1', 'c.rs', 'runtime_guard', 'Rust', 'flag != false');
            INSERT INTO cluster_memberships VALUES
                ('c1', 'p1a', 0.9), ('c1', 'p1b', 0.9),
                ('c2', 'p2a', 0.9), ('c2', 'p2b', 0.9),
                ('c3', 'p3a', 0.9), ('c3', 'p3b', 0.9);
            """
        )

        # OpenAI run: 429 on first attempt of batch 1 (recovers on retry), 500 on batch 2.
        seen_batches: list[list[str]] = []
        state = {"attempts": 0, "fail_c3": True}

        def openai_handler(request: httpx.Request) -> httpx.Response:
            assert request.url.path.endswith("/chat/completions")
            assert request.headers["authorization"] == "Bearer test-oai-key"
            body = json.loads(request.content.decode("utf-8"))
            user_data = json.loads(body["messages"][1]["content"])
            cids = [c["cluster_id"] for c in user_data["clusters"]]
            state["attempts"] += 1
            if cids == ["c1", "c2"] and state["attempts"] == 1:
                return httpx.Response(429, json={"error": "rate_limit"})
            if cids == ["c3"] and state["fail_c3"]:
                return httpx.Response(500, json={"error": "persistent outage"})
            seen_batches.append(cids)
            modes = {"c1": "linked", "c2": "open", "c3": "noise"}
            payload = {"clusters": [_make_valid_entry(c, mode=modes[c], samples=2) for c in cids]}
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": f"```json\n{json.dumps(payload)}\n```"}}]},
            )

        out_labels = tmp_path / "labels.json"
        with httpx.Client(transport=httpx.MockTransport(openai_handler)) as client:
            partial = label_clusters_batch(
                conn,
                out_path=out_labels,
                provider="openai",
                api_key="test-oai-key",
                batch_size=2,
                max_retries=1,
                retry_backoff=0.0,
                client=client,
            )
            assert partial["status"] == "partial_error"
            assert partial["batches_succeeded"] == 1
            assert partial["batches_failed"] == 1
            assert partial["saved_clusters"] == 2
            assert state["attempts"] == 4  # 2 for c1/c2 (429->200), 2 for c3 (500->500)

            # Resume sends only ['c3'] and merges all 3 entries cleanly.
            state["fail_c3"] = False
            resumed = label_clusters_batch(
                conn,
                out_path=out_labels,
                provider="openai",
                api_key="test-oai-key",
                batch_size=2,
                max_retries=0,
                retry_backoff=0.0,
                resume=True,
                client=client,
            )
            assert resumed["status"] == "ok"
            assert resumed["skipped_existing"] == 2
            assert resumed["labeled_new"] == 1
            assert resumed["saved_clusters"] == 3
            assert resumed["outcome"] == {"linked": 1, "noise": 1, "open": 1}

        assert seen_batches == [["c1", "c2"], ["c3"]]

        # Idempotent resume with all clusters present needs zero API key and zero HTTP calls.
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        noop = label_clusters_batch(conn, out_path=out_labels, provider="openai", resume=True)
        assert noop["status"] == "ok"
        assert noop["skipped_existing"] == 3
        assert noop["labeled_new"] == 0

        # Produced cluster_labels.json applies cleanly with require_full_coverage=True.
        stats = apply_cluster_labels(conn, out_labels, require_full_coverage=True)
        assert stats == {"updated": 3, "noise_tagged": 1, "linked": 1, "unmapped_signal": 1}

        # Anthropic-compatible endpoint headers and response parsing.
        def anthropic_handler(request: httpx.Request) -> httpx.Response:
            assert request.url.path.endswith("/messages")
            assert request.headers["x-api-key"] == "test-anth-key"
            assert request.headers["anthropic-version"] == "2023-06-01"
            body = json.loads(request.content.decode("utf-8"))
            user_data = json.loads(body["messages"][0]["content"])
            cids = [c["cluster_id"] for c in user_data["clusters"]]
            payload = {"clusters": [_make_valid_entry(c, mode="open", samples=2) for c in cids]}
            return httpx.Response(
                200,
                json={"content": [{"type": "text", "text": json.dumps(payload)}]},
            )

        anth_out = tmp_path / "anth_labels.json"
        with httpx.Client(transport=httpx.MockTransport(anthropic_handler)) as client:
            rep = label_clusters_batch(
                conn,
                out_path=anth_out,
                provider="anthropic",
                base_url="https://proxy.example.com/v1",
                api_key="test-anth-key",
                batch_size=10,
                client=client,
            )
        assert rep["status"] == "ok"
        assert rep["saved_clusters"] == 3
    finally:
        conn.close()


def test_label_clusters_strict_schema_validation_and_missing_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Invalid noise tags, missing link rationales, weak support, and missing keys are rejected."""
    known = {"ledger.non_negative_balances"}
    cluster = {"cluster_id": "c1", "samples": ["a >= 0", "b >= 0", "c >= 0", "d >= 0", "e >= 0"]}

    bad_cases = [
        # Noise linked to canonical
        {**_make_valid_entry("c1", mode="noise", samples=5), "canonical_invariant_id": "ledger.non_negative_balances"},
        # Noise with non-Noise structural_hint
        {**_make_valid_entry("c1", mode="noise", samples=5), "structural_hint": "Bounded"},
        # Noise with non-noise domain_hints
        {**_make_valid_entry("c1", mode="noise", samples=5), "domain_hints": ["ledger"]},
        # Unknown structural_hint
        {**_make_valid_entry("c1", mode="open", samples=5), "structural_hint": "Bogus"},
        # Link without rationale
        {**_make_valid_entry("c1", mode="linked", samples=5), "rationale": "   "},
        # Link below 0.60 threshold (2/5 = 0.40)
        {**_make_valid_entry("c1", mode="linked", samples=5), "supporting_samples": 2},
        # Supporting exceeds reviewed
        {**_make_valid_entry("c1", mode="linked", samples=5), "supporting_samples": 6},
        # Bool passed for int count
        {**_make_valid_entry("c1", mode="linked", samples=5), "supporting_samples": True},
        # Mismatched reviewed_samples denominator
        {**_make_valid_entry("c1", mode="open", samples=5), "reviewed_samples": 15},
        # Label > 120 chars
        {**_make_valid_entry("c1", mode="open", samples=5), "label": "x" * 121},
    ]
    for case in bad_cases:
        norm, errs = validate_and_normalize_entry(
            case, expected_cluster=cluster, known_invariants=known, link_threshold=0.6
        )
        assert norm is None and errs, f"expected rejection for {case}"

    # Batch validator flags missing and unexpected cluster IDs.
    _norm, batch_errs = validate_batch_entries(
        [_make_valid_entry("c-extra", mode="open", samples=5)],
        batch_clusters=[cluster],
        known_invariants=known,
    )
    assert any("unexpected cluster_id" in e for e in batch_errs)
    assert any("missing from batch response" in e for e in batch_errs)

    # Missing API key in live mode reports the env var name clearly.
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    conn = _seed_stratified_db()
    try:
        with pytest.raises(ValueError, match="OPENAI_API_KEY"):
            label_clusters_batch(conn, out_path=tmp_path / "live.json", provider="openai")
    finally:
        conn.close()


def test_cli_sample_audit_and_label_clusters_dry_run(
    tmp_path: Path, capsys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`sample-audit` and `label-clusters --dry-run` run cleanly offline via CLI."""
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    data_dir = REPO_ROOT / "data"
    audit_path = tmp_path / "audit.json"
    batch_path = tmp_path / "requests.jsonl"

    rc = cli_main(
        [
            "--data-dir",
            str(data_dir),
            "sample-audit",
            "--out",
            str(audit_path),
            "--sample-size",
            "20",
            "--seed",
            "42",
        ]
    )
    assert rc == 0
    sa_out = json.loads(capsys.readouterr().out)
    assert sa_out["status"] == "sampled"
    assert sa_out["actual_sample_size"] == 20

    rc = cli_main(
        [
            "--data-dir",
            str(data_dir),
            "label-clusters",
            "--input",
            str(audit_path),
            "--out",
            str(batch_path),
            "--batch-size",
            "7",
            "--dry-run",
        ]
    )
    assert rc == 0
    lc_out = json.loads(capsys.readouterr().out)
    assert lc_out["status"] == "dry_run"
    assert lc_out["pending_clusters"] == 20
    assert lc_out["batches"] == 3
    assert len(batch_path.read_text(encoding="utf-8").splitlines()) == 3
