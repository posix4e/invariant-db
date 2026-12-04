"""Imperative-language extractors: assertions, early-exit guards, and JS property tests."""

from __future__ import annotations

import re
from dataclasses import dataclass

from tree_sitter import Node

from invariant_miner.extractors.common import _Capture, _side, _strip_parens
from invariant_miner.lexing import ParsedSource, iter_nodes, match_bracket, split_top_level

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


def _named(node: Node) -> list[Node]:
    return [c for c in node.named_children if "comment" not in c.type]


def _block_stmts(node: Node) -> list[Node]:
    """Statements of a block-like node (unwrapping Go's `statement_list`)."""
    kids = _named(node)
    if len(kids) == 1 and kids[0].type == "statement_list":
        kids = _named(kids[0])
    return kids


def _unwrap_stmt(node: Node) -> Node:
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


def _inside_error_handler(node: Node) -> bool:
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
