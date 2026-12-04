"""Multi-language predicate extractors with scope-aware test filtering and license stripping.

Every extractor captures a *whole* assertion, guard or specification clause (multi-line,
bracket-balanced) and keeps the relation it states:

* assertion calls/macros keep their name in `raw_expression` (`assert_eq!(a, b)`) and are
  rendered as an infix relation in `normalized_expr` (`a == b`);
* early-exit guards (`if cond { return Err(..) }`, `if (cond) revert X()`, `if cond: raise ..`)
  are recorded as the negated condition (`not (cond)`);
* specification clauses (`requires`, `ensures`, `invariant`, TLA+ definitions, CVL invariants
  and rule assertions, SQL constraints) are captured up to their real end.

Unit-test code is excluded by syntactic scope (test functions/modules/blocks) as well as by
path; assertions inside property-based-test constructs are kept as `property_test`.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from invariant_miner.extractors.common import _Capture, _one_line, _strip_parens
from invariant_miner.extractors.filters import (
    MAX_EXPR_LEN,
    MIN_EXPR_LEN,
    is_boilerplate_predicate,
    is_excluded_path,
    is_unit_test_path,
)
from invariant_miner.extractors.imperative import (
    _assert_statements,
    _calls,
    _guards,
    _js_property_bodies,
)
from invariant_miner.extractors.specs import (
    _DAFNY_KEYS,
    _DAFNY_STOPS,
    _VERUS_KEYS,
    _VERUS_STOPS,
    _certora,
    _clauses,
    _lean,
    _sql,
    _tla,
)
from invariant_miner.lexing import (
    MASK_SPECS,
    SCOPE_PROPERTY,
    SCOPE_TEST,
    ParsedSource,
    has_grammar,
    is_balanced,
    mask_text,
    parse_source,
)
from invariant_miner.models import MinedPredicate
from invariant_miner.normalizer import (
    abstract_identifiers,
    extract_variable_names,
    normalize_condition,
)

__all__ = [
    "EXT_LANGUAGE",
    "extract_predicates_from_text",
    "extract_variable_names",
    "is_boilerplate_predicate",
    "is_excluded_path",
    "is_unit_test_path",
]

# Extensions to language mapping
EXT_LANGUAGE: dict[str, str] = {
    ".rs": "Rust",
    ".sol": "Solidity",
    ".py": "Python",
    ".ts": "TypeScript",
    ".mts": "TypeScript",
    ".tsx": "TypeScript",
    ".js": "JavaScript",
    ".mjs": "JavaScript",
    ".cjs": "JavaScript",
    ".jsx": "JavaScript",
    ".go": "Go",
    ".java": "Java",
    ".c": "C",
    ".h": "C++",
    ".cc": "C++",
    ".cpp": "C++",
    ".cxx": "C++",
    ".hpp": "C++",
    ".hh": "C++",
    ".zig": "Zig",
    ".sql": "SQL",
    ".tla": "TLA+",
    ".dfy": "Dafny",
    ".lean": "Lean",
    ".spec": "Certora",
    ".cvl": "Certora",
}

FORMAL_LANGUAGES = frozenset({"TLA+", "Dafny", "Lean", "Certora"})


def _grammar_for(language: str, rel_path: str) -> str:
    if language == "TypeScript" and rel_path.lower().endswith(".tsx"):
        return "TSX"
    return language


def _collect(text: str, language: str, rel_path: str) -> tuple[ParsedSource, list[_Capture]]:
    if language == "SQL":
        ps = mask_text(text, MASK_SPECS["SQL"])
        return ps, _sql(ps)
    if language == "TLA+":
        ps = mask_text(text, MASK_SPECS["TLA+"])
        return ps, _tla(ps)
    if language == "Dafny":
        ps = mask_text(text, MASK_SPECS["Dafny"])
        return ps, _clauses(ps, _DAFNY_KEYS, _DAFNY_STOPS, comma_lists=False)
    if language == "Certora":
        ps = mask_text(text, MASK_SPECS["Certora"])
        return ps, _certora(ps)
    if language == "Lean":
        ps = mask_text(text, MASK_SPECS["Lean"])
        return ps, _lean(ps)
    if not has_grammar(language):
        return ParsedSource(src=b"", masked=b""), []

    ps = parse_source(text, _grammar_for(language, rel_path))
    caps = _calls(ps, language)
    if language != "Zig" and language not in ("C", "C++"):
        caps.extend(_guards(ps, _grammar_for(language, rel_path)))
    if language in ("Python", "Java"):
        caps.extend(_assert_statements(ps))
    elif language in ("TypeScript", "JavaScript"):
        caps.extend(_js_property_bodies(ps))
    elif language == "Rust" and b"verus!" in ps.src:
        caps.extend(_clauses(ps, _VERUS_KEYS, _VERUS_STOPS, comma_lists=True))
    return ps, caps


def _make_predicate_id(repo_id: str, rel_path: str, line_no: int, raw_expr: str) -> str:
    digest = hashlib.sha256(f"{repo_id}:{rel_path}:{line_no}:{raw_expr}".encode()).hexdigest()[:16]
    return f"pred:{digest}"


def extract_predicates_from_text(
    text: str,
    *,
    repo_id: str,
    rel_path: str,
    commit_sha: str | None = None,
    is_permissive: bool = True,
    language: str | None = None,
) -> list[MinedPredicate]:
    """Extract invariant predicates from a single source file."""
    ext = Path(rel_path).suffix.lower()
    lang = language or EXT_LANGUAGE.get(ext)
    if lang is None:
        return []

    ps, caps = _collect(text, lang, rel_path)
    if not caps:
        return []

    path_is_test = lang not in FORMAL_LANGUAGES and is_unit_test_path(rel_path)
    if lang == "SQL" and path_is_test:
        return []

    caps.sort(key=lambda c: (c.start, c.end))
    results: list[MinedPredicate] = []
    seen_ids: set[str] = set()
    seen_spans: set[tuple[int, str]] = set()

    for cap in caps:
        if cap.kind is not None:
            kind = cap.kind
            if kind == "property_test" and ps.scope_at(cap.start) != SCOPE_PROPERTY:
                continue
        else:
            scope = ps.scope_at(cap.start)
            if scope == SCOPE_PROPERTY:
                kind = "property_test"
            elif scope == SCOPE_TEST or path_is_test or cap.property_only:
                continue
            else:
                kind = "runtime_guard"

        cond = (
            _strip_parens(_one_line(cap.cond)) if kind != "sql_constraint" else _one_line(cap.cond)
        )
        if kind != "sql_constraint" and is_boilerplate_predicate(cond):
            continue
        cond_norm = normalize_condition(cond, lang)
        prefix = normalize_condition(cap.prefix, lang) + " " if cap.prefix.strip() else ""
        norm = f"{prefix}not ({cond_norm})" if cap.negate else f"{prefix}{cond_norm}"
        if not (MIN_EXPR_LEN <= len(norm) <= MAX_EXPR_LEN) or not is_balanced(norm):
            continue

        raw = _one_line(cap.raw)
        line_start = ps.line_of(cap.start)
        line_end = ps.line_of(max(cap.start, cap.end - 1))
        if (line_start, norm) in seen_spans:
            continue
        seen_spans.add((line_start, norm))

        pred_id = _make_predicate_id(repo_id, rel_path, line_start, raw)
        if pred_id in seen_ids:
            continue
        seen_ids.add(pred_id)

        variables = extract_variable_names(cond)
        if is_permissive:
            record = MinedPredicate(
                predicate_id=pred_id,
                repo_id=repo_id,
                commit_sha=commit_sha,
                file_path=rel_path,
                line_start=line_start,
                line_end=line_end,
                source_kind=kind,
                language=lang,
                raw_expression=raw,
                normalized_expr=norm,
                context_snippet=ps.lines(line_start - 2, line_end + 2),
                variable_names=variables,
            )
        else:
            record = MinedPredicate(
                predicate_id=pred_id,
                repo_id=repo_id,
                commit_sha=commit_sha,
                file_path=rel_path,
                line_start=line_start,
                line_end=line_end,
                source_kind=kind,
                language=lang,
                raw_expression=None,
                normalized_expr=abstract_identifiers(norm),
                context_snippet=None,
                variable_names=sorted(variables),
            )
        results.append(record)
    return results
