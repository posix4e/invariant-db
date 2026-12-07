"""Structured batch LLM cluster labeling compatible with `cluster_labels.json`.

Supports OpenAI-compatible (`/v1/chat/completions`) and Anthropic-compatible (`/v1/messages`)
HTTP endpoints via `httpx`, offline deterministic `--dry-run` batch JSONL emission (requiring no
API key), incremental `--resume` persistence, and strict schema validation against
`cluster_review.validate_label_entries` plus the 60% Tier-1 link support rule.
"""

from __future__ import annotations

import json
import math
import os
import re
import time
from pathlib import Path
from typing import Any

import duckdb
import httpx

from invariant_miner._version import __version__
from invariant_miner.cluster_review import (
    DEFAULT_REVIEW_SAMPLES,
    NOISE_HINT,
    VALID_STRUCTURAL_HINTS,
    build_cluster_review_records,
    load_label_entries,
    validate_label_entries,
)

SUPPORTED_PROVIDERS: tuple[str, ...] = ("openai", "anthropic")
DEFAULT_MODELS: dict[str, str] = {
    "openai": "gpt-4o-mini",
    "anthropic": "claude-sonnet-4-20250514",
}
DEFAULT_BASE_URLS: dict[str, str] = {
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com/v1",
}
DEFAULT_API_KEY_ENVS: dict[str, str] = {
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
}
ANTHROPIC_API_VERSION = "2023-06-01"
DEFAULT_BATCH_SIZE = 10
DEFAULT_MAX_TOKENS = 4096
DEFAULT_LINK_THRESHOLD = 0.6
MAX_LABEL_LENGTH = 120
VALID_NON_NOISE_HINTS: tuple[str, ...] = tuple(sorted(VALID_STRUCTURAL_HINTS - {NOISE_HINT}))

