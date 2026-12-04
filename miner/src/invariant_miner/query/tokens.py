"""Identifier tokenization and domain signal extraction shared with extractors and clustering."""

from __future__ import annotations

import re

_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_CAMEL_SPLIT_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")

_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "from",
        "that",
        "this",
        "into",
        "have",
        "has",
        "are",
        "was",
        "were",
        "not",
        "let",
        "const",
        "var",
        "def",
        "fn",
        "func",
        "function",
        "pub",
        "public",
        "private",
        "return",
        "true",
        "false",
        "none",
        "null",
        "self",
        "cls",
        "state",
        "act",
        "type",
        "int",
        "str",
        "string",
        "bool",
        "float",
        "uint",
        "uint256",
        "int64",
        "varchar",
        "if",
        "else",
        "elif",
        "while",
        "match",
        "struct",
        "class",
        "enum",
        "impl",
        "import",
        "assert",
        "require",
    }
)

DOMAIN_SIGNAL_KEYWORDS: dict[str, tuple[str, ...]] = {
    "ledger": (
        "balance",
        "balances",
        "amount",
        "debit",
        "credit",
        "transfer",
        "mint",
        "burn",
        "supply",
        "fee",
        "clearing",
        "ledger",
        "account",
        "escrow",
        "hold",
        "reserved",
        "deposit",
        "withdraw",
    ),
    "auth": (
        "auth",
        "role",
        "roles",
        "rbac",
        "tenant",
        "permission",
        "permissions",
        "privilege",
        "capability",
        "scope",
        "acl",
        "policy",
        "principal",
        "admin",
        "owner",
        "revoke",
        "session",
        "token",
    ),
    "workflow": (
        "status",
        "state",
        "workflow",
        "transition",
        "stage",
        "phase",
        "order",
        "fulfill",
        "cancel",
        "terminal",
        "retry",
        "webhook",
        "idempotency",
        "step",
        "lifecycle",
    ),
    "allocation": (
        "alloc",
        "allocate",
        "allocation",
        "capacity",
        "quota",
        "limit",
        "inventory",
        "stock",
        "available",
        "reserved",
        "consumed",
        "booking",
        "slot",
        "interval",
        "overlap",
        "disjoint",
        "seat",
        "lock",
    ),
    "consensus": (
        "quorum",
        "vote",
        "votes",
        "ballot",
        "epoch",
        "term",
        "leader",
        "replica",
        "commit",
        "prepare",
        "proposal",
        "consensus",
        "view",
        "seq",
        "raft",
        "paxos",
        "validator",
    ),
    "storage": (
        "index",
        "cache",
        "dirty",
        "evict",
        "flush",
        "wal",
        "log",
        "append",
        "offset",
        "encode",
        "decode",
        "serialize",
        "deserialize",
        "codec",
        "roundtrip",
        "checksum",
        "foreign",
        "ref",
    ),
}


def tokenize_identifier(ident: str) -> list[str]:
    """Split snake_case and camelCase identifiers into normalized lowercase tokens."""
    parts: list[str] = []
    for chunk in ident.split("_"):
        if not chunk:
            continue
        for sub in _CAMEL_SPLIT_RE.split(chunk):
            low = sub.lower()
            if len(low) >= 2 and low not in _STOPWORDS:
                parts.append(low)
    return parts


def extract_code_signals(text: str) -> dict[str, list[str]]:
    """Extract Autogram identifier tokens and domain hints from code, DDL, or prose."""
    raw_idents = _IDENT_RE.findall(text)
    tokens: list[str] = []
    seen_tokens: set[str] = set()
    for ident in raw_idents:
        for tok in tokenize_identifier(ident):
            if tok not in seen_tokens:
                seen_tokens.add(tok)
                tokens.append(tok)

    token_set = set(tokens)
    domain_hints: list[str] = []
    for domain, kws in DOMAIN_SIGNAL_KEYWORDS.items():
        if token_set.intersection(kws):
            domain_hints.append(domain)

    return {
        "tokens": tokens,
        "domain_hints": domain_hints,
    }


def _tokenize_doc(text: str) -> list[str]:
    raw = _IDENT_RE.findall(text)
    out: list[str] = []
    for ident in raw:
        out.extend(tokenize_identifier(ident))
    return out


def card_tokens(text: str) -> list[str]:
    """Identifier tokens of `text` (shared tokenizer, duplicates kept, no stemming)."""
    return _tokenize_doc(text)
