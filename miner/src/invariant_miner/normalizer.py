"""Expression canonicalizer, identifier abstraction and Autogram structured card builder."""

from __future__ import annotations

import re

from invariant_miner.models import MinedPredicate
from invariant_miner.query import tokenize_identifier

_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

_OP_ALIASES: tuple[tuple[str, str], ...] = (
    ("===", "=="),
    ("!==", "!="),
    ("&&", " and "),
    ("||", " or "),
)

_HEX_RE = re.compile(r"0x[0-9a-fA-F_]+")
_DQ_STR_RE = re.compile(r"\"(?:\\.|[^\"\\\n])*\"")
_SQ_STR_RE = re.compile(r"'(?:\\.|[^'\\\n])*'")
_BT_STR_RE = re.compile(r"`(?:\\.|[^`\\])*`")
_CHAR_RE = re.compile(r"'(?:\\.|[^'\\\n])'")
_NUM_RE = re.compile(r"(?<![\w])\d\w*(?:\.\d\w*)?")

# Languages in which single quotes delimit strings (elsewhere they are chars, lifetimes or primes).
_SQ_STRING_LANGS = frozenset({"Python", "TypeScript", "JavaScript", "Solidity", "SQL", "Certora"})
_BT_STRING_LANGS = frozenset({"TypeScript", "JavaScript", "Go"})
_CHAR_LANGS = frozenset({"Rust", "C", "C++", "Java", "Go", "Zig", "Dafny"})

# Words that are language syntax, operators, primitive types or platform builtins rather than
# project identifiers. They survive identifier abstraction so the *shape* of a predicate stays
# readable; every other identifier is replaced by a positional placeholder.
SHAPE_KEEP_WORDS = frozenset(
    [
        "and",
        "or",
        "not",
        "in",
        "is",
        "if",
        "then",
        "else",
        "elif",
        "forall",
        "exists",
        "old",
        "let",
        "fun",
        "match",
        "with",
        "when",
        "where",
        "as",
        "mut",
        "ref",
        "requires",
        "ensures",
        "invariant",
        "recommends",
        "decreases",
        "assert",
        "assume",
        "require",
        "revert",
        "rule",
        "satisfy",
        "return",
        "raise",
        "throw",
        "panic",
        "bail",
        "guard",
        "unless",
        "true",
        "false",
        "null",
        "nil",
        "none",
        "undefined",
        "True",
        "False",
        "None",
        "Some",
        "Ok",
        "Err",
        "TRUE",
        "FALSE",
        "NULL",
        "NUM",
        "STR",
        "HEX",
        "CHECK",
        "UNIQUE",
        "FOREIGN",
        "KEY",
        "REFERENCES",
        "EXCLUDE",
        "USING",
        "WITH",
        "ON",
        "DELETE",
        "UPDATE",
        "CASCADE",
        "RESTRICT",
        "SET",
        "DEFAULT",
        "NO",
        "ACTION",
        "NOT",
        "AND",
        "OR",
        "IN",
        "IS",
        "BETWEEN",
        "LIKE",
        "WHERE",
        "gist",
        "btree",
        "hash",
        "check",
        "unique",
        "foreign",
        "key",
        "references",
        "exclude",
        "using",
        "on",
        "delete",
        "update",
        "cascade",
        "restrict",
        "set",
        "default",
        "no",
        "action",
        "between",
        "like",
        "len",
        "length",
        "size",
        "count",
        "sum",
        "min",
        "max",
        "abs",
        "cardinality",
        "Cardinality",
        "Len",
        "self",
        "this",
        "msg",
        "sender",
        "value",
        "block",
        "timestamp",
        "number",
        "tx",
        "origin",
        "address",
        "type",
        "u8",
        "u16",
        "u32",
        "u64",
        "u128",
        "u256",
        "usize",
        "i8",
        "i16",
        "i32",
        "i64",
        "i128",
        "i256",
        "isize",
        "f32",
        "f64",
        "int",
        "uint",
        "uint8",
        "uint16",
        "uint32",
        "uint64",
        "uint128",
        "uint256",
        "int256",
        "bool",
        "nat",
        "real",
        "string",
        "bytes",
        "bytes32",
        "char",
        "byte",
        "A",
        "E",
        "SUBSET",
        "UNION",
        "DOMAIN",
        "CHOOSE",
        "IF",
        "THEN",
        "ELSE",
        "LET",
        "EXCEPT",
        "Nat",
        "Int",
        "BOOLEAN",
        "UNCHANGED",
        "ENABLED",
        "subseteq",
        "notin",
        "cup",
        "cap",
        "land",
        "lor",
        "lnot",
    ]
)

_PLACEHOLDER_RE = re.compile(r"v\d+")


def mask_literals(expr: str, language: str = "") -> str:
    """Replace hex, string, char and numeric literals with stable placeholders."""
    out = _HEX_RE.sub("<HEX>", expr)
    out = _DQ_STR_RE.sub("<STR>", out)
    if language in _BT_STRING_LANGS:
        out = _BT_STR_RE.sub("<STR>", out)
    if language in _SQ_STRING_LANGS or not language:
        out = _SQ_STR_RE.sub("<STR>", out)
    elif language in _CHAR_LANGS:
        out = _CHAR_RE.sub("<STR>", out)
    return _NUM_RE.sub("<NUM>", out)


