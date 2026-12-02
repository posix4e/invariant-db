"""Multi-language predicate extractors with boilerplate filtering and license stripping."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

from invariant_miner.models import MinedPredicate
from invariant_miner.query import tokenize_identifier

# Extensions to language mapping
EXT_LANGUAGE: dict[str, str] = {
    ".rs": "Rust",
    ".sol": "Solidity",
    ".py": "Python",
    ".ts": "TypeScript",
    ".tsx": "TypeScript",
    ".js": "JavaScript",
    ".jsx": "JavaScript",
    ".go": "Go",
    ".java": "Java",
    ".sql": "SQL",
    ".tla": "TLA+",
    ".dfy": "Dafny",
    ".lean": "Lean",
    ".spec": "Certora",
    ".cvl": "Certora",
}

_TRIVIAL_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^\s*[A-Za-z_][A-Za-z0-9_.]*\s*(!=|==|!==|===)\s*(null|nil|None|undefined|0|false|true)\s*$"),
    re.compile(r"^\s*[A-Za-z_][A-Za-z0-9_.]*\s*!=\s*address\(0\)\s*$"),
    re.compile(r"^\s*isinstance\([^)]+\)\s*$"),
    re.compile(r"^\s*(true|false)\s*$"),
    re.compile(r"^\s*!\s*[A-Za-z_][A-Za-z0-9_.]*\s*$"),
)

_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

# Language-specific guard / test / spec patterns
_RUST_GUARD_RE = re.compile(
    r"\b(assert!|assert_eq!|assert_ne!|debug_assert!|debug_assert_eq!|debug_assert_ne!)\s*\((.+)\)"
)
_SOLIDITY_GUARD_RE = re.compile(r"\b(require|assert)\s*\((.+)\)")
_PYTHON_ASSERT_RE = re.compile(r"^\s*assert\s+(.+?)(?:,\s*['\"].*)?$")
_JS_GUARD_RE = re.compile(
    r"\b(?:assert|invariant|assert\.ok|assert\.strictEqual|console\.assert)\s*\((.+)\)"
)
_JAVA_GUARD_RE = re.compile(r"\b(?:assert|Preconditions\.checkArgument|Preconditions\.checkState)\s*\((.+)\)")
_GO_GUARD_RE = re.compile(r"^\s*if\s+([^{]+)\{\s*(?:return\s+.*err|panic\()")

_SQL_CONSTRAINT_RE = re.compile(
    r"\b(CHECK\s*\([^;]+?\)|EXCLUDE\s+USING\s+[^,;]+|UNIQUE\s*\([^)]+\)|FOREIGN\s+KEY\s*\([^)]+\)\s*REFERENCES\s+[^,;]+)",
    re.IGNORECASE,
)

_FOUNDRY_INV_RE = re.compile(r"function\s+(invariant_[A-Za-z0-9_]+)\s*\(")
_PROPTEST_RE = re.compile(r"\b(prop_assert!|prop_assert_eq!|proptest!)\b")
_HYPOTHESIS_RE = re.compile(r"@given\s*\(")
_FASTCHECK_RE = re.compile(r"\bfc\.(?:assert|property)\s*\(")

_TLA_INV_RE = re.compile(
    r"^((?:[A-Za-z0-9_]*?(?:Inv|Invariant|Safety|TypeOK|Consistent))[A-Za-z0-9_]*)\s*==\s*(.*)$"
)
_DAFNY_SPEC_RE = re.compile(r"\b(invariant|requires|ensures)\s+(.+)")
_VERUS_SPEC_RE = re.compile(r"\b(requires|ensures|invariant|decreases)\s*\(?(.+?)\)?[,;]?\s*$")
_LEAN_SPEC_RE = re.compile(
    r"^\s*(?:theorem|lemma|def)\s+([A-Za-z0-9_.']*(?:Inv|invariant|conserved|safe|nonneg|bound|valid|agree|roundtrip)[A-Za-z0-9_.']*)\s*[:({]"
)
_CERTORA_SPEC_RE = re.compile(r"^\s*(invariant|rule)\s+([A-Za-z0-9_]+)\s*\(")


def is_unit_test_path(rel_path: str) -> bool:
    """Detect conventional unit-test files (excluded unless property/invariant tests)."""
    low = rel_path.lower()
    parts = low.split("/")
    name = parts[-1]
    if any(p in ("test", "tests", "__tests__", "spec", "testdata", "fixtures") for p in parts[:-1]):
        return True
    return name.startswith("test_") or name.endswith(
        ("_test.go", "_test.py", ".test.ts", ".test.js", ".spec.ts", ".spec.js")
    )


def is_boilerplate_predicate(expr: str) -> bool:
    """Return True for trivial null/type/tautology guards that add noise to clusters."""
    stripped = expr.strip()
    if len(stripped) < 4 or len(stripped) > 400:
        return True
    for pat in _TRIVIAL_PATTERNS:
        if pat.match(stripped):
            return True
    return False


def extract_variable_names(expr: str) -> list[str]:
    """Extract normalized Autogram identifier tokens from a predicate expression."""
    tokens: list[str] = []
    seen: set[str] = set()
    for ident in _IDENT_RE.findall(expr):
        for tok in tokenize_identifier(ident):
            if tok not in seen:
                seen.add(tok)
                tokens.append(tok)
    return tokens


def _normalize_basic(expr: str) -> str:
    """Lightweight deterministic literal canonicalization preserving operator structure."""
    norm = re.sub(r"0x[0-9a-fA-F]+", "<HEX>", expr.strip())
    norm = re.sub(r"\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'", "<STR>", norm)
    norm = re.sub(r"\b\d+(?:\.\d+)?\b", "<NUM>", norm)
    norm = re.sub(r"\s+", " ", norm)
    return norm


def _context_window(lines: list[str], line_idx: int, radius: int = 2) -> str:
    start = max(0, line_idx - radius)
    end = min(len(lines), line_idx + radius + 1)
    return "\n".join(lines[start:end])


def _make_predicate_id(repo_id: str, rel_path: str, line_no: int, raw_expr: str) -> str:
    digest = hashlib.sha256(f"{repo_id}:{rel_path}:{line_no}:{raw_expr}".encode()).hexdigest()[:16]
    return f"pred:{digest}"


def _build_record(
    *,
    repo_id: str,
    commit_sha: str | None,
    rel_path: str,
    line_start: int,
    line_end: int,
    source_kind: str,
    language: str,
    raw_expr: str,
    context: str | None,
    is_permissive: bool,
) -> MinedPredicate:
    cleaned = raw_expr.strip()
    norm = _normalize_basic(cleaned)
    vars_list = extract_variable_names(cleaned)
    return MinedPredicate(
        predicate_id=_make_predicate_id(repo_id, rel_path, line_start, cleaned),
        repo_id=repo_id,
        commit_sha=commit_sha,
        file_path=rel_path,
        line_start=line_start,
        line_end=line_end,
        source_kind=source_kind,
        language=language,
        raw_expression=cleaned if is_permissive else None,
        normalized_expr=norm,
        context_snippet=context if is_permissive else None,
        variable_names=vars_list,
    )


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

    in_unit_test = is_unit_test_path(rel_path)
    lines = text.splitlines()
    results: list[MinedPredicate] = []
    seen_ids: set[str] = set()

    def _add(line_idx: int, source_kind: str, expr: str) -> None:
        if is_boilerplate_predicate(expr):
            return
        pred = _build_record(
            repo_id=repo_id,
            commit_sha=commit_sha,
            rel_path=rel_path,
            line_start=line_idx + 1,
            line_end=line_idx + 1,
            source_kind=source_kind,
            language=lang,
            raw_expr=expr,
            context=_context_window(lines, line_idx),
            is_permissive=is_permissive,
        )
        if pred.predicate_id not in seen_ids:
            seen_ids.add(pred.predicate_id)
            results.append(pred)

    # SQL DDL constraints (always high-signal regardless of directory)
    if lang == "SQL":
        for idx, line in enumerate(lines):
            for match in _SQL_CONSTRAINT_RE.finditer(line):
                _add(idx, "sql_constraint", match.group(1))
        return results

    # Formal specification languages
    if lang == "TLA+":
        for idx, line in enumerate(lines):
            m = _TLA_INV_RE.match(line.strip())
            if m:
                _add(idx, "formal_spec", f"{m.group(1)} == {m.group(2)}")
        return results

    if lang == "Dafny":
        for idx, line in enumerate(lines):
            m = _DAFNY_SPEC_RE.search(line)
            if m:
                _add(idx, "formal_spec", f"{m.group(1)} {m.group(2)}")
        return results

    if lang == "Lean":
        for idx, line in enumerate(lines):
            m = _LEAN_SPEC_RE.match(line)
            if m:
                _add(idx, "formal_spec", line.strip())
        return results

    if lang == "Certora":
        for idx, line in enumerate(lines):
            m = _CERTORA_SPEC_RE.match(line)
            if m:
                _add(idx, "formal_spec", line.strip())
        return results

    # Check if file uses property-based testing frameworks
    has_hypothesis = lang == "Python" and bool(_HYPOTHESIS_RE.search(text))
    has_proptest = lang == "Rust" and bool(_PROPTEST_RE.search(text))
    has_fastcheck = lang in ("TypeScript", "JavaScript") and bool(_FASTCHECK_RE.search(text))
    has_foundry_inv = lang == "Solidity" and bool(_FOUNDRY_INV_RE.search(text))
    has_verus = lang == "Rust" and ("verus!" in text or "vstd::" in text)

    for idx, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or stripped.startswith(("//", "#", "--", "/*", "*")):
            continue

        if has_verus:
            vm = _VERUS_SPEC_RE.search(stripped)
            if vm:
                _add(idx, "formal_spec", f"{vm.group(1)} {vm.group(2)}")

        if lang == "Solidity":
            fm = _FOUNDRY_INV_RE.search(stripped)
            if fm:
                _add(idx, "property_test", stripped)
            sm = _SOLIDITY_GUARD_RE.search(stripped)
            if sm and (not in_unit_test or has_foundry_inv):
                kind = "property_test" if has_foundry_inv else "runtime_guard"
                _add(idx, kind, sm.group(2))
            continue

        if lang == "Rust":
            pm = _PROPTEST_RE.search(stripped)
            if pm:
                _add(idx, "property_test", stripped)
                continue
            if not in_unit_test or has_proptest or has_verus:
                rm = _RUST_GUARD_RE.search(stripped)
                if rm:
                    kind = "property_test" if has_proptest else "runtime_guard"
                    _add(idx, kind, rm.group(2))
            continue

        if lang == "Python":
            if has_hypothesis and _HYPOTHESIS_RE.search(stripped):
                _add(idx, "property_test", stripped)
                continue
            if not in_unit_test or has_hypothesis:
                pm_py = _PYTHON_ASSERT_RE.match(stripped)
                if pm_py:
                    kind = "property_test" if has_hypothesis else "runtime_guard"
                    _add(idx, kind, pm_py.group(1))
            continue

        if lang in ("TypeScript", "JavaScript"):
            if has_fastcheck and _FASTCHECK_RE.search(stripped):
                _add(idx, "property_test", stripped)
                continue
            if not in_unit_test or has_fastcheck:
                jm = _JS_GUARD_RE.search(stripped)
                if jm:
                    kind = "property_test" if has_fastcheck else "runtime_guard"
                    _add(idx, kind, jm.group(1))
            continue

        if lang == "Java" and not in_unit_test:
            jvm = _JAVA_GUARD_RE.search(stripped)
            if jvm:
                _add(idx, "runtime_guard", jvm.group(1))
            continue

        if lang == "Go" and not in_unit_test:
            gm = _GO_GUARD_RE.match(stripped)
            if gm:
                _add(idx, "runtime_guard", gm.group(1))

    return results
