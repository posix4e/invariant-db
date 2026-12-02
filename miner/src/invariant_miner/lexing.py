"""Source masking, scope detection and balanced-delimiter scanning shared by all extractors.

Extraction works on two views of a file:

* the original bytes, from which predicate text is sliced, and
* a *masked* copy in which comments and string/char literals are blanked out (newlines kept),
  so that keyword searches and bracket matching cannot be confused by brackets or keywords
  inside literals.

For mainstream languages the mask and the test/property scopes come from a tree-sitter parse.
Specification languages without a packaged grammar use a small configurable masker.
"""

from __future__ import annotations

import bisect
import importlib
import re
import warnings
from collections.abc import Iterator
from dataclasses import dataclass, field
from functools import cache

from tree_sitter import Language, Node, Parser

# language label -> (python module, factory attribute)
_GRAMMARS: dict[str, tuple[str, str]] = {
    "Rust": ("tree_sitter_rust", "language"),
    "TypeScript": ("tree_sitter_typescript", "language_typescript"),
    "TSX": ("tree_sitter_typescript", "language_tsx"),
    "JavaScript": ("tree_sitter_javascript", "language"),
    "Python": ("tree_sitter_python", "language"),
    "Go": ("tree_sitter_go", "language"),
    "Java": ("tree_sitter_java", "language"),
    "C": ("tree_sitter_c", "language"),
    "C++": ("tree_sitter_cpp", "language"),
    "Solidity": ("tree_sitter_solidity", "language"),
    "Zig": ("tree_sitter_zig", "language"),
}

_OPAQUE_TYPES = frozenset(
    {
        "string",
        "string_literal",
        "raw_string_literal",
        "interpreted_string_literal",
        "template_string",
        "char_literal",
        "character_literal",
        "rune_literal",
        "text_block",
        "regex",
        "multiline_string",
        "concatenated_string",
        "hex_string_literal",
        "unicode_string_literal",
    }
)

_OPEN = {ord("("): ord(")"), ord("["): ord("]"), ord("{"): ord("}")}
_CLOSE = frozenset(_OPEN.values())

SCOPE_TEST = "test"
SCOPE_PROPERTY = "property"


def has_grammar(language: str) -> bool:
    """Return True when a tree-sitter grammar is packaged for `language`."""
    return language in _GRAMMARS


@cache
def _parser(grammar: str) -> Parser:
    module_name, factory = _GRAMMARS[grammar]
    module = importlib.import_module(module_name)
    with warnings.catch_warnings():
        # some grammar wheels still hand back a raw pointer, which tree-sitter deprecates
        warnings.simplefilter("ignore", DeprecationWarning)
        return Parser(Language(getattr(module, factory)()))


def _is_opaque(node_type: str) -> bool:
    return "comment" in node_type or node_type in _OPAQUE_TYPES


def _blank(buf: bytearray, start: int, end: int) -> None:
    for i in range(start, end):
        if buf[i] != 0x0A:
            buf[i] = 0x20


@dataclass
class ParsedSource:
    """A source file with its masked view, line index and test/property scopes."""

    src: bytes
    masked: bytes
    code: bytes = b""  # original bytes with comments blanked (string literals intact)
    scopes: list[tuple[int, int, str]] = field(default_factory=list)
    root: Node | None = None
    _line_starts: list[int] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.code:
            self.code = self.src
        starts = [0]
        find = self.src.find
        pos = find(b"\n")
        while pos != -1:
            starts.append(pos + 1)
            pos = find(b"\n", pos + 1)
        self._line_starts = starts

    def line_of(self, offset: int) -> int:
        """1-based line number of a byte offset."""
        return bisect.bisect_right(self._line_starts, offset)

    def text(self, start: int, end: int) -> str:
        """Text of a byte span with comments removed and string literals intact."""
        return self.code[start:end].decode("utf-8", errors="replace")

    def lines(self, first: int, last: int) -> str:
        """Original text of the 1-based inclusive line range, clamped to the file."""
        first = max(1, first)
        last = min(len(self._line_starts), last)
        start = self._line_starts[first - 1]
        end = self._line_starts[last] if last < len(self._line_starts) else len(self.src)
        return self.src[start:end].decode("utf-8", errors="replace").rstrip("\n")

    def scope_at(self, offset: int) -> str | None:
        """Innermost-wins scope lookup: a property scope overrides an enclosing test scope."""
        result: str | None = None
        for start, end, kind in self.scopes:
            if start <= offset < end:
                if kind == SCOPE_PROPERTY:
                    return SCOPE_PROPERTY
                result = kind
        return result