def normalize_condition(expr: str, language: str = "") -> str:
    """Canonicalize a predicate condition: mask literals, unify operators, collapse spacing."""
    out = mask_literals(expr.strip(), language)
    if language != "SQL":  # `&&` is the range-overlap operator in SQL exclusion constraints
        for src, dst in _OP_ALIASES:
            out = out.replace(src, dst)
    return re.sub(r"\s+", " ", out).strip()


def normalize_expression(raw_expr: str, language: str = "") -> str:
    """Canonicalize literals and spacing while preserving Autogram identifiers & operators."""
    expr = normalize_condition(raw_expr, "")
    if language:
        return f"[{language.lower()}] {expr}"
    return expr


def abstract_identifiers(expr: str) -> str:
    """Replace every project identifier in `expr` with a positional placeholder (`v1`, `v2`, …).

    Used for repositories whose license is not in the permissive allow-list: the stored shape
    keeps operators, keywords, literal placeholders and bracket structure but none of the
    upstream names, so the original source line cannot be reconstructed from it.
    """
    mapping: dict[str, str] = {}

    def repl(match: re.Match[str]) -> str:
        word = match.group(0)
        start = match.start()
        if word in SHAPE_KEEP_WORDS or (start > 0 and expr[start - 1] == "\\"):
            return word
        if word not in mapping:
            mapping[word] = f"v{len(mapping) + 1}"
        return mapping[word]

    return _IDENT_RE.sub(repl, expr)


def is_abstracted_shape(expr: str) -> bool:
    """True when `expr` contains no identifier other than keep-words and `vN` placeholders."""
    for match in _IDENT_RE.finditer(expr):
        word = match.group(0)
        start = match.start()
        if word in SHAPE_KEEP_WORDS or _PLACEHOLDER_RE.fullmatch(word):
            continue
        if start > 0 and expr[start - 1] == "\\":
            continue
        return False
    return True


# Syntax words that are not developer-chosen names and so are not Autogram signal.
_NON_NAME_TOKENS = frozenset(
    {
        "and", "or", "not", "in", "is", "if", "then", "else", "forall", "exists", "old", "let",
        "requires", "ensures", "invariant", "recommends", "decreases", "rule", "check", "unique",
        "foreign", "key", "references", "exclude", "using", "with", "on", "cascade", "restrict",
        "default", "no", "action", "between", "like", "where", "gist", "btree", "some", "ok",
        "err", "num", "str", "hex", "subset", "union", "domain", "choose", "except", "unchanged",
        "enabled", "nat", "boolean", "notin", "subseteq", "implies", "mut", "ref", "as", "trigger",
    }
)  # fmt: skip


def extract_variable_names(expr: str) -> list[str]:
    """Extract normalized Autogram identifier tokens from a predicate expression."""
    tokens: list[str] = []
    seen: set[str] = set()
    for ident in _IDENT_RE.findall(expr):
        for tok in tokenize_identifier(ident):
            if tok in _NON_NAME_TOKENS:
                continue
            if tok not in seen:
                seen.add(tok)
                tokens.append(tok)
    return tokens


_CARD_OPERATOR_WORDS: tuple[tuple[str, str], ...] = (
    ("<==>", " iff "),
    ("==>", " implies "),
    ("=>", " implies "),
    ("<=", " le "),
    (">=", " ge "),
    ("!=", " ne "),
    ("==", " eq "),
    ("<", " lt "),
    (">", " gt "),
    ("\\in", " member "),
    ("\\A", " forall "),
    ("\\E", " exists "),
)
_CARD_PLACEHOLDER_RE = re.compile(r"<(NUM|STR|HEX)>")


def build_predicate_card(pred: MinedPredicate) -> str:
    """Build the text that is embedded for a mined predicate.

    The card is the Autogram name tokens (weighted twice) plus the normalized expression with
    operators spelled as words. Language and source kind are deliberately left out so that
    clusters form around what a predicate says rather than the syntax it was written in.
    """
    names = " ".join(pred.variable_names) if pred.variable_names else ""
    expr = pred.normalized_expr or pred.raw_expression or ""
    expr = _CARD_PLACEHOLDER_RE.sub(r" \1 ", expr)
    for symbol, word in _CARD_OPERATOR_WORDS:
        expr = expr.replace(symbol, word)
    return f"{names} {names} | {expr}".strip()


def build_invariant_card(
    *,
    name: str,
    structural_pattern: str,
    domains: list[str],
    summary: str,
    when_to_use: list[str],
    common_exceptions: list[str],
    inductive_helpers: list[str],
) -> str:
    """Build a structured semantic card for embedding a canonical invariant."""
    return " | ".join(
        [
            name,
            structural_pattern,
            " ".join(domains),
            summary,
            " ".join(when_to_use),
            " ".join(common_exceptions),
            " ".join(inductive_helpers),
        ]
    )


def enrich_predicate(pred: MinedPredicate) -> MinedPredicate:
    """Populate `normalized_expr` and `variable_names` if missing."""
    base_expr = pred.raw_expression or pred.normalized_expr or ""
    norm = pred.normalized_expr or normalize_expression(base_expr, pred.language)
    vars_list = pred.variable_names or extract_variable_names(base_expr)
    return pred.model_copy(
        update={
            "normalized_expr": norm,
            "variable_names": vars_list,
        }
    )
