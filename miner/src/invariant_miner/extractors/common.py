"""Shared capture dataclass and text/span normalization helpers for extractors."""

from __future__ import annotations

import re
from dataclasses import dataclass

from invariant_miner.lexing import is_balanced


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


def _trim_span(code: bytes, a: int, b: int) -> tuple[int, int]:
    """Shrink a byte span past leading/trailing whitespace and trailing commas."""
    while a < b and code[a] in b" \t\r\n":
        a += 1
    while b > a and code[b - 1] in b" \t\r\n,":
        b -= 1
    return a, b