_RUST_TEST_ATTR = re.compile(
    rb"cfg\s*\(\s*(?:all\s*\(\s*)?test\b|#\s*\[\s*(?:\w+\s*::\s*)*(?:test|rstest|test_case|bench"
    rb"|should_panic|wasm_bindgen_test)\b"
)
_RUST_PROP_ATTR = re.compile(rb"#\s*\[\s*(?:\w+\s*::\s*)*(?:quickcheck|proptest|proof)\b")
_JS_TEST_CALLEE = re.compile(
    rb"^(?:describe|it|test|suite|context|specify|bench|beforeEach|afterEach|beforeAll|afterAll"
    rb"|before|after)(?:\.(?:only|skip|each|concurrent|todo|failing|sequential))*$"
)
_JS_PROP_CALLEE = re.compile(rb"^(?:fc\.(?:property|asyncProperty)|(?:test|it)\.prop)$")
_JAVA_TEST_ANNOT = re.compile(
    rb"@(?:Test|ParameterizedTest|RepeatedTest|TestFactory|Before\w*|After\w*)\b"
)
_JAVA_PROP_ANNOT = re.compile(rb"@(?:Property|ForAll|Theory)\b")
_C_TEST_HEAD = re.compile(
    rb"^(?:TEST(?:_F|_P)?|TYPED_TEST(?:_P)?|TEST_CASE|SCENARIO|BOOST_(?:AUTO|FIXTURE)_TEST_CASE)\s*\("
)
_SOL_PROP_FN = re.compile(rb"^(?:invariant_|invariant[A-Z]|statefulFuzz|testFuzz|check_|prove)")
_SOL_TEST_FN = re.compile(rb"^(?:test|setUp$|beforeEach$)")


def _rust_attrs(node: Node, src: bytes) -> bytes:
    parts: list[bytes] = []
    sib = node.prev_named_sibling
    while sib is not None and sib.type in ("attribute_item", "line_comment", "block_comment"):
        if sib.type == "attribute_item":
            parts.append(src[sib.start_byte : sib.end_byte])
        sib = sib.prev_named_sibling
    return b" ".join(parts)


def _scope_kind(language: str, node: Node, src: bytes) -> str | None:
    """Classify `node` as opening a unit-test or property-test scope, if it does."""
    ntype = node.type
    if language == "Rust":
        if ntype in ("function_item", "mod_item", "impl_item"):
            attrs = _rust_attrs(node, src)
            if attrs:
                if _RUST_PROP_ATTR.search(attrs):
                    return SCOPE_PROPERTY
                if _RUST_TEST_ATTR.search(attrs):
                    return SCOPE_TEST
        elif ntype == "macro_invocation":
            name = node.child_by_field_name("macro")
            if name is not None and src[name.start_byte : name.end_byte] in (
                b"proptest",
                b"quickcheck",
            ):
                return SCOPE_PROPERTY
    elif language == "Python":
        if ntype == "function_definition":
            parent = node.parent
            if parent is not None and parent.type == "decorated_definition":
                head = src[parent.start_byte : node.start_byte]
                if re.search(rb"@\s*(?:\w+\.)*(?:given|rule|invariant|precondition)\b", head):
                    return SCOPE_PROPERTY
            name = node.child_by_field_name("name")
            if name is not None and src[name.start_byte : name.end_byte].startswith(b"test"):
                return SCOPE_TEST
        elif ntype == "class_definition":
            name = node.child_by_field_name("name")
            if name is not None:
                text = src[name.start_byte : name.end_byte]
                if text.startswith(b"Test") or text.endswith((b"Test", b"Tests", b"TestCase")):
                    return SCOPE_TEST
    elif language in ("TypeScript", "TSX", "JavaScript"):
        if ntype == "call_expression":
            fn = node.child_by_field_name("function")
            if fn is not None and fn.end_byte - fn.start_byte <= 40:
                callee = src[fn.start_byte : fn.end_byte]
                if _JS_PROP_CALLEE.match(callee):
                    return SCOPE_PROPERTY
                if _JS_TEST_CALLEE.match(callee):
                    return SCOPE_TEST
    elif language == "Java":
        if ntype == "method_declaration":
            head = src[node.start_byte : min(node.end_byte, node.start_byte + 400)]
            if _JAVA_PROP_ANNOT.search(head):
                return SCOPE_PROPERTY
            if _JAVA_TEST_ANNOT.search(head):
                return SCOPE_TEST
        elif ntype == "class_declaration":
            name = node.child_by_field_name("name")
            if name is not None and src[name.start_byte : name.end_byte].endswith(
                (b"Test", b"Tests", b"TestCase", b"IT")
            ):
                return SCOPE_TEST
    elif language in ("C", "C++"):
        if ntype == "function_definition" and _C_TEST_HEAD.match(
            src[node.start_byte : node.start_byte + 48]
        ):
            return SCOPE_TEST
    elif language == "Zig" and ntype == "test_declaration":
        return SCOPE_TEST
    elif language == "Solidity" and ntype == "function_definition":
        for child in node.named_children:
            if child.type == "identifier":
                name = src[child.start_byte : child.end_byte]
                if _SOL_PROP_FN.match(name):
                    return SCOPE_PROPERTY
                if _SOL_TEST_FN.match(name):
                    return SCOPE_TEST
                break
    return None