_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*\n(.*?)\n```\s*$", re.DOTALL | re.IGNORECASE)

_FALLBACK_RUBRIC = """\
Judge each predicate cluster strictly from its random `samples` (and `top_vars` for
identifier-abstracted shapes `v1`, `v2`).
1. Set `is_noise: true` when no coherent theme describes roughly two-thirds of the samples.
   For noise entries: `structural_hint: null`, `domain_hints: ["noise"]`,
   `canonical_invariant_id: null`, `supporting_samples: 0`.
2. For non-noise entries: write a specific `label` (<= 90 chars), concise `summary`, exactly one
   `structural_hint` from the allowed pattern list, and 1-3 `domain_hints` strings.
3. Link `canonical_invariant_id` ONLY when at least `link_threshold` (default 60%) of
   `reviewed_samples` individually state that canonical invariant's property; otherwise set
   `canonical_invariant_id: null` and `supporting_samples: 0`. Every link requires a non-empty
   `rationale` explaining how the samples instantiate the invariant.
"""


def _is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _strip_code_fence(text: str) -> str:
    stripped = text.strip()
    match = _CODE_FENCE_RE.match(stripped)
    return match.group(1).strip() if match else stripped


def load_canonical_reference(conn: duckdb.DuckDBPyConnection) -> list[dict[str, Any]]:
    """Return canonical invariants ordered deterministically by `invariant_id`."""
    rows = conn.execute(
        """
        SELECT invariant_id, name, structural_pattern, domains, summary,
               when_to_use, common_exceptions
        FROM canonical_invariants
        ORDER BY invariant_id ASC
        """
    ).fetchall()
    return [
        {
            "invariant_id": str(r[0]),
            "name": str(r[1]),
            "structural_pattern": str(r[2]),
            "domains": list(r[3] or []),
            "summary": str(r[4]),
            "when_to_use": list(r[5] or []),
            "common_exceptions": list(r[6] or []),
        }
        for r in rows
    ]


def load_review_clusters(input_path: str | Path) -> list[dict[str, Any]]:
    """Load cluster review objects from `dump-clusters` (list) or `sample-audit` (`{clusters}`)."""
    raw = json.loads(Path(input_path).read_text(encoding="utf-8"))
    if isinstance(raw, dict) and isinstance(raw.get("clusters"), list):
        items = raw["clusters"]
    elif isinstance(raw, list):
        items = raw
    else:
        msg = "cluster input file must be a JSON list (dump-clusters) or object with `clusters` list"
        raise ValueError(msg)  # noqa: TRY004 - callers treat every bad input file as ValueError
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            msg = f"cluster input entry {idx}: expected JSON object"
            raise ValueError(msg)  # noqa: TRY004 - callers treat every bad input file as ValueError
        cid = item.get("cluster_id")
        if not isinstance(cid, str) or not cid.strip():
            raise ValueError(f"cluster input entry {idx}: missing non-empty cluster_id")
        if cid in seen:
            raise ValueError(f"cluster input entry {idx}: duplicate cluster_id {cid!r}")
        seen.add(cid)
        out.append(dict(item))
    return out


def _resolve_rubric_text(rubric_path: Path | None, data_dir: Path | None) -> tuple[str, str]:
    if rubric_path is not None:
        if not rubric_path.is_file():
            raise FileNotFoundError(f"rubric file does not exist: {rubric_path}")
        return rubric_path.read_text(encoding="utf-8").strip(), str(rubric_path)
    if data_dir is not None:
        candidate = data_dir / "curation" / "REVIEW_INSTRUCTIONS.md"
        if candidate.is_file():
            return candidate.read_text(encoding="utf-8").strip(), "data/curation/REVIEW_INSTRUCTIONS.md"
    return _FALLBACK_RUBRIC.strip(), "builtin"


def _build_prompts(
    clusters: list[dict[str, Any]],
    *,
    canonicals: list[dict[str, Any]],
    rubric_text: str,
    link_threshold: float,
) -> tuple[str, str]:
    hints_csv = ", ".join(VALID_NON_NOISE_HINTS)
    system_prompt = (
        "You are reviewing clusters of mined program invariants for invariant-db.\n"
        "Respond with ONLY a single JSON object of the form "
        '{"clusters": [<entry>, ...]} containing exactly one entry per input `cluster_id`.\n'
        "Required keys per entry:\n"
        "- cluster_id (string matching input)\n"
        "- is_noise (boolean)\n"
        "- label (non-empty string, <= 90 chars preferred, <= 120 chars max)\n"
        "- summary (non-empty string, 1-2 sentences)\n"
        f"- structural_hint (null if is_noise=true; otherwise one of: {hints_csv})\n"
        '- domain_hints (["noise"] if is_noise=true; otherwise 1-3 non-empty strings)\n'
        "- canonical_invariant_id (null unless linked to a listed canonical invariant; "
        "always null if is_noise=true)\n"
        "- rationale (string; required and non-empty when canonical_invariant_id is set)\n"
        "- supporting_samples (integer; 0 unless linked; when linked must satisfy "
        f"supporting_samples / reviewed_samples >= {link_threshold:.2f})\n"
        "- reviewed_samples (integer equal to len(samples) for that cluster)\n\n"
        f"Rubric:\n{rubric_text}"
    )

    compact_clusters = [
        {
            "cluster_id": c["cluster_id"],
            "member_count": int(c.get("member_count") or 0),
            "distinct_expressions": int(c.get("distinct_expressions") or 0),
            "current_label": c.get("current_label"),
            "current_structural_hint": c.get("current_structural_hint"),
            "current_domain_hints": list(c.get("current_domain_hints") or []),
            "languages": list(c.get("languages") or []),
            "source_kinds": list(c.get("source_kinds") or []),
            "repo_count": int(c.get("repo_count") or 0),
            "top_vars": list(c.get("top_vars") or []),
            "samples": list(c.get("samples") or []),
        }
        for c in clusters
    ]
    user_payload = {
        "link_threshold": link_threshold,
        "valid_structural_hints": list(VALID_NON_NOISE_HINTS),
        "canonical_invariants": canonicals,
        "clusters": compact_clusters,
    }
    user_prompt = json.dumps(user_payload, indent=2, sort_keys=True, ensure_ascii=False)
    return system_prompt, user_prompt


def build_batch_request(
    batch_index: int,
    total_batches: int,
    clusters: list[dict[str, Any]],
    *,
    canonicals: list[dict[str, Any]],
    provider: str,
    model: str,
    rubric_text: str,
    link_threshold: float = DEFAULT_LINK_THRESHOLD,
    max_tokens: int = DEFAULT_MAX_TOKENS,
) -> dict[str, Any]:
    """Build one deterministic HTTP batch request payload for OpenAI or Anthropic endpoints."""
    if provider not in SUPPORTED_PROVIDERS:
        raise ValueError(
            f"Unsupported provider {provider!r} (expected one of {SUPPORTED_PROVIDERS})"
        )
    system_prompt, user_prompt = _build_prompts(
        clusters,
        canonicals=canonicals,
        rubric_text=rubric_text,
        link_threshold=link_threshold,
    )
    width = max(5, len(str(max(1, total_batches))))
    custom_id = f"batch-{batch_index:0{width}d}-of-{total_batches:0{width}d}"
    cluster_ids = [str(c["cluster_id"]) for c in clusters]

    if provider == "openai":
        endpoint = "/v1/chat/completions"
        body: dict[str, Any] = {
            "model": model,
            "temperature": 0,
            "max_tokens": max_tokens,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
    else:
        endpoint = "/v1/messages"
        body = {
            "model": model,
            "max_tokens": max_tokens,
            "temperature": 0,
            "system": system_prompt,
            "messages": [{"role": "user", "content": user_prompt}],
        }

    return {
        "custom_id": custom_id,
        "provider": provider,
        "method": "POST",
        "url": endpoint,
        "cluster_ids": cluster_ids,
        "body": body,
    }


def parse_provider_response(provider: str, payload: Any) -> list[Any]:
    """Extract the raw list of cluster label dicts from a provider HTTP JSON response."""
    if not isinstance(payload, dict):
        msg = f"{provider} response body must be a JSON object"
        raise ValueError(msg)  # noqa: TRY004 - callers catch ValueError for bad responses

    if provider == "openai":
        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices:
            raise ValueError("openai response missing non-empty `choices`")
        message = choices[0].get("message") if isinstance(choices[0], dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str) or not content.strip():
            raise ValueError("openai response missing text `choices[0].message.content`")
        text = content
    elif provider == "anthropic":
        blocks = payload.get("content")
        if not isinstance(blocks, list) or not blocks:
            raise ValueError("anthropic response missing non-empty `content` blocks")
        parts = [
            b["text"]
            for b in blocks
            if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)
        ]
        if not parts:
            raise ValueError("anthropic response contains no text content blocks")
        text = "\n".join(parts)
    else:
        raise ValueError(f"Unsupported provider {provider!r}")

    parsed = json.loads(_strip_code_fence(text))
    if isinstance(parsed, dict) and isinstance(parsed.get("clusters"), list):
        return list(parsed["clusters"])
    if isinstance(parsed, list):
        return list(parsed)
    raise ValueError("model JSON output must be a list or an object with a `clusters` list")


def validate_and_normalize_entry(
    raw: Any,
    *,
    expected_cluster: dict[str, Any],
    known_invariants: set[str],
    link_threshold: float = DEFAULT_LINK_THRESHOLD,
) -> tuple[dict[str, Any] | None, list[str]]:
    """Strictly validate one model-produced label entry against the `cluster_labels.json` schema."""
    cid = str(expected_cluster["cluster_id"])
    if not isinstance(raw, dict):
        return None, [f"{cid}: entry must be a JSON object"]

    errors: list[str] = []
    if raw.get("cluster_id") != cid:
        errors.append(f"{cid}: mismatched cluster_id {raw.get('cluster_id')!r}")

    is_noise = raw.get("is_noise")
    if not isinstance(is_noise, bool):
        errors.append(f"{cid}: is_noise must be a boolean")
        is_noise_bool = False
    else:
        is_noise_bool = is_noise

    label_raw = raw.get("label")
    label = label_raw.strip() if isinstance(label_raw, str) else ""
    if not label:
        errors.append(f"{cid}: label must be a non-empty string")
    elif len(label) > MAX_LABEL_LENGTH:
        errors.append(f"{cid}: label exceeds {MAX_LABEL_LENGTH} characters ({len(label)})")

    summary_raw = raw.get("summary")
    summary = summary_raw.strip() if isinstance(summary_raw, str) else ""
    if not summary:
        errors.append(f"{cid}: summary must be a non-empty string")

    rationale_raw = raw.get("rationale", "")
    if rationale_raw is None:
        rationale = ""
    elif isinstance(rationale_raw, str):
        rationale = rationale_raw.strip()
    else:
        errors.append(f"{cid}: rationale must be a string")
        rationale = ""

    expected_sample_count = len(expected_cluster.get("samples") or [])
    reviewed_raw = raw.get("reviewed_samples", expected_sample_count)
    if not _is_strict_int(reviewed_raw) or reviewed_raw < 0:
        errors.append(f"{cid}: reviewed_samples must be a non-negative integer")
        reviewed = 0
    else:
        reviewed = int(reviewed_raw)
        if reviewed != expected_sample_count:
            errors.append(
                f"{cid}: reviewed_samples ({reviewed}) != shown samples ({expected_sample_count})"
            )

    supp_raw = raw.get("supporting_samples")
    canon_raw = raw.get("canonical_invariant_id")
    if canon_raw is not None and (not isinstance(canon_raw, str) or not canon_raw.strip()):
        errors.append(f"{cid}: canonical_invariant_id must be null or a non-empty string")
        canon: str | None = None
    else:
        canon = canon_raw.strip() if isinstance(canon_raw, str) else None

    hint_raw = raw.get("structural_hint")
    domains_raw = raw.get("domain_hints")

    if is_noise_bool:
        if hint_raw not in (None, NOISE_HINT):
            errors.append(f"{cid}: noise entry must have structural_hint null or 'Noise'")
        if canon is not None:
            errors.append(f"{cid}: noise cluster cannot be linked to {canon}")
        if domains_raw is None or (
            isinstance(domains_raw, list)
            and all(isinstance(d, str) and d.strip() for d in domains_raw)
            and [d.strip() for d in domains_raw] == ["noise"]
        ):
            domains = ["noise"]
        else:
            errors.append(f"{cid}: noise entry domain_hints must be ['noise']")
            domains = ["noise"]
        if supp_raw is None or (_is_strict_int(supp_raw) and supp_raw == 0):
            supporting = 0
        else:
            errors.append(f"{cid}: noise entry supporting_samples must be 0")
            supporting = 0
        norm_hint: str | None = None
    else:
        if hint_raw not in VALID_NON_NOISE_HINTS:
            errors.append(
                f"{cid}: structural_hint {hint_raw!r} must be one of {list(VALID_NON_NOISE_HINTS)}"
            )
            norm_hint = None
        else:
            norm_hint = str(hint_raw)

        if not (
            isinstance(domains_raw, list)
            and domains_raw
            and all(isinstance(d, str) and d.strip() for d in domains_raw)
        ):
            errors.append(f"{cid}: non-noise domain_hints must be a non-empty list of strings")
            domains = []
        else:
            domains = [d.strip() for d in domains_raw]
            if "noise" in domains:
                errors.append(f"{cid}: non-noise entry cannot include 'noise' in domain_hints")

        if canon is not None:
            if canon not in known_invariants:
                errors.append(f"{cid}: unknown canonical_invariant_id {canon!r}")
            if not rationale:
                errors.append(f"{cid}: link to {canon} requires a non-empty rationale")
            if not _is_strict_int(supp_raw) or supp_raw < 0:
                errors.append(f"{cid}: linked entry requires non-negative int supporting_samples")
                supporting = 0
            else:
                supporting = int(supp_raw)
                if supporting > reviewed:
                    errors.append(
                        f"{cid}: supporting_samples ({supporting}) > reviewed_samples ({reviewed})"
                    )
                elif reviewed <= 0 or (supporting / reviewed) < link_threshold:
                    errors.append(
                        f"{cid}: link support {supporting}/{reviewed} below threshold "
                        f"{link_threshold:.2f}"
                    )
        else:
            if supp_raw is None or (_is_strict_int(supp_raw) and supp_raw == 0):
                supporting = 0
            else:
                errors.append(f"{cid}: unlinked entry supporting_samples must be 0")
                supporting = 0

    if errors:
        return None, errors

    return (
        {
            "cluster_id": cid,
            "is_noise": is_noise_bool,
            "label": label,
            "summary": summary,
            "structural_hint": norm_hint,
            "domain_hints": domains,
            "canonical_invariant_id": canon,
            "rationale": rationale,
            "supporting_samples": supporting,
            "reviewed_samples": reviewed,
        },
        [],
    )


def validate_batch_entries(
    raw_entries: list[Any],
    *,
    batch_clusters: list[dict[str, Any]],
    known_invariants: set[str],
    link_threshold: float = DEFAULT_LINK_THRESHOLD,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Validate that a batch response covers every requested cluster with zero schema errors."""
    by_expected = {str(c["cluster_id"]): c for c in batch_clusters}
    errors: list[str] = []
    seen: set[str] = set()
    normalized: list[dict[str, Any]] = []

    for idx, raw in enumerate(raw_entries):
        if not isinstance(raw, dict):
            errors.append(f"entry {idx}: expected JSON object")
            continue
        cid = raw.get("cluster_id")
        if not isinstance(cid, str) or not cid:
            errors.append(f"entry {idx}: missing cluster_id")
            continue
        if cid in seen:
            errors.append(f"{cid}: duplicate cluster_id in batch response")
            continue
        seen.add(cid)
        expected = by_expected.get(cid)
        if expected is None:
            errors.append(f"{cid}: unexpected cluster_id not in requested batch")
            continue
        norm, entry_errors = validate_and_normalize_entry(
            raw,
            expected_cluster=expected,
            known_invariants=known_invariants,
            link_threshold=link_threshold,
        )
        if entry_errors:
            errors.extend(entry_errors)
        elif norm is not None:
            normalized.append(norm)

    for missing in sorted(set(by_expected) - seen):
        errors.append(f"{missing}: missing from batch response")

    return normalized, errors


def _write_labels_atomic(
    out_path: Path,
    entries_by_id: dict[str, dict[str, Any]],
    *,
    provider: str,
    model: str,
    rubric_label: str,
    samples_per_cluster: int,
    link_threshold: float,
) -> dict[str, int]:
    ordered = [entries_by_id[cid] for cid in sorted(entries_by_id)]
    noise_cnt = sum(1 for e in ordered if e.get("is_noise"))
    linked_cnt = sum(1 for e in ordered if not e.get("is_noise") and e.get("canonical_invariant_id"))
    open_cnt = len(ordered) - noise_cnt - linked_cnt
    outcome = {"linked": linked_cnt, "noise": noise_cnt, "open": open_cnt}
    document = {
        "version": 1,
        "review": {
            "rubric": rubric_label,
            "method": (
                f"Structured batch LLM review via {provider} ({model}). "
                "Every proposed link should be re-checked against full cluster membership "
                "before publishing Tier 1 links."
            ),
            "provider": provider,
            "model": model,
            "samples_per_cluster": samples_per_cluster,
            "link_threshold": link_threshold,
            "outcome": outcome,
        },
        "clusters": ordered,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_name(out_path.name + ".tmp")
    tmp_path.write_text(
        json.dumps(document, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    os.replace(tmp_path, out_path)
    return outcome


def _post_with_retries(
    client: httpx.Client,
    *,
    url: str,
    headers: dict[str, str],
    body: dict[str, Any],
    max_retries: int,
    retry_backoff: float,
) -> Any:
    backoff = max(0.0, retry_backoff)
    for attempt in range(max_retries + 1):
        resp = client.post(url, headers=headers, json=body)
        if resp.status_code in (429, 500, 502, 503, 504) and attempt < max_retries:
            if backoff > 0:
                time.sleep(backoff)
                backoff *= 2.0
            continue
        resp.raise_for_status()
        return resp.json()
    raise RuntimeError(f"Exhausted retries posting to {url}")


def _endpoint_url(base_url: str, provider: str) -> str:
    clean = base_url.rstrip("/")
    suffix = "/chat/completions" if provider == "openai" else "/messages"
    if clean.endswith(suffix):
        return clean
    return f"{clean}{suffix}"


def _auth_headers(provider: str, api_key: str) -> dict[str, str]:
    headers = {
        "content-type": "application/json",
        "user-agent": f"invariant-db-miner/{__version__}",
    }
    if provider == "openai":
        headers["authorization"] = f"Bearer {api_key}"
    else:
        headers["x-api-key"] = api_key
        headers["anthropic-version"] = ANTHROPIC_API_VERSION
    return headers


def label_clusters_batch(
    conn: duckdb.DuckDBPyConnection,
    *,
    out_path: str | Path,
    input_path: str | Path | None = None,
    data_dir: Path | None = None,
    rubric_path: str | Path | None = None,
    provider: str = "openai",
    model: str | None = None,
    base_url: str | None = None,
    api_key: str | None = None,
    api_key_env: str | None = None,
    batch_size: int = DEFAULT_BATCH_SIZE,
    max_samples: int = DEFAULT_REVIEW_SAMPLES,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    link_threshold: float = DEFAULT_LINK_THRESHOLD,
    timeout: float = 60.0,
    max_retries: int = 2,
    retry_backoff: float = 1.0,
    resume: bool = False,
    existing_labels_path: str | Path | None = None,
    exclude_noise: bool = False,
    dry_run: bool = False,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Run batch cluster labeling or emit deterministic `--dry-run` batch request JSONL.

    In `--dry-run` mode, no API key is read and no network client is created; `out_path` receives
    one deterministic JSON object per batch. In live mode, validated results are merged and saved
    atomically after every completed batch so interrupted runs resume cleanly with `--resume`.
    """
    if provider not in SUPPORTED_PROVIDERS:
        raise ValueError(
            f"Unsupported provider {provider!r} (expected one of {SUPPORTED_PROVIDERS})"
        )
    if batch_size < 1:
        raise ValueError(f"batch_size must be >= 1, got {batch_size}")
    if max_samples < 1:
        raise ValueError(f"max_samples must be >= 1, got {max_samples}")
    if max_tokens < 1:
        raise ValueError(f"max_tokens must be >= 1, got {max_tokens}")
    if not (0.0 < link_threshold <= 1.0):
        raise ValueError(f"link_threshold must be in (0, 1], got {link_threshold}")

    resolved_model = model or DEFAULT_MODELS[provider]
    resolved_base_url = base_url or DEFAULT_BASE_URLS[provider]
    resolved_env = api_key_env or DEFAULT_API_KEY_ENVS[provider]
    dest = Path(out_path)

    canonicals = load_canonical_reference(conn)
    known_invariants = {c["invariant_id"] for c in canonicals}
    known_clusters_db = {
        str(r[0]) for r in conn.execute("SELECT cluster_id FROM invariant_clusters").fetchall()
    }

    if input_path is not None:
        in_file = Path(input_path)
        if not in_file.is_file():
            raise FileNotFoundError(f"cluster input file does not exist: {in_file}")
        clusters = load_review_clusters(in_file)
        if exclude_noise:
            clusters = [c for c in clusters if c.get("current_structural_hint") != NOISE_HINT]
    else:
        clusters = build_cluster_review_records(
            conn,
            max_samples=max_samples,
            seed=0,
            include_noise=not exclude_noise,
        )

    known_clusters = known_clusters_db | {str(c["cluster_id"]) for c in clusters}
    clusters.sort(key=lambda c: (-int(c.get("member_count") or 0), str(c["cluster_id"])))

    resume_source: Path | None = None
    if existing_labels_path is not None:
        resume_source = Path(existing_labels_path)
        if not resume_source.is_file():
            raise FileNotFoundError(f"existing labels file does not exist: {resume_source}")
    elif resume and not dry_run and dest.is_file():
        resume_source = dest

    existing_by_id: dict[str, dict[str, Any]] = {}
    if resume_source is not None:
        prior_entries = load_label_entries(resume_source)
        prior_problems = validate_label_entries(
            prior_entries,
            known_clusters=known_clusters,
            known_invariants=known_invariants,
            require_full_coverage=False,
        )
        if prior_problems:
            shown = "; ".join(prior_problems[:10])
            raise ValueError(f"existing labels file {resume_source} is invalid: {shown}")
        for entry in prior_entries:
            existing_by_id[str(entry["cluster_id"])] = dict(entry)

    pending = [c for c in clusters if str(c["cluster_id"]) not in existing_by_id]
    skipped_existing = len(clusters) - len(pending)

    rubric_text, rubric_label = _resolve_rubric_text(
        Path(rubric_path) if rubric_path is not None else None,
        data_dir,
    )

    total_batches = math.ceil(len(pending) / batch_size) if pending else 0
    requests: list[dict[str, Any]] = []
    batch_slices: list[list[dict[str, Any]]] = []
    for batch_idx in range(total_batches):
        chunk = pending[batch_idx * batch_size : (batch_idx + 1) * batch_size]
        batch_slices.append(chunk)
        requests.append(
            build_batch_request(
                batch_idx,
                total_batches,
                chunk,
                canonicals=canonicals,
                provider=provider,
                model=resolved_model,
                rubric_text=rubric_text,
                link_threshold=link_threshold,
                max_tokens=max_tokens,
            )
        )

    if dry_run:
        dest.parent.mkdir(parents=True, exist_ok=True)
        lines = [json.dumps(req, sort_keys=True, ensure_ascii=False) for req in requests]
        dest.write_text(("\n".join(lines) + "\n") if lines else "", encoding="utf-8", newline="\n")
        return {
            "status": "dry_run",
            "provider": provider,
            "model": resolved_model,
            "out": str(dest),
            "total_clusters": len(clusters),
            "skipped_existing": skipped_existing,
            "pending_clusters": len(pending),
            "batches": len(requests),
            "batch_size": batch_size,
            "link_threshold": link_threshold,
            "canonical_count": len(canonicals),
        }

    if not pending:
        outcome = _write_labels_atomic(
            dest,
            existing_by_id,
            provider=provider,
            model=resolved_model,
            rubric_label=rubric_label,
            samples_per_cluster=max_samples,
            link_threshold=link_threshold,
        )
        return {
            "status": "ok",
            "provider": provider,
            "model": resolved_model,
            "out": str(dest),
            "total_clusters": len(clusters),
            "skipped_existing": skipped_existing,
            "labeled_new": 0,
            "saved_clusters": len(existing_by_id),
            "batches_succeeded": 0,
            "batches_failed": 0,
            "outcome": outcome,
            "errors": [],
        }

    resolved_key = api_key if api_key is not None else os.environ.get(resolved_env, "").strip()
    if not resolved_key and client is None:
        raise ValueError(
            f"Missing API key for provider {provider!r}: set environment variable "
            f"{resolved_env} or pass --dry-run to emit offline batch request JSONL."
        )

    url = _endpoint_url(resolved_base_url, provider)
    headers = _auth_headers(provider, resolved_key)
    owns_client = client is None
    http_client = client or httpx.Client(timeout=timeout, follow_redirects=True)

    labeled_new = 0
    batches_succeeded = 0
    errors: list[str] = []
    outcome = {"linked": 0, "noise": 0, "open": 0}
    try:
        for req, chunk in zip(requests, batch_slices, strict=True):
            batch_id = req["custom_id"]
            try:
                resp_json = _post_with_retries(
                    http_client,
                    url=url,
                    headers=headers,
                    body=req["body"],
                    max_retries=max_retries,
                    retry_backoff=retry_backoff,
                )
                raw_entries = parse_provider_response(provider, resp_json)
            except (httpx.HTTPError, json.JSONDecodeError, ValueError, RuntimeError) as exc:
                errors.append(f"{batch_id}: {exc}")
                continue

            normalized, batch_errors = validate_batch_entries(
                raw_entries,
                batch_clusters=chunk,
                known_invariants=known_invariants,
                link_threshold=link_threshold,
            )
            if batch_errors:
                errors.extend(f"{batch_id}: {err}" for err in batch_errors)
                continue

            candidate_map = dict(existing_by_id)
            for item in normalized:
                candidate_map[item["cluster_id"]] = item
            merged_problems = validate_label_entries(
                [candidate_map[k] for k in sorted(candidate_map)],
                known_clusters=known_clusters,
                known_invariants=known_invariants,
                require_full_coverage=False,
            )
            if merged_problems:
                errors.extend(f"{batch_id}: {err}" for err in merged_problems)
                continue

            existing_by_id = candidate_map
            labeled_new += len(normalized)
            batches_succeeded += 1
            outcome = _write_labels_atomic(
                dest,
                existing_by_id,
                provider=provider,
                model=resolved_model,
                rubric_label=rubric_label,
                samples_per_cluster=max_samples,
                link_threshold=link_threshold,
            )
    finally:
        if owns_client:
            http_client.close()

    batches_failed = total_batches - batches_succeeded
    if existing_by_id and batches_succeeded == 0:
        outcome = {
            "linked": sum(
                1
                for e in existing_by_id.values()
                if not e.get("is_noise") and e.get("canonical_invariant_id")
            ),
            "noise": sum(1 for e in existing_by_id.values() if e.get("is_noise")),
            "open": sum(
                1
                for e in existing_by_id.values()
                if not e.get("is_noise") and not e.get("canonical_invariant_id")
            ),
        }

    return {
        "status": "ok" if not errors else "partial_error",
        "provider": provider,
        "model": resolved_model,
        "out": str(dest),
        "total_clusters": len(clusters),
        "skipped_existing": skipped_existing,
        "labeled_new": labeled_new,
        "saved_clusters": len(existing_by_id),
        "batches_succeeded": batches_succeeded,
        "batches_failed": batches_failed,
        "outcome": outcome,
        "errors": errors,
    }
