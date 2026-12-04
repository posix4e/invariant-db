"""Path exclusion, test-path detection, and boilerplate predicate filters."""

from __future__ import annotations

import re
from fnmatch import fnmatchcase

MIN_EXPR_LEN = 4
MAX_EXPR_LEN = 600

SKIP_DIRS = frozenset(
    {
        ".git",
        ".lake",
        ".venv",
        "node_modules",
        "target",
        "dist",
        "build",
        "out",
        "vendor",
        "third_party",
        "third-party",
        "thirdparty",
        "external",
        "deps",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        "generated",
        "gen",
    }
)
GENERATED_SUFFIXES = (
    ".min.js",
    ".pb.go",
    ".pb.cc",
    ".pb.h",
    ".d.ts",
    "_generated.go",
    "_gen.go",
    ".g.dart",
    ".bundle.js",
)

_TEST_DIRS = frozenset(
    {
        "test",
        "tests",
        "__tests__",
        "testdata",
        "test_data",
        "test-data",
        "testing",
        "testutil",
        "testutils",
        "test_utils",
        "test-utils",
        "testhelpers",
        "test_helpers",
        "fixtures",
        "fixture",
        "e2e",
        "integration",
        "integration_tests",
        "integration-tests",
        "regress",
        "unittest",
        "unittests",
        "spec",
        "specs",
        "mock",
        "mocks",
        "bench",
        "benches",
        "benchmark",
        "benchmarks",
        "example",
        "examples",
        "sample",
        "samples",
        "demo",
        "demos",
        "fuzz",
        # tooling and documentation trees: guards there are not product invariants
        "scripts",
        "script",
        "tools",
        "tooling",
        "hack",
        "ci",
        "docs",
        "doc",
        "website",
        "devtools",
        "cypress",
        "cypress-tests",
        "playwright",
        # stand-ins for the real system
        "stub",
        "stubs",
        "fake",
        "fakes",
        "harness",
        "harnesses",
        "testkit",
        "playground",
        "sandbox",
        "simulator",
        "simulation",
    }
)
_TEST_STEM_TOKENS = frozenset(
    {
        "test",
        "tests",
        "testing",
        "tester",
        "mock",
        "mocks",
        "stub",
        "stubs",
        "fake",
        "fakes",
        "dummy",
        "harness",
        "bench",
        "benchmark",
        "benchmarks",
        "simulator",
        "e2e",
        "conftest",
        "fixture",
        "fixtures",
    }
)
_TEST_STEM_SUFFIX = re.compile(r"(?:Test|Tests|TestCase|IT|Spec|Mock)$")
_TEST_STEM_PREFIX = re.compile(r"^(?:Test|Mock)[A-Z]")


def is_unit_test_path(rel_path: str) -> bool:
    """Detect test, fixture, benchmark and sample paths (excluded unless property tests)."""
    parts = rel_path.replace("\\", "/").split("/")
    if any(p.lower() in _TEST_DIRS for p in parts[:-1]):
        return True
    name = parts[-1]
    if name.lower().endswith(".t.sol"):
        return True
    stem = name.rsplit(".", 1)[0] if "." in name else name
    tokens = [t for t in re.split(r"[._\-]", stem.lower()) if t]
    if tokens and tokens[-1] in ("spec", "specs"):
        return True
    if any(t in _TEST_STEM_TOKENS for t in tokens):
        return True
    return bool(_TEST_STEM_SUFFIX.search(stem) or _TEST_STEM_PREFIX.search(stem))


def _match_glob_parts(path_parts: tuple[str, ...], pat_parts: tuple[str, ...]) -> bool:
    """Match slash-split path segments against glob segments where `**` matches 0+ segments."""
    pi = 0
    qi = 0
    star_qi = -1
    star_pi = 0
    n_p = len(path_parts)
    n_q = len(pat_parts)
    while pi < n_p:
        if qi < n_q and pat_parts[qi] == "**":
            star_qi = qi
            star_pi = pi
            qi += 1
        elif qi < n_q and fnmatchcase(path_parts[pi], pat_parts[qi]):
            pi += 1
            qi += 1
        elif star_qi != -1:
            star_pi += 1
            pi = star_pi
            qi = star_qi + 1
        else:
            return False
    while qi < n_q and pat_parts[qi] == "**":
        qi += 1
    return qi == n_q


def is_excluded_path(rel_path: str, exclude: tuple[str, ...]) -> bool:
    """Return True if `rel_path` matches any glob pattern in `exclude` (`**` matches 0+ dirs)."""
    norm_path = rel_path.replace("\\", "/").strip("/")
    path_parts = tuple(norm_path.split("/")) if norm_path else ()
    for pat in exclude:
        norm_pat = pat.replace("\\", "/").strip("/")
        if not norm_pat:
            continue
        if "**" in norm_pat:
            if _match_glob_parts(path_parts, tuple(norm_pat.split("/"))):
                return True
        elif fnmatchcase(norm_path, norm_pat):
            return True
    return False


_NULLISH = (
    r"(?:null|nil|None|undefined|nullptr|NULL|address\(0\)|address\(0x0\)|0|0n|false|true"
    r"|\"\"|''|``)"
)
_TRIVIAL_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(rf"^\(*\s*[\w.\[\]]+(?:\(\))?\s*(?:!==|===|!=|==|is not|is)\s*{_NULLISH}\s*\)*$"),
    re.compile(rf"^\(*\s*{_NULLISH}\s*(?:!==|===|!=|==)\s*[\w.\[\]]+(?:\(\))?\s*\)*$"),
    re.compile(r"^\(*\s*isinstance\([^)]*\)\s*\)*$"),
    re.compile(r"^\(*\s*typeof\s+[\w.]+\s*(?:!==|===|!=|==)\s*['\"<]\w+['\">]\s*\)*$"),
    re.compile(r"^\(*\s*(?:true|false|True|False|TRUE|FALSE)\s*\)*$"),
)
# A predicate must state a relation: a comparison, membership, implication, quantifier or
# boolean combination; or be a predicate call that takes at least one argument.
_RELATION_RE = re.compile(
    r"==|!=|<=|>=|<|>|=>|~=|\bin\b|\bis\b|\band\b|\bor\b|&&|\|\||\bforall\b|\bexists\b|\bimplies\b"
    r"|\\in\b|\\notin\b|\\subseteq\b|\\A\b|\\E\b|/\\|\\/|[∀∃≤≥≠∈∉⊆→↔∧∨]|\bBETWEEN\b|\bLIKE\b"
)
_BARE_NAME_RE = re.compile(r"\(*\s*[*&]?(?:[\w$]+(?:\.|->|::))*[\w$]+(?:\(\))?\s*\)*")
_CALL_WITH_ARGS_RE = re.compile(r"[\w\]>!]\s*\(\s*[^)\s]")


def is_boilerplate_predicate(expr: str) -> bool:
    """Return True for trivial null/type/truthiness guards that carry no invariant content."""
    stripped = expr.strip()
    if len(stripped) < MIN_EXPR_LEN or len(stripped) > MAX_EXPR_LEN:
        return True
    probe = stripped
    while probe.startswith(("!", "not ")):
        probe = probe[1:].lstrip() if probe.startswith("!") else probe[4:].lstrip()
    if _BARE_NAME_RE.fullmatch(probe):
        return True
    for pat in _TRIVIAL_PATTERNS:
        if pat.match(probe):
            return True
    if _RELATION_RE.search(probe):
        return False
    return not _CALL_WITH_ARGS_RE.search(probe)