def parse_source(text: str | bytes, language: str) -> ParsedSource:
    """Parse `text` with tree-sitter and return its masked view and scopes."""
    src = text.encode("utf-8", errors="replace") if isinstance(text, str) else text
    tree = _parser(language).parse(src)
    masked = bytearray(src)
    code = bytearray(src)
    scopes: list[tuple[int, int, str]] = []

    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        ntype = node.type
        if _is_opaque(ntype):
            _blank(masked, node.start_byte, node.end_byte)
            if "comment" in ntype:
                _blank(code, node.start_byte, node.end_byte)
            continue
        if node.child_count == 0:
            continue
        kind = _scope_kind(language, node, src)
        if kind is not None:
            scopes.append((node.start_byte, node.end_byte, kind))
        stack.extend(node.children)

    return ParsedSource(
        src=src, masked=bytes(masked), code=bytes(code), scopes=scopes, root=tree.root_node
    )


def iter_nodes(root: Node, types: frozenset[str]) -> Iterator[Node]:
    """Yield every node under `root` whose type is in `types` (document order not guaranteed)."""
    stack = [root]
    while stack:
        node = stack.pop()
        if node.type in types:
            yield node
        if node.child_count:
            stack.extend(node.children)


@dataclass(frozen=True)
class MaskSpec:
    """Comment and string syntax for languages masked without a grammar."""

    line_comments: tuple[bytes, ...] = ()
    block_comments: tuple[tuple[bytes, bytes, bool], ...] = ()  # (open, close, nestable)
    string_delims: tuple[bytes, ...] = ()
    doubled_quote_escape: bool = False  # SQL-style '' inside strings


MASK_SPECS: dict[str, MaskSpec] = {
    "TLA+": MaskSpec(
        line_comments=(b"\\*",), block_comments=((b"(*", b"*)", True),), string_delims=(b'"',)
    ),
    "Dafny": MaskSpec(
        line_comments=(b"//",), block_comments=((b"/*", b"*/", True),), string_delims=(b'"',)
    ),
    "Certora": MaskSpec(
        line_comments=(b"//",), block_comments=((b"/*", b"*/", False),), string_delims=(b'"',)
    ),
    "Lean": MaskSpec(
        line_comments=(b"--",), block_comments=((b"/-", b"-/", True),), string_delims=(b'"',)
    ),
    "SQL": MaskSpec(
        line_comments=(b"--",),
        block_comments=((b"/*", b"*/", False),),
        string_delims=(b"'",),
        doubled_quote_escape=True,
    ),
}


