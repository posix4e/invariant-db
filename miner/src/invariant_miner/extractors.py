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
import re
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path

from invariant_miner.lexing import (
    MASK_SPECS,
    SCOPE_PROPERTY,
    SCOPE_TEST,
    ParsedSource,
    has_grammar,
    is_balanced,
    iter_nodes,
    mask_text,
    match_bracket,
    parse_source,
    split_top_level,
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

MIN_EXPR_LEN = 4
MAX_EXPR_LEN = 600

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


@dataclass
class _Capture:
    """One extracted predicate before record construction."""

    start: int  # byte offset of the first character of the construct
    end: int  # byte offset one past its last character
    raw: str  # display text of the construct (condition only, messages dropped)
    cond: str  # the condition/expression that carries the relation
    prefix: str = ""  # prepended to the normalized condition (e.g. "requires ")
    negate: bool = False  # early-exit guard: the invariant is the negated condition
    kind: str | None = None  # fixed source_kind, else derived from scope
    property_only: bool = False  # keep only inside a property-test scope


def _one_line(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _strip_parens(text: str) -> str:
    out = text.strip()
    while out.startswith("(") and out.endswith(")") and is_balanced(out[1:-1]):
        out = out[1:-1].strip()
    return out


def _side(text: str) -> str:
    text = text.strip()
    if re.search(r"==|!=|&&|\|\||\band\b|\bor\b|[<>]=?\s", text) and not (
        text.startswith("(") and text.endswith(")") and is_balanced(text[1:-1])
    ):
        return f"({text})"
    return text


# --------------------------------------------------------------------------------------
# Assertion calls and macros
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _CallSpec:
    pattern: re.Pattern[bytes]
    op: str | None = None  # binary relation for two-argument forms
    negate: bool = False
    property_only: bool = False


def _spec(pattern: bytes, op: str | None = None, **kwargs: bool) -> _CallSpec:
    return _CallSpec(re.compile(pattern), op, **kwargs)


_RUST_ASSERT = rb"\b(?:debug_assert|assert|prop_assert)"
_SOL_NB = rb"(?<![\w.])"
_JS_NB = rb"(?<![\w.$])"
_C_NB = rb"(?<![\w.>])"

_CALL_SPECS: dict[str, tuple[_CallSpec, ...]] = {
    "Rust": (
        _spec(_RUST_ASSERT + rb"!\s*\("),
        _spec(_RUST_ASSERT + rb"_eq!\s*\(", "=="),
        _spec(_RUST_ASSERT + rb"_ne!\s*\(", "!="),
        _spec(rb"\b(?:anyhow::)?ensure!\s*\("),
        _spec(rb"\brequire!\s*\("),
        _spec(rb"\brequire(?:_keys)?_eq!\s*\(", "=="),
        _spec(rb"\brequire(?:_keys)?_neq!\s*\(", "!="),
        _spec(rb"\brequire_gt!\s*\(", ">"),
        _spec(rb"\brequire_gte!\s*\(", ">="),
    ),
    "Solidity": (
        _spec(_SOL_NB + rb"(?:require|assert)\s*\("),
        _spec(_SOL_NB + rb"assertEq(?:Decimal)?\s*\(", "==", property_only=True),
        _spec(_SOL_NB + rb"assertNotEq\s*\(", "!=", property_only=True),
        _spec(_SOL_NB + rb"assertLt\s*\(", "<", property_only=True),
        _spec(_SOL_NB + rb"assertLe\s*\(", "<=", property_only=True),
        _spec(_SOL_NB + rb"assertGt\s*\(", ">", property_only=True),
        _spec(_SOL_NB + rb"assertGe\s*\(", ">=", property_only=True),
        _spec(_SOL_NB + rb"assertApproxEq(?:Abs|Rel)\s*\(", "~=", property_only=True),
        _spec(_SOL_NB + rb"assertTrue\s*\(", property_only=True),
        _spec(_SOL_NB + rb"assertFalse\s*\(", negate=True, property_only=True),
    ),
    "JavaScript": (
        _spec(_JS_NB + rb"(?:assert|invariant|console\.assert|assert\.ok)\s*\("),
        _spec(_JS_NB + rb"assert\.(?:strictEqual|deepStrictEqual|equal|deepEqual)\s*\(", "=="),
        _spec(
            _JS_NB + rb"assert\.(?:notStrictEqual|notDeepStrictEqual|notEqual|notDeepEqual)\s*\(",
            "!=",
        ),
    ),
    "Java": (
        _spec(rb"\b(?:Preconditions\.)?(?:checkArgument|checkState)\s*\("),
        _spec(rb"\bValidate\.(?:isTrue|validState)\s*\("),
        _spec(rb"\bAssert\.(?:isTrue|state)\s*\("),
    ),
    "C": (
        _spec(
            _C_NB
            + rb"(?:assert|Assert|D_ASSERT|DCHECK|CHECK|BOOST_ASSERT|CCF_ASSERT|ceph_assert|VERIFY"
            rb"|DEBUG_ASSERT|RAFT_ASSERT|LEDGER_ASSERT|AssertArg|AssertState)\s*\("
        ),
        _spec(_C_NB + rb"D?CHECK_EQ\s*\(", "=="),
        _spec(_C_NB + rb"D?CHECK_NE\s*\(", "!="),
        _spec(_C_NB + rb"D?CHECK_LT\s*\(", "<"),
        _spec(_C_NB + rb"D?CHECK_LE\s*\(", "<="),
        _spec(_C_NB + rb"D?CHECK_GT\s*\(", ">"),
        _spec(_C_NB + rb"D?CHECK_GE\s*\(", ">="),
    ),
    "Zig": (_spec(rb"(?<![\w.])(?:std\.debug\.)?assert\s*\("),),
}
_CALL_SPECS["TypeScript"] = _CALL_SPECS["JavaScript"]
_CALL_SPECS["C++"] = _CALL_SPECS["C"]

_DEF_BEFORE = re.compile(rb"(?:\bfunction|\bfn|\bdef|#\s*define|\bmacro_rules!)\s*$")


def _calls(ps: ParsedSource, language: str) -> list[_Capture]:
    caps: list[_Capture] = []
    masked = ps.masked
    for spec in _CALL_SPECS.get(language, ()):
        for m in spec.pattern.finditer(masked):
            open_idx = m.end() - 1
            close_idx = match_bracket(masked, open_idx, limit=open_idx + 4000)
            if close_idx is None:
                continue
            line_start = masked.rfind(b"\n", 0, m.start()) + 1
            if _DEF_BEFORE.search(masked[line_start : m.start()]):
                continue
            arg_spans = split_top_level(masked, open_idx + 1, close_idx)
            args = [ps.text(a, b).strip() for a, b in arg_spans]
            args = [a for a in args if a]
            callee = ps.text(m.start(), open_idx).strip()
            if spec.op is not None:
                if len(args) < 2:
                    continue
                cond = f"{_side(args[0])} {spec.op} {_side(args[1])}"
                raw = f"{callee}({args[0]}, {args[1]})"
            else:
                if not args:
                    continue
                cond = args[0]
                raw = f"{callee}({args[0]})"
            caps.append(
                _Capture(
                    start=m.start(),
                    end=close_idx + 1,
                    raw=raw,
                    cond=cond,
                    negate=spec.negate,
                    property_only=spec.property_only,
                )
            )
    return caps


# --------------------------------------------------------------------------------------
# Early-exit guards (tree based)
# --------------------------------------------------------------------------------------

_GO_ERRISH = re.compile(
    rb"\b(?:err|Err\w*|\w*Error\w*|errors\.\w+|fmt\.Errorf|status\.Errorf?|codes\.\w+)\b"
)
_GO_PANIC = re.compile(rb"^(?:panic|log\.(?:Fatal|Panic)\w*|\w+\.Fatal\w*)\s*\(")
_GO_ERR_WORD = re.compile(rb"\berr\b|\bok\b")
_RUST_EXIT_MACRO = re.compile(rb"^(?:\w+::)*(bail|panic|unreachable|abort)!")
_MAX_GUARD_BODY_STMTS = 3


def _named(node):  # type: ignore[no-untyped-def]
    return [c for c in node.named_children if "comment" not in c.type]


def _block_stmts(node):  # type: ignore[no-untyped-def]
    """Statements of a block-like node (unwrapping Go's `statement_list`)."""
    kids = _named(node)
    if len(kids) == 1 and kids[0].type == "statement_list":
        kids = _named(kids[0])
    return kids


def _unwrap_stmt(node):  # type: ignore[no-untyped-def]
    while node.type in ("expression_statement", "statement") and node.named_child_count == 1:
        node = node.named_children[0]
    return node


_HANDLER_TYPES = frozenset({"catch_clause", "except_clause", "except_group_clause"})
_HANDLER_SCAN_STOP = frozenset(
    {
        "function_declaration",
        "function_definition",
        "method_declaration",
        "method_definition",
        "arrow_function",
        "function_expression",
        "class_declaration",
        "class_definition",
    }
)


def _inside_error_handler(node) -> bool:  # type: ignore[no-untyped-def]
    """True when `node` sits in a catch/except block of its own function."""
    cur = node.parent
    while cur is not None:
        if cur.type in _HANDLER_TYPES:
            return True
        if cur.type in _HANDLER_SCAN_STOP:
            return False
        cur = cur.parent
    return False


def _guards(ps: ParsedSource, language: str) -> list[_Capture]:
    """Capture `if cond <exit>` guards; the invariant is the negation of `cond`."""
    if ps.root is None:
        return []
    src = ps.src
    caps: list[_Capture] = []
    if_type = "if_expression" if language == "Rust" else "if_statement"

    for node in iter_nodes(ps.root, frozenset({if_type})):
        if language == "Solidity":
            kids = _named(node)
            if len(kids) != 2:
                continue
            cond_node, body = kids
        else:
            cond_node = node.child_by_field_name("condition")
            body = node.child_by_field_name("consequence")
            if cond_node is None or body is None:
                continue
            if node.child_by_field_name("alternative") is not None:
                continue
            if any(c.type in ("elif_clause", "else_clause") for c in node.children):
                continue
            if node.child_by_field_name("initializer") is not None and language == "Go":
                continue
        if cond_node.type in ("let_condition", "let_chain"):
            continue
        if _inside_error_handler(node):
            continue

        body_u = _unwrap_stmt(body)
        if body_u.type in ("block", "statement_block", "block_statement", "compound_statement"):
            stmts = _block_stmts(body_u)
            if not stmts or len(stmts) > _MAX_GUARD_BODY_STMTS:
                continue
            last = _unwrap_stmt(stmts[-1])
        else:
            last = body_u
        last_text = src[last.start_byte : min(last.end_byte, last.start_byte + 240)]

        action: str | None = None
        if language == "Rust":
            if last.type == "return_expression" and b"Err" in last_text[:120]:
                action = "{ return Err }"
            elif last.type == "macro_invocation":
                mm = _RUST_EXIT_MACRO.match(last_text)
                if mm:
                    action = "{ " + mm.group(1).decode() + "! }"
        elif language == "Go":
            if last.type == "return_statement" and _GO_ERRISH.search(last_text):
                action = "{ return err }"
            elif _GO_PANIC.match(last_text):
                action = "{ panic }"
        elif language in ("Java", "TypeScript", "TSX", "JavaScript"):
            action = "throw" if last.type == "throw_statement" else None
        elif language == "Python":
            action = ": raise" if last.type == "raise_statement" else None
        elif language == "Solidity" and (
            last.type == "revert_statement" or last_text.startswith(b"revert")
        ):
            action = "revert"
        if action is None:
            continue

        cond_text = _strip_parens(ps.text(cond_node.start_byte, cond_node.end_byte))
        if language == "Go" and _GO_ERR_WORD.search(cond_text.encode()):
            continue
        if language in ("Rust", "Go", "Python"):
            raw = (
                f"if {cond_text}{action}" if action.startswith(":") else f"if {cond_text} {action}"
            )
        else:
            raw = f"if ({cond_text}) {action}"
        caps.append(
            _Capture(
                start=node.start_byte, end=cond_node.end_byte, raw=raw, cond=cond_text, negate=True
            )
        )
    return caps


def _assert_statements(ps: ParsedSource) -> list[_Capture]:
    """`assert cond[, msg]` / `assert cond : msg;` statements (Python, Java)."""
    caps: list[_Capture] = []
    if ps.root is None:
        return caps
    for node in iter_nodes(ps.root, frozenset({"assert_statement"})):
        kids = _named(node)
        if not kids:
            continue
        cond = ps.text(kids[0].start_byte, kids[0].end_byte)
        caps.append(
            _Capture(start=node.start_byte, end=kids[0].end_byte, raw=f"assert {cond}", cond=cond)
        )
    return caps


_JS_PROP_CALLEE = re.compile(rb"^(?:fc\.(?:property|asyncProperty)|(?:test|it)\.prop)$")
_EXPECT_RE = re.compile(rb"(?<![\w.$])expect\s*\(")
_EXPECT_MATCHER = re.compile(
    rb"\s*(\.\s*not)?\s*\.\s*(toBe|toEqual|toStrictEqual|toBeLessThan|toBeLessThanOrEqual"
    rb"|toBeGreaterThan|toBeGreaterThanOrEqual|toBeCloseTo|toContain|toContainEqual)\s*\("
)
_EXPECT_OPS = {
    b"toBe": ("==", "!="),
    b"toEqual": ("==", "!="),
    b"toStrictEqual": ("==", "!="),
    b"toBeCloseTo": ("~=", "!~="),
    b"toBeLessThan": ("<", ">="),
    b"toBeLessThanOrEqual": ("<=", ">"),
    b"toBeGreaterThan": (">", "<="),
    b"toBeGreaterThanOrEqual": (">=", "<"),
    b"toContain": ("contains", "not contains"),
    b"toContainEqual": ("contains", "not contains"),
}


def _js_property_bodies(ps: ParsedSource) -> list[_Capture]:
    """Properties stated as the return value of an `fc.property` callback, and `expect` chains."""
    caps: list[_Capture] = []
    if ps.root is None:
        return caps
    src = ps.src
    for node in iter_nodes(ps.root, frozenset({"call_expression"})):
        fn = node.child_by_field_name("function")
        if fn is None or fn.end_byte - fn.start_byte > 24:
            continue
        if not _JS_PROP_CALLEE.match(src[fn.start_byte : fn.end_byte]):
            continue
        args = node.child_by_field_name("arguments")
        if args is None:
            continue
        callbacks = [
            c
            for c in _named(args)
            if c.type in ("arrow_function", "function_expression", "function")
        ]
        if not callbacks:
            continue
        body = callbacks[-1].child_by_field_name("body")
        if body is None:
            continue
        if body.type != "statement_block":
            expr = ps.text(body.start_byte, body.end_byte)
            caps.append(
                _Capture(
                    start=body.start_byte,
                    end=body.end_byte,
                    raw=f"property => {expr}",
                    cond=expr,
                    kind="property_test",
                )
            )
            continue
        for stmt in _named(body):
            if stmt.type != "return_statement":
                continue
            kids = _named(stmt)
            if not kids:
                continue
            expr = ps.text(kids[0].start_byte, kids[0].end_byte)
            caps.append(
                _Capture(
                    start=stmt.start_byte,
                    end=kids[0].end_byte,
                    raw=f"property => return {expr}",
                    cond=expr,
                    kind="property_test",
                )
            )

    masked = ps.masked
    for m in _EXPECT_RE.finditer(masked):
        open_idx = m.end() - 1
        close_idx = match_bracket(masked, open_idx, limit=open_idx + 2000)
        if close_idx is None:
            continue
        mm = _EXPECT_MATCHER.match(masked, close_idx + 1)
        if not mm:
            continue
        open2 = mm.end() - 1
        close2 = match_bracket(masked, open2, limit=open2 + 2000)
        if close2 is None:
            continue
        actual = ps.text(open_idx + 1, close_idx).strip()
        expected_spans = split_top_level(masked, open2 + 1, close2)
        expected = ps.text(*expected_spans[0]).strip() if expected_spans else ""
        if not actual or not expected:
            continue
        pos, neg = _EXPECT_OPS[mm.group(2)]
        op = neg if mm.group(1) else pos
        matcher = ps.text(close_idx + 1, open2).strip()
        caps.append(
            _Capture(
                start=m.start(),
                end=close2 + 1,
                raw=f"expect({actual}){matcher}({expected})",
                cond=f"{_side(actual)} {op} {_side(expected)}",
                property_only=True,
            )
        )
    return caps


# --------------------------------------------------------------------------------------
# Specification clauses (Verus, Dafny)
# --------------------------------------------------------------------------------------

_VERUS_KEYS = ("requires", "ensures", "invariant", "recommends")
_VERUS_STOPS = (
    "requires",
    "ensures",
    "invariant",
    "invariant_except_break",
    "recommends",
    "decreases",
    "opens_invariants",
    "no_unwind",
    "returns",
    "via",
    "when",
)
_DAFNY_KEYS = ("requires", "ensures", "invariant")
_DAFNY_STOPS = (
    "requires",
    "ensures",
    "invariant",
    "decreases",
    "modifies",
    "reads",
    "returns",
    "yields",
    "method",
    "function",
    "lemma",
    "predicate",
    "class",
    "datatype",
    "module",
    "ghost",
    "static",
    "const",
    "var",
    "while",
    "for",
    "import",
    "type",
    "trait",
    "newtype",
    "opaque",
    "least",
    "greatest",
    "twostate",
    "iterator",
    "constructor",
    "by",
)
_EXPR_BRACE_WORDS = frozenset(
    {"in", "then", "else", "return", "match", "set", "map", "iset", "imap"}
)
_CLAUSE_SCAN_LIMIT = 3000
_EXPR_BLOCK_KW = re.compile(rb"(?:match|if|else)\b")
_FN_BEFORE = re.compile(rb"\b(?:fn|function|method|predicate|lemma|def)\s+$")


def _trim_span(code: bytes, a: int, b: int) -> tuple[int, int]:
    """Shrink a byte span past leading/trailing whitespace and trailing commas."""
    while a < b and code[a] in b" \t\r\n":
        a += 1
    while b > a and code[b - 1] in b" \t\r\n,":
        b -= 1
    return a, b


def _is_body_brace(masked: bytes, i: int) -> bool:
    """Heuristic: does the `{` at `i` open a body (True) or belong to the expression (False)?"""
    if masked[i + 1 : i + 2] == b":":
        return False  # Dafny/Verus attribute `{:trigger ..}`
    j = i - 1
    while j >= 0 and masked[j] in b" \t":
        j -= 1
    if j < 0 or masked[j] == 0x0A:
        return True  # first token on its line
    prev = masked[j : j + 1]
    if prev == b",":
        return True
    if prev.isalnum() or prev in (b"_", b")", b"]"):
        k = j
        while k >= 0 and (masked[k : k + 1].isalnum() or masked[k : k + 1] == b"_"):
            k -= 1
        word = masked[k + 1 : j + 1].decode("ascii", errors="replace")
        if word in _EXPR_BRACE_WORDS:
            return False
        return not word[:1].isupper()  # `Name { .. }` is a struct literal
    return False


def _clauses(
    ps: ParsedSource,
    keys: tuple[str, ...],
    stops: tuple[str, ...],
    *,
    comma_lists: bool,
) -> list[_Capture]:
    masked = ps.masked
    key_re = re.compile(rb"(?<![\w.:#!$])(" + "|".join(keys).encode() + rb")\b(?![!:=,;)\]])")
    stop_re = re.compile(rb"(?<![\w.:#!$])(?:" + "|".join(stops).encode() + rb")\b")
    caps: list[_Capture] = []
    n = len(masked)
    for m in key_re.finditer(masked):
        kw = m.group(1).decode()
        if _FN_BEFORE.search(masked, max(0, m.start() - 12), m.start()):
            continue  # a function or method that happens to be named like a clause keyword
        i = m.end()
        while i < n and masked[i] in b" \t\r\n":
            i += 1
        if i >= n:
            continue
        if masked[i : i + 1] == b"(" and comma_lists:
            # legacy call syntax: requires(a); / requires([a, b]);
            close = match_bracket(masked, i, limit=i + _CLAUSE_SCAN_LIMIT)
            tail = masked[close + 1 : close + 3].lstrip() if close is not None else b""
            if close is not None and tail.startswith(b";"):
                inner_a, inner_b = i + 1, close
                if masked[inner_a:inner_b].lstrip().startswith(b"["):
                    lb = masked.index(b"[", inner_a)
                    rb_ = match_bracket(masked, lb, limit=close)
                    if rb_ is not None:
                        inner_a, inner_b = lb + 1, rb_
                for a, b in split_top_level(masked, inner_a, inner_b):
                    a, b = _trim_span(ps.code, a, b)
                    text = ps.text(a, b)
                    if text:
                        caps.append(
                            _Capture(
                                a, b, f"{kw} {text}", text, prefix=f"{kw} ", kind="formal_spec"
                            )
                        )
                continue
        start = i
        depth = 0
        end = None
        expr_block = False  # a `match`/`if`/`else` was seen: the next `{` is an expression
        limit = min(n, start + _CLAUSE_SCAN_LIMIT)
        while i < limit:
            ch = masked[i]
            if (
                ch in (0x6D, 0x69, 0x65)
                and _EXPR_BLOCK_KW.match(masked, i)
                and not (masked[i - 1 : i].isalnum() or masked[i - 1 : i] == b"_")
            ):
                expr_block = True
            if ch in b"([":
                depth += 1
            elif ch in b")]":
                if depth == 0:
                    end = i
                    break
                depth -= 1
            elif ch == 0x7B:  # {
                if depth == 0 and not expr_block and _is_body_brace(masked, i):
                    end = i
                    break
                close = match_bracket(masked, i, limit=limit)
                if close is None:
                    break
                expr_block = False
                i = close
            elif ch == 0x7D:  # }
                if depth == 0:
                    end = i
                    break
            elif (
                ch == 0x3B
                and depth == 0
                or depth == 0
                and (ch == 0x5F or 0x61 <= ch <= 0x7A)
                and stop_re.match(masked, i)
            ):  # ;
                end = i
                break
            i += 1
        if end is None or end <= start:
            continue
        spans = split_top_level(masked, start, end) if comma_lists else [(start, end)]
        for a, b in spans:
            a, b = _trim_span(ps.code, a, b)
            text = ps.text(a, b)
            if not text:
                continue
            caps.append(_Capture(a, b, f"{kw} {text}", text, prefix=f"{kw} ", kind="formal_spec"))
    return caps


# --------------------------------------------------------------------------------------
# TLA+, Certora CVL, Lean, SQL
# --------------------------------------------------------------------------------------

_TLA_DEF_RE = re.compile(
    rb"^[ \t]*([A-Za-z_][A-Za-z0-9_]*)[ \t]*(\([^)\n]*\))?[ \t]*==", re.MULTILINE
)
_TLA_INV_NAME = re.compile(
    r"Inv|Safe|TypeOK|Consist|Agree|Valid|Mutex|Mutual|Correct|Integrity|Monoton|Unique|AtMost"
    r"|Lineariz|Durab|Atomic|Serializ|Isolat|Conserv|NoDouble|OneLeader|Exclusion|Coherent"
)
_TLA_STOP_LINE = re.compile(
    rb"^[ \t]*(?:-{4,}|={4,}|(?:THEOREM|ASSUME|ASSUMPTION|AXIOM|LEMMA|COROLLARY|PROPOSITION"
    rb"|VARIABLES?|CONSTANTS?|INSTANCE|LOCAL|RECURSIVE|EXTENDS|PROOF|BY|OBVIOUS|OMITTED|<\d+>)\b)",
    re.MULTILINE,
)


def _tla(ps: ParsedSource) -> list[_Capture]:
    masked = ps.masked
    defs = list(_TLA_DEF_RE.finditer(masked))
    caps: list[_Capture] = []
    for idx, m in enumerate(defs):
        name = m.group(1).decode()
        if not _TLA_INV_NAME.search(name):
            continue
        body_start = m.end()
        body_end = defs[idx + 1].start() if idx + 1 < len(defs) else len(masked)
        stop = _TLA_STOP_LINE.search(masked, body_start, body_end)
        if stop:
            body_end = stop.start()
        body = _one_line(ps.text(body_start, body_end))
        if not body:
            continue
        head = name + (m.group(2).decode() if m.group(2) else "")
        end = body_start + len(ps.masked[body_start:body_end].rstrip())
        caps.append(
            _Capture(
                start=m.start(1),
                end=end,
                raw=f"{head} == {body}",
                cond=body,
                prefix=f"{head} == ",
                kind="formal_spec",
            )
        )
    return caps


_CVL_INV_RE = re.compile(rb"(?<![\w.])invariant\s+([A-Za-z_]\w*)\s*\(")
_CVL_RULE_RE = re.compile(rb"(?<![\w.])rule\s+([A-Za-z_]\w*)\b")
_CVL_ASSERT_RE = re.compile(rb"(?<![\w.])assert\b")


def _certora(ps: ParsedSource) -> list[_Capture]:
    masked = ps.masked
    n = len(masked)
    caps: list[_Capture] = []
    for m in _CVL_INV_RE.finditer(masked):
        open_idx = m.end() - 1
        close = match_bracket(masked, open_idx, limit=open_idx + 1000)
        if close is None:
            continue
        i = close + 1
        depth = 0
        end = None
        while i < min(n, close + _CLAUSE_SCAN_LIMIT):
            ch = masked[i]
            if ch in b"([":
                depth += 1
            elif ch in b")]":
                depth -= 1
            elif depth == 0 and ch in b";{":
                end = i
                break
            i += 1
        if end is None:
            continue
        expr = _one_line(ps.text(close + 1, end))
        expr = re.sub(r"\s+filtered$", "", expr)
        if not expr:
            continue
        name = m.group(1).decode()
        params = _one_line(ps.text(open_idx, close + 1))
        caps.append(
            _Capture(
                start=m.start(),
                end=end,
                raw=f"invariant {name}{params} {expr}",
                cond=expr,
                prefix=f"invariant {name}: ",
                kind="formal_spec",
            )
        )
    for m in _CVL_RULE_RE.finditer(masked):
        brace = masked.find(b"{", m.end(), m.end() + 600)
        if brace == -1:
            continue
        # skip a `filtered { ... }` block before the rule body
        head = masked[m.end() : brace]
        if b";" in head:
            continue
        if b"filtered" in head:
            fclose = match_bracket(masked, brace, limit=brace + 2000)
            if fclose is None:
                continue
            brace = masked.find(b"{", fclose + 1, fclose + 200)
            if brace == -1:
                continue
        close = match_bracket(masked, brace, limit=brace + 20000)
        if close is None:
            continue
        name = m.group(1).decode()
        for am in _CVL_ASSERT_RE.finditer(masked, brace, close):
            j = am.end()
            depth = 0
            end = None
            while j < close:
                ch = masked[j]
                if ch in b"([{":
                    depth += 1
                elif ch in b")]}":
                    depth -= 1
                elif depth == 0 and ch == 0x3B:
                    end = j
                    break
                j += 1
            if end is None:
                continue
            a, b = _trim_span(masked, am.end(), end)
            if masked[a : a + 1] == b"(" and match_bracket(masked, a, limit=end) == b - 1:
                a, b = a + 1, b - 1
            first = split_top_level(masked, a, b)[0]
            expr = _strip_parens(_one_line(ps.text(*first)))
            if not expr:
                continue
            caps.append(
                _Capture(
                    start=am.start(),
                    end=end,
                    raw=f"rule {name}: assert {expr}",
                    cond=expr,
                    prefix=f"rule {name}: assert ",
                    kind="formal_spec",
                )
            )
    return caps


_LEAN_DECL_RE = re.compile(
    rb"^[ \t]*(?:@\[[^\]\n]*\][ \t]*)?(?:private |protected )?(theorem|lemma)\s+([^\s:({\[]+)",
    re.MULTILINE,
)
_LEAN_NAME = re.compile(
    r"inv|conserv|safe|nonneg|bound|valid|agree|roundtrip|monoton|exclusive|unique|preserv",
    re.IGNORECASE,
)


def _lean(ps: ParsedSource) -> list[_Capture]:
    masked = ps.masked
    caps: list[_Capture] = []
    for m in _LEAN_DECL_RE.finditer(masked):
        name = m.group(2).decode("utf-8", errors="replace")
        if not _LEAN_NAME.search(name):
            continue
        end = masked.find(b":=", m.end(), m.end() + 1500)
        if end == -1:
            continue
        stmt = _one_line(ps.text(m.start(1), end))
        colon = stmt.find(":")
        cond = stmt[colon + 1 :].strip() if colon != -1 else stmt
        if not cond:
            continue
        caps.append(
            _Capture(
                start=m.start(1),
                end=end,
                raw=stmt,
                cond=cond,
                prefix=f"theorem {name} : ",
                kind="formal_spec",
            )
        )
    return caps


_SQL_HEAD_RE = re.compile(
    rb"\b(CHECK|UNIQUE|EXCLUDE\s+USING\s+\w+|FOREIGN\s+KEY)\s*\(", re.IGNORECASE
)
_SQL_REFS_RE = re.compile(rb"\s*REFERENCES\s+[\w.\"`\[\]]+\s*\(", re.IGNORECASE)
_SQL_FK_ACTIONS_RE = re.compile(
    rb"(?:\s+ON\s+(?:DELETE|UPDATE)\s+(?:CASCADE|RESTRICT|SET\s+NULL|SET\s+DEFAULT|NO\s+ACTION))+",
    re.IGNORECASE,
)
_SQL_WHERE_RE = re.compile(rb"\s*WHERE\s*\(", re.IGNORECASE)


def _sql(ps: ParsedSource) -> list[_Capture]:
    masked = ps.masked
    caps: list[_Capture] = []
    for m in _SQL_HEAD_RE.finditer(masked):
        open_idx = m.end() - 1
        close = match_bracket(masked, open_idx, limit=open_idx + 3000)
        if close is None:
            continue
        end = close + 1
        head = re.sub(rb"\s+", b" ", m.group(1)).upper()
        if head.startswith(b"FOREIGN"):
            rm = _SQL_REFS_RE.match(masked, end)
            if rm is None:
                continue
            rclose = match_bracket(masked, rm.end() - 1, limit=rm.end() + 1000)
            if rclose is None:
                continue
            end = rclose + 1
            am = _SQL_FK_ACTIONS_RE.match(masked, end)
            if am:
                end = am.end()
        elif head.startswith(b"EXCLUDE"):
            wm = _SQL_WHERE_RE.match(masked, end)
            if wm:
                wclose = match_bracket(masked, wm.end() - 1, limit=wm.end() + 1000)
                if wclose is not None:
                    end = wclose + 1
        text = _one_line(ps.text(m.start(), end))
        inner = _one_line(ps.text(open_idx + 1, close))
        if not inner:
            continue
        caps.append(_Capture(start=m.start(), end=end, raw=text, cond=text, kind="sql_constraint"))
    return caps


# --------------------------------------------------------------------------------------
# Driver
# --------------------------------------------------------------------------------------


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