def mask_text(text: str | bytes, spec: MaskSpec) -> ParsedSource:
    """Blank comments and string literals according to `spec` (no grammar needed)."""
    src = text.encode("utf-8", errors="replace") if isinstance(text, str) else text
    out = bytearray(src)
    code = bytearray(src)
    n = len(src)
    i = 0
    while i < n:
        matched = False
        for marker in spec.line_comments:
            if src.startswith(marker, i):
                end = src.find(b"\n", i)
                end = n if end == -1 else end
                _blank(out, i, end)
                _blank(code, i, end)
                i = end
                matched = True
                break
        if matched:
            continue
        for opener, closer, nestable in spec.block_comments:
            if src.startswith(opener, i):
                depth = 1
                j = i + len(opener)
                while j < n and depth:
                    if src.startswith(closer, j):
                        depth -= 1
                        j += len(closer)
                    elif nestable and src.startswith(opener, j):
                        depth += 1
                        j += len(opener)
                    else:
                        j += 1
                _blank(out, i, j)
                _blank(code, i, j)
                i = j
                matched = True
                break
        if matched:
            continue
        for delim in spec.string_delims:
            if src.startswith(delim, i):
                j = i + len(delim)
                while j < n:
                    if src.startswith(delim, j):
                        if spec.doubled_quote_escape and src.startswith(delim, j + len(delim)):
                            j += 2 * len(delim)
                            continue
                        j += len(delim)
                        break
                    if src[j] == 0x5C and not spec.doubled_quote_escape:  # backslash escape
                        j += 2
                        continue
                    if src[j] == 0x0A and not spec.doubled_quote_escape:
                        break  # unterminated single-line string
                    j += 1
                _blank(out, i + len(delim), max(i + len(delim), j - len(delim)))
                i = j
                matched = True
                break
        if not matched:
            i += 1
    return ParsedSource(src=src, masked=bytes(out), code=bytes(code))


def match_bracket(masked: bytes, open_idx: int, limit: int | None = None) -> int | None:
    """Return the index of the bracket closing the one at `open_idx`, or None if unbalanced."""
    end = len(masked) if limit is None else min(limit, len(masked))
    stack: list[int] = []
    i = open_idx
    while i < end:
        ch = masked[i]
        if ch in _OPEN:
            stack.append(_OPEN[ch])
        elif ch in _CLOSE:
            if not stack or stack[-1] != ch:
                return None
            stack.pop()
            if not stack:
                return i
        i += 1
    return None


def split_top_level(
    masked: bytes, start: int, end: int, sep: int = ord(",")
) -> list[tuple[int, int]]:
    """Split `masked[start:end]` at separators that are outside any bracket or turbofish.

    Closure/quantifier binder lists written between pipes (`forall|i: int, j: int| ..`,
    `|a, b| ..`) are also treated as opaque.
    """
    spans: list[tuple[int, int]] = []
    depth = 0
    angle = 0
    seg = start
    i = start
    while i < end:
        ch = masked[i]
        if ch == 0x7C and masked[i + 1 : i + 2] != b"|" and masked[i - 1 : i] != b"|":
            # A single `|` that opens a binder list: preceded by a quantifier keyword or by
            # nothing but an opening bracket, comma, operator or the span start.
            j = i - 1
            while j >= start and masked[j] in b" \t\r\n":
                j -= 1
            prev = masked[max(start, j - 5) : j + 1]
            if j < start or prev.endswith(
                (b"forall", b"exists", b"choose", b"(", b",", b"=", b">")
            ):
                close = masked.find(b"|", i + 1, end)
                if close != -1:
                    i = close + 1
                    continue
        if ch in _OPEN:
            depth += 1
        elif ch in _CLOSE:
            depth -= 1
        elif (
            depth == 0 and ch == 0x3C and masked[i - 2 : i] == b"::" or angle and ch == 0x3C
        ):  # ::<
            angle += 1
        elif angle and ch == 0x3E and masked[i - 1 : i] != b"-" and masked[i - 1 : i] != b"=":
            angle -= 1
        elif ch == sep and depth == 0 and angle == 0:
            spans.append((seg, i))
            seg = i + 1
        i += 1
    spans.append((seg, end))
    return spans


def is_balanced(text: str) -> bool:
    """True when round, square and curly brackets in `text` are properly nested."""
    stack: list[str] = []
    pairs = {"(": ")", "[": "]", "{": "}"}
    closers = set(pairs.values())
    for ch in text:
        if ch in pairs:
            stack.append(pairs[ch])
        elif ch in closers and (not stack or stack.pop() != ch):
            return False
    return not stack
