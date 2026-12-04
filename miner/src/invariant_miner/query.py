"""Hybrid local-first retrieval and DuckDB VSS helpers for invariant-db.

The ranker is lexical: identifier tokens, a small concept lexicon and BM25 implemented in
pure Python (the DuckDB FTS extension is not used). Cosine similarity is applied only when
a caller passes `query_embedding`; nothing in this package embeds queries.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

import duckdb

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


# ---------------------------------------------------------------------------
# Ranking-time text analysis.
#
# Everything below is used only by the retrieval ranker. `tokenize_identifier`,
# `extract_code_signals` and `DOMAIN_SIGNAL_KEYWORDS` above are shared with the miner
# (extractors, normalizer, clustering) and are deliberately left untouched.
# ---------------------------------------------------------------------------

# Function words and ultra-generic code verbs that say nothing about which invariant
# applies. Dropped on both the query and the card side, after phrase detection.
_RANK_STOPWORDS = frozenset(
    {
        "of", "in", "on", "or", "to", "at", "by", "as", "is", "be", "an", "it", "its",
        "all", "any", "each", "no", "must", "may", "can", "should", "will", "do", "does",
        "than", "then", "so", "but", "also", "their", "they", "we", "you", "your", "our",
        "there", "here", "when", "while", "where", "which", "who", "what", "how", "per",
        "via", "vs", "etc", "up", "out", "off", "new", "get", "set", "use", "using", "used",
        "make", "run", "check", "checks", "ok", "err", "error", "todo", "pass", "end",
        "one", "two", "more", "most", "least", "only", "other", "same", "been", "being",
        "would", "could", "just", "very", "such", "these", "those", "about", "over",
        "never", "always", "before", "after", "upon", "without", "until", "once", "every",
        "another", "back", "still", "both", "either", "neither", "above", "below", "under",
    }
)  # fmt: skip

# Concept lexicon: groups of ordinary engineering words that name the same idea.
#
# A card that says "balance" and a query that says "funds" share no token; both map to the
# concept `~balance`, which the ranker treats as one more (down-weighted) term. The groups
# are a general thesaurus for the domains the catalog covers (ledgers, auth, workflows,
# allocation, consensus, storage, rate limiting, replay protection, pricing), written from
# the card vocabulary and ordinary domain usage. The `auditor` paraphrase fixtures were in
# view when it was written and the `independent` ones were not: benchmarks/RESULTS.md
# reports both, which shows how much of the gain survives on queries its author never saw.
#
# Members are single words or short phrases; they are matched after identifier splitting
# and light stemming, so `earmarked`, `Earmark` and `earmark_funds` all hit `earmark`.
# Very generic programming words (get, set, value, data, range, key, ...) are left out on
# purpose: every member is a potential false positive on unrelated code.
CONCEPT_LEXICON: dict[str, tuple[str, ...]] = {
    # --- ledgers and accounting ---
    "balance": (
        "balance", "bal", "funds", "wallet", "purse", "cash", "money", "coins", "holdings",
    ),
    "account": ("account", "acct"),
    "amount": ("amount", "amt", "cents", "pennies", "wei", "gwei", "sats", "satoshi"),
    "quantity": ("quantity", "qty", "units"),
    "total": ("sum", "total", "aggregate", "tally", "add up", "adds up"),
    "transfer": (
        "transfer", "posting", "remit", "remittance", "wire", "pay", "payment", "send", "move",
        "double entry",
    ),
    "debit": (
        "debit", "withdraw", "withdrawal", "spend", "deduct", "deduction", "charge", "payout",
        "cashout", "cash out",
    ),
    "overdraft": (
        "overdraft", "overdrawn", "overdraw", "insufficient", "negative", "nonnegative",
        "underflow", "shortfall", "deficit", "below zero", "less than zero", "non negative",
    ),
    "conserve": (
        "conserved", "conserve", "conservation", "preserve", "preserved", "zero sum", "net zero",
        "created or lost", "created or destroyed", "neither created", "nothing is created",
        "nothing created",
    ),
    "supply": (
        "supply", "issuance", "issued", "circulating", "circulation", "outstanding",
        "total supply",
    ),
    "mint": ("mint", "burn", "redeem", "redemption", "emission"),
    "fee": (
        "fee", "commission", "rake", "royalty", "surcharge", "levy", "tax", "toll", "markup",
        "service charge",
    ),
    "pool": ("pool", "treasury", "vault", "collector", "coffer", "kitty"),
    "hold": (
        "hold", "escrow", "pending", "lien", "freeze", "frozen", "preauth", "on hold",
        "authorization hold",
    ),
    "reserve": (
        "reserve", "reserved", "earmark", "allocate", "allocated", "allocation", "committed",
        "encumber", "set aside", "promised",
    ),
    "posted": ("posted", "settled", "cleared", "confirmed"),
    # --- auth ---
    "privilege": (
        "privilege", "permission", "perm", "role", "clearance", "entitlement", "authority",
        "rights", "access level", "permission level", "security level",
    ),
    "escalate": (
        "escalation", "escalate", "elevate", "elevation", "promote", "promotion", "sudo",
        "superuser", "impersonate", "impersonation",
    ),
    "grant": ("grant", "assign", "delegate", "delegation", "bestow", "confer", "appoint"),
    "admin": ("admin", "administrator", "administrative", "superuser", "root", "moderator"),
    "ceiling": (
        "ceiling", "cap", "maximum", "max", "upper", "bound", "bounded", "limit", "exceed",
        "clamp", "at most", "no more than",
    ),
    "tenant": (
        "tenant", "org", "organization", "organisation", "company", "customer", "workspace",
        "team", "namespace", "merchant", "realm",
    ),
    "isolation": (
        "isolation", "isolate", "isolated", "segregate", "segregation", "separate",
        "separation", "sandbox", "scoped", "silo", "leak", "leakage", "partition",
        "cross tenant",
    ),
    "revoke": (
        "revoke", "revoked", "revocation", "ban", "banned", "blocklist", "denylist", "blacklist",
        "invalidate", "rescind", "disable", "deactivate", "suspend", "expire", "logout",
        "sign out",
    ),
    "credential": (
        "token", "session", "capability", "credential", "apikey", "api key", "cookie", "jwt",
        "bearer", "certificate", "cert", "passkey", "access token",
    ),
    "active": ("active", "live", "enabled", "still valid"),
    # --- workflows ---
    "status": ("status", "stage", "phase", "step", "lifecycle", "fsm"),
    "transition": ("transition", "advance", "progress", "proceed"),
    "terminal": (
        "terminal", "final", "finished", "done", "closed", "completed", "archived", "absorbing",
        "finalized", "resolved", "cancelled", "canceled", "cancel", "rejected",
        "refunded", "delivered", "shipped", "reopen", "resurrect", "revive",
    ),
    "monotonic": (
        "monotonic", "monotone", "monotonically", "monotonicity", "increasing", "nondecreasing",
        "ascending", "backward", "backwards", "regress", "regression", "rewind", "downgrade",
        "go back", "goes back", "going back", "never decrease", "never decreases",
        "non decreasing", "strictly increasing", "only grow", "only grows",
    ),
    "legal": ("legal", "illegal", "allowed", "permitted", "disallowed", "forbidden"),
    # --- idempotency ---
    "idempotent": (
        "idempotent", "idempotency", "idempotence", "dedup", "dedupe", "deduplicate",
        "deduplication", "duplicate", "twice", "repeat", "repeating", "redeliver", "redelivery",
        "resend", "reprocess", "noop", "no op", "exactly once", "at least once",
        "already processed", "already applied", "already seen", "already handled", "seen before",
    ),
    "retry": ("retry", "reattempt", "resubmit", "redeliver", "redelivery", "backoff"),
    "webhook": ("webhook", "callback", "consumer", "queue"),
    "request_id": (
        "request id", "tx id", "event id", "message id", "operation id", "correlation id",
        "transaction id", "uuid", "guid", "dedup key", "idempotency key",
    ),
    # --- allocation, inventory, booking ---
    "capacity": (
        "capacity", "quota", "occupancy", "headroom", "overbook", "overbooking", "oversell",
        "oversold", "oversubscribe", "oversubscribed", "vacancy", "seat", "sold out",
        "max size",
    ),
    "booking": (
        "booking", "book", "reservation", "appointment", "meeting", "schedule", "rental",
        "timeslot", "slot", "calendar",
    ),
    "interval": (
        "interval", "period", "timespan", "daterange", "tsrange", "time range", "date range",
        "time window",
    ),
    "overlap": (
        "overlap", "intersect", "intersection", "collide", "collision", "conflict",
        "conflicting", "clash", "disjoint", "double booked", "double booking", "double book",
    ),
    "inventory": (
        "inventory", "stock", "warehouse", "sku", "goods", "merchandise", "stockroom", "onhand",
        "on hand", "in stock",
    ),
    "available": (
        "available", "remaining", "unallocated", "unreserved", "spare", "onhand", "on hand",
    ),
    "consumed": (
        "consume", "consumed", "consumption", "sold", "shipped", "fulfilled", "dispatched",
        "depleted", "spent", "used up",
    ),
    "release": (
        "release", "unreserve", "restock", "restocking", "replenish", "give back", "put back",
    ),
    # --- consensus and replication ---
    "quorum": (
        "quorum", "majority", "supermajority", "more than half", "over half", "two thirds",
    ),
    "vote": (
        "vote", "ballot", "ack", "acknowledge", "acknowledgement", "acknowledgment", "approve",
        "approval", "endorse", "endorsement", "acceptor",
    ),
    "epoch": ("epoch", "term", "generation", "era", "incarnation", "view number", "ballot number"),
    "leader": ("leader", "master", "coordinator", "proposer", "candidate"),
    "replica": (
        "replica", "node", "peer", "follower", "participant", "validator", "acceptor", "cluster",
    ),
    "decide": (
        "decide", "decided", "decision", "commit", "chosen", "agree", "agreement", "consensus",
    ),
    "message": ("message", "msg", "packet", "datagram", "envelope", "rpc"),
    "sent": (
        "sent", "send", "transmit", "transmitted", "emit", "outbox", "outgoing", "publish",
        "broadcast",
    ),
    "received": (
        "received", "receive", "recv", "deliver", "delivered", "delivery", "inbox", "incoming",
        "arrive", "arrival",
    ),
    # --- exclusive ownership ---
    "owner": (
        "owner", "ownership", "holder", "own", "owns", "occupant", "occupied", "occupy",
        "assignee", "claimant", "claim", "claimed", "acquire", "checkout", "checked out",
    ),
    "lock": ("lock", "lease", "mutex", "latch", "semaphore", "critical section"),
    "exclusive": (
        "exclusive", "exclusively", "unique", "uniqueness", "sole", "singleton", "at most one",
        "only one", "one at a time", "no two", "mutual exclusion", "mutually exclusive",
    ),
    # --- frame conditions ---
    "untouched": (
        "untouched", "touched", "unchanged", "unaffected", "unmodified", "intact", "footprint",
        "frame", "mutate", "mutation", "modify", "no other",
        "all other", "every other", "may change", "side effect", "side effects", "write set",
    ),
    # --- rate limiting ---
    "ratelimit": (
        "throttle", "throttler", "throttling", "limiter", "ratelimit", "rate limit",
        "rate limiter", "burst", "cooldown", "backpressure", "too many requests", "rps", "qps",
        "per second", "per minute",
    ),
    "bucket": ("bucket", "permit", "budget", "token bucket", "leaky bucket"),
    "refill": ("refill", "replenish", "topup", "top up", "recharge", "regenerate", "regen"),
    # --- replay protection ---
    "nonce": ("nonce", "counter", "sequence", "seq", "seqno", "serial", "sequence number"),
    "replay": (
        "replay", "replayed", "reuse", "reused", "resubmit", "resubmission", "stale",
        "duplicate", "already used", "double spend", "double submit",
    ),
    "signature": ("signature", "sig", "signed", "signer", "hmac", "ecrecover", "ecdsa"),
    "sender": ("sender", "originator", "caller", "submitter", "issuer"),
    "deadline": (
        "deadline", "expiry", "expiration", "expire", "ttl", "valid until",
    ),
    # --- pricing and rollouts ---
    "slippage": (
        "slippage", "tolerance", "min out", "min output", "minimum out", "minimum output",
        "min received", "minimum received", "min amount out", "price impact",
        "worst price", "price limit",
    ),
    "swap": ("swap", "trade", "sell", "buy", "exchange"),
    "price": ("price", "pricing", "oracle", "price feed", "exchange rate"),
    "rollout": (
        "rollout", "roll out", "canary", "ramp", "gradual", "staged", "cohort", "exposure",
        "percentage", "percent", "pct", "traffic split", "traffic share",
    ),
    "feature_flag": (
        "flag", "toggle", "experiment", "killswitch", "kill switch", "feature gate",
        "feature flag",
    ),
    # --- storage, codecs, logs, indexes ---
    "encode": (
        "encode", "encoder", "encoding", "serialize", "serializer", "serialization", "marshal",
        "stringify", "dump", "pack", "to json", "to bytes", "to wire",
    ),
    "decode": (
        "decode", "decoder", "decoding", "deserialize", "deserializer", "deserialization",
        "unmarshal", "parse", "unpack",
    ),
    "roundtrip": (
        "roundtrip", "round trip", "lossless", "losslessly", "identity", "inverse", "bijective",
        "bijection", "reversible", "invertible",
    ),
    "log": (
        "wal", "journal", "changelog", "history", "event log", "write ahead", "audit trail",
        "append only", "commit log", "event store", "immutable", "truncate", "shrink",
    ),
    "index": (
        "index", "lookup", "lookup table", "reverse map", "reverse index", "inverted index",
    ),
    "referential": (
        "referential", "reference", "foreign", "fk", "foreign key", "dangling", "orphan",
        "orphaned", "pointer", "pointing", "points to", "cascade", "integrity", "in sync",
        "out of sync", "consistent", "consistency",
    ),
    "cache": (
        "cache", "memo", "memoize", "dirty", "flush", "evict", "eviction", "write through",
        "write back", "backing", "materialized", "denormalized", "mirror",
    ),
    "delete": ("delete", "remove", "purge", "erase", "unlink"),
}  # fmt: skip

# Identifier words that turn up in almost any source file. A card that happens to contain
# one ("message", "status", "limit", "index", ...) should not look relevant to every
# snippet that does too, and with only a few dozen cards IDF cannot tell: a word used by
# one card looks rare. These words still count, at `GENERIC_WEIGHT`, on the query side.
GENERIC_CODE_WORDS = frozenset(
    {
        "add", "api", "app", "append", "apply", "arg", "args", "array", "async", "attr", "await",
        "base", "begin", "body", "buf", "buffer", "build", "button", "byte", "bytes", "call",
        "callback", "case", "catch", "cb", "cfg", "char", "child", "clear", "click", "client",
        "clone", "close", "cmd", "code", "col", "color", "column", "compare", "config", "content",
        "context", "copy", "count", "create", "ctx", "cur", "current", "data", "date", "day",
        "debug", "default", "del", "delete", "desc", "dest", "dict", "dir", "div", "doc", "done",
        "dst", "elem", "element", "empty", "entry", "env", "equal", "event", "exception", "exec",
        "exit", "expr", "field", "file", "filter", "find", "first", "flag", "fmt", "form",
        "format", "group", "handle", "handler", "hash", "head", "header", "height", "helper",
        "hide", "http", "id", "idx", "image", "impl", "index", "info", "init", "input", "insert",
        "instance", "interval", "item", "iter", "job", "json", "key", "kind", "label", "last",
        "left", "len", "length", "level", "limit", "line", "link", "list", "load", "local", "log",
        "logger", "logging", "long", "loop", "main", "map", "match", "max", "mean", "message",
        "meta", "method", "min", "mode", "model", "msg", "name", "next", "node", "now", "num",
        "number", "obj", "object", "offset", "old", "op", "open", "opt", "option", "order",
        "output", "page", "param", "params", "parent", "parse", "path", "pos", "post", "prev",
        "print", "process", "prop", "props", "ptr", "push", "put", "query", "raise", "raw",
        "read", "record", "ref", "remove", "render", "reply", "req", "request", "res", "reset",
        "resp", "response", "result", "ret", "right", "root", "route", "row", "save", "search",
        "select", "send", "server", "service", "short", "show", "size", "sort", "source", "spec",
        "src", "stack", "start", "stat", "status", "step", "stop", "store", "str", "stream",
        "style", "sub", "submit", "sum", "table", "tag", "target", "task", "temp", "test", "text",
        "throw", "time", "timeout", "title", "tmp", "top", "total", "tree", "try", "uid",
        "update", "url", "user", "util", "val", "valid", "validate", "value", "version", "view",
        "warn", "width", "window", "write",
    }
)  # fmt: skip
GENERIC_WEIGHT = 0.3

# Weight of a synonym (concept) match relative to a literal token match. Each query token is
# credited once per card: literally when the card contains it, otherwise through a concept.
CONCEPT_WEIGHT = 0.8

# `score = evidence / (evidence + SCORE_HALF_SATURATION)` maps the unbounded evidence to
# [0, 1) with a fixed constant. `evidence` is the BM25 sum scaled for query size (below).
SCORE_HALF_SATURATION = 4.0

# Length normalisation of the evidence.
#
# BM25 evidence is a sum over the query's distinct terms, so a longer query collects more
# of it whether or not a card applies. On code no card covers, each term has a small and
# roughly independent chance of hitting some card, which makes the best card's incidental
# evidence behave like the spread of a random sum: it grows as the square root of the
# query's size. Measured on windows of unrelated code from 6 to 400 lines, the median and
# the 95th percentile of `evidence / sqrt(size)` stay level while the raw evidence grows
# more than fourfold. The raw score therefore called 3-10% of 6-line windows confident
# and all 200-line ones.
#
# `size` is the summed weight of the query's distinct literal terms (a generic code word
# counts `GENERIC_WEIGHT`, as it does in the evidence). The evidence is multiplied by
# `sqrt(QUERY_SIZE_REFERENCE / size)` when `size` exceeds the reference, and left alone
# otherwise. This was preferred to the alternatives because:
#
# * dividing by `size` itself over-corrects: a long query that is on topic throughout gains
#   evidence in proportion to its size, and would never score above a short one;
# * a floor on `autogram_score` (coverage) is that same linear division, unweighted;
# * scoring the best window of a long query moves the problem: the maximum over k windows
#   of unrelated code still rises with k, so it needs its own correction for k.
#
# The scale depends only on the query, so the lexical order of the hits never changes:
# recall at any rank is exactly what it was. (With a `query_embedding`, which only the
# Python API accepts, the smaller lexical part of a long query leaves the cosine part
# relatively more say.) What changes is the size at which evidence counts as strong. A long query that is on topic throughout becomes more confident with length; a
# few relevant lines inside a long unrelated file do not reach the threshold, because at
# that size they cannot be told from incidental matches.
#
# The reference is the typical size of the benchmark's short fixtures, on which the
# threshold below is calibrated (their median is between 8 and 9). Queries up to that size
# score exactly as they did before normalisation, including one-word queries, whose
# evidence would otherwise be inflated by dividing by a small size.
QUERY_SIZE_REFERENCE = 8.0

# Minimum `score` for a hit to be reported as a confident match. Chosen on the benchmark's
# negative split: the lowest two-decimal value at which at most 5% of the negative fixtures
# still get a canonical hit at or above it. The benchmark recomputes that value on every
# run and reports it next to this constant (`calibration` in the output of
# `python benchmarks/eval_recall.py`, and benchmarks/RESULTS.md), together with what the
# threshold costs on positives. It is an in-sample choice on a small set.
#
# With length normalisation the rule gives a slightly lower value (0.47), because the
# larger negative fixtures now score lower. The constant is kept at 0.5 on purpose: the
# difference is one fixture out of 40, and on 6-line windows of unrelated code 0.47 let
# 6-8% through where 0.5 lets about 5%. The benchmark's `negative_long` split checks that
# this threshold holds from 25 to 200 lines; it is not used to choose it.
CONFIDENCE_THRESHOLD = 0.5

# Minimum `score` for a Tier 2 cluster hit (`tier == "empirical_cluster"`) to be reported
# as confident. It is stricter than `CONFIDENCE_THRESHOLD` because of how many clusters
# there are, not because a cluster's score is worth less.
#
# `no_confident_match` is a statement about the best of all candidates, and the threshold
# above is calibrated for the best of 20 canonical cards. The default query path also
# ranks the unmapped clusters (167 when this was written), and the best of 167 incidental
# scores is higher than the best of 20. Measured on the benchmark's unrelated code (the 40
# `negative` fixtures and the 300 `negative_long` windows) with 0.5 for both tiers:
#
# * one cluster card reached 0.5 less often than one canonical card (0.05% of card-query
#   pairs against 0.12%). Per card the scores are not inflated: `tier_scale` in
#   `suggest_invariants` does its job, and without it 75-95% of the unrelated queries had
#   a confident cluster;
# * yet some cluster reached 0.5 on 10% of the short negatives and 4-8% of the windows, on
#   queries other than the 2-5% the canonical tier already got wrong. Taking the best of a
#   random 20 of the clusters gave 1.9% on the short negatives, and the rate grew in
#   proportion to the number drawn (3.1% at 40, 6.1% at 80, 10% at all 167);
# * the hits came from 17 different clusters, and the shortest third of the cluster cards
#   was the least often near the threshold, so neither a few noisy clusters nor short
#   cards explain it.
#
# The correction is therefore made to the decision and not to the score: `score`,
# `bm25_score` and the order of the hits are what they were, and a cluster needs more
# evidence before it is called confident. Scaling cluster scores down instead would make
# a cluster look weaker than a canonical card with the same evidence, which per card it is
# not, and no one factor fits: the cluster tier was confident four times as often as the
# canonical tier on queries of up to 25 lines and no more often than it at 200.
#
# The value comes from the rule used for `CONFIDENCE_THRESHOLD`, applied to the default
# path as a whole: the lowest two-decimal score at which at most 5% of the negative split
# gets a confident hit from either tier, the canonical tier keeping its own threshold. The
# benchmark recomputes it on every run (`calibration.clusters`) and shows, next to the
# measured rates, what one threshold for both tiers would give. It is not rounded up,
# because the stricter bar has a cost the benchmark cannot show (no fixture is labelled
# with a cluster): queried with the mined code a cluster was built from, 990 snippets of
# 165 clusters, that cluster was confident for 29% at 0.5, 16% at 0.59 and 14% at 0.6.
#
# The rule also over-counts cluster errors. The negatives are only known to match no
# canonical card, and clusters describe checks generic enough to occur in them: fixture
# `neg-ind-19` rejects a version string that does not split into three parts, and the
# cluster it scored 0.58 on is "Split string has the expected number of parts". Negatives
# checked against the clusters as well would probably give a lower threshold than this.
#
# The value depends on the number of clusters and on their vocabulary. Check it when
# `data/mined/` is regenerated; the benchmark tests bound the with-clusters rate.
CLUSTER_CONFIDENCE_THRESHOLD = 0.59


def confidence_threshold_for(tier: str) -> float:
    """Score a hit of `tier` must reach to be `confident` (see the two constants above)."""
    return CLUSTER_CONFIDENCE_THRESHOLD if tier == "empirical_cluster" else CONFIDENCE_THRESHOLD


# A low k1 saturates term frequency quickly: cards are short, and a word repeated across
# a card's fields is one signal, not several.
_BM25_K1 = 0.6
_BM25_B = 0.75
_CONCEPT_PREFIX = "~"
_PHRASE_TRIGGER = ""
_PORTER_NO_UNDOUBLE = frozenset("lsz")


def _undouble(stem: str) -> str:
    if len(stem) > 3 and stem[-1] == stem[-2] and stem[-1] not in _PORTER_NO_UNDOUBLE:
        return stem[:-1]
    return stem


def _stem(token: str) -> str:
    """Light deterministic suffix stripper: plural, -ed, -ing and a final -e."""
    t = token
    if len(t) > 4 and t.endswith("ies"):
        t = t[:-3] + "y"
    elif len(t) > 4 and t.endswith(("sses", "shes", "ches", "xes", "zes")):
        t = t[:-2]
    elif len(t) > 2 and t.endswith("s") and not t.endswith(("ss", "us", "is")):
        t = t[:-1]
    if len(t) > 4 and t.endswith("ied"):
        t = t[:-3] + "y"
    elif len(t) > 5 and t.endswith("ing"):
        t = _undouble(t[:-3])
    elif len(t) > 4 and t.endswith("ed") and not t.endswith("eed"):
        t = _undouble(t[:-2])
    if len(t) > 3 and t.endswith("e"):
        t = t[:-1]
    return t


def _build_concept_index() -> tuple[
    dict[str, tuple[str, ...]], dict[tuple[str, ...], tuple[str, ...]]
]:
    single: dict[str, list[str]] = {}
    phrases: dict[tuple[str, ...], list[str]] = {}
    for concept, members in CONCEPT_LEXICON.items():
        for member in members:
            stems = tuple(_stem(tok) for tok in _tokenize_doc(member))
            if not stems:
                continue
            if len(stems) == 1:
                bucket = single.setdefault(stems[0], [])
            else:
                bucket = phrases.setdefault(stems, [])
            if concept not in bucket:
                bucket.append(concept)
    return (
        {k: tuple(v) for k, v in single.items()},
        {k: tuple(v) for k, v in phrases.items()},
    )


_RANK_STOP_STEMS = frozenset(_stem(word) for word in _RANK_STOPWORDS)
_GENERIC_STEMS = frozenset(_stem(word) for word in GENERIC_CODE_WORDS)
_CONCEPT_SINGLE, _CONCEPT_PHRASES = _build_concept_index()
_PHRASE_LENGTHS = tuple(sorted({len(k) for k in _CONCEPT_PHRASES}))


@dataclass
class _Analysis:
    """Ranking terms of one text: stems and `~concept` keys, with how each concept arose."""

    terms: list[str] = field(default_factory=list)
    surface: dict[str, str] = field(default_factory=dict)
    # concept key -> stems of the single words that produced it (`_PHRASE_TRIGGER` for a phrase)
    triggers: dict[str, set[str]] = field(default_factory=dict)


def _analyze(text: str, *, expand_concepts: bool = True) -> _Analysis:
    """Turn text into ranking terms (stems plus `~concept` keys) and their surface forms."""
    raw = _tokenize_doc(text)
    stems = [_stem(tok) for tok in raw]
    out = _Analysis()
    for tok, stem in zip(raw, stems, strict=True):
        if tok in _RANK_STOPWORDS or stem in _RANK_STOP_STEMS:
            continue
        out.terms.append(stem)
        out.surface.setdefault(stem, tok)
        if expand_concepts:
            for concept in _CONCEPT_SINGLE.get(stem, ()):
                key = _CONCEPT_PREFIX + concept
                out.terms.append(key)
                out.surface.setdefault(key, tok)
                out.triggers.setdefault(key, set()).add(stem)
    if expand_concepts:
        for n in _PHRASE_LENGTHS:
            for i in range(len(stems) - n + 1):
                for concept in _CONCEPT_PHRASES.get(tuple(stems[i : i + n]), ()):
                    key = _CONCEPT_PREFIX + concept
                    out.terms.append(key)
                    out.surface.setdefault(key, " ".join(raw[i : i + n]))
                    out.triggers.setdefault(key, set()).add(_PHRASE_TRIGGER)
    return out


def _query_weights(analysis: _Analysis) -> dict[str, float]:
    """Per-term query weights: generic code words and synonym matches count for less."""
    weights: dict[str, float] = {}
    for term in dict.fromkeys(analysis.terms):
        if not term.startswith(_CONCEPT_PREFIX):
            weights[term] = GENERIC_WEIGHT if term in _GENERIC_STEMS else 1.0
    for term in dict.fromkeys(analysis.terms):
        if term.startswith(_CONCEPT_PREFIX):
            factor = max(
                1.0 if trig == _PHRASE_TRIGGER else weights.get(trig, 1.0)
                for trig in analysis.triggers[term]
            )
            weights[term] = CONCEPT_WEIGHT * factor
    return weights


def _length_scale(weights: dict[str, float]) -> float:
    """Factor in (0, 1] that puts the evidence of a query of any size on one scale.

    See `QUERY_SIZE_REFERENCE`: 1.0 up to the reference size, then `sqrt(reference / size)`.
    """
    size = sum(w for term, w in weights.items() if not term.startswith(_CONCEPT_PREFIX))
    return math.sqrt(QUERY_SIZE_REFERENCE / max(size, QUERY_SIZE_REFERENCE))


class _Bm25Corpus:
    """BM25 statistics over one tier's cards. Scores are raw (never rescaled per query)."""

    def __init__(self, docs: list[list[str]]) -> None:
        self.tfs = [Counter(doc) for doc in docs]
        self.lengths = [len(doc) for doc in docs]
        self.n_docs = len(docs)
        self.avgdl = (sum(self.lengths) / self.n_docs) if self.n_docs else 0.0
        self.df: Counter[str] = Counter()
        for tf in self.tfs:
            self.df.update(tf.keys())

    def idf(self, term: str) -> float:
        df = self.df.get(term, 0)
        return math.log(1.0 + (self.n_docs - df + 0.5) / (df + 0.5))

    @property
    def unit_idf(self) -> float:
        """IDF of a term that occurs in exactly one document of this corpus."""
        return math.log(1.0 + (self.n_docs - 0.5) / 1.5)

    def score(
        self,
        weights: dict[str, float],
        triggers: dict[str, set[str]],
        idx: int,
    ) -> tuple[float, list[str]]:
        """Raw BM25 of the weighted query against document `idx`, plus the matched terms.

        Literal terms are credited first. A concept is credited only when none of the
        query tokens that produced it already matched the document literally.
        """
        tf = self.tfs[idx]
        norm = _BM25_K1 * (1.0 - _BM25_B + _BM25_B * (self.lengths[idx] / max(self.avgdl, 1.0)))
        total = 0.0
        matched: list[str] = []
        credited: set[str] = set()
        for want_concept in (False, True):
            for term, weight in weights.items():
                if term.startswith(_CONCEPT_PREFIX) != want_concept:
                    continue
                freq = tf.get(term, 0)
                if not freq:
                    continue
                if want_concept and credited.intersection(triggers.get(term, ())):
                    continue
                total += weight * self.idf(term) * (freq * (_BM25_K1 + 1.0)) / (freq + norm)
                matched.append(term)
                if not want_concept:
                    credited.add(term)
        return total, matched


def _matched_surface_terms(matched: list[str], surface: dict[str, str]) -> list[str]:
    """Human-readable evidence: literal query tokens, then `surface~concept` synonym hits."""
    out = [surface[t] for t in matched if not t.startswith(_CONCEPT_PREFIX)]
    out.extend(f"{surface[t]}{t}" for t in matched if t.startswith(_CONCEPT_PREFIX))
    return out


def materialize_vss_table(
    conn: duckdb.DuckDBPyConnection,
    source_table: str,
    dim: int,
    target_table: str | None = None,
    create_hnsw: bool = False,
) -> dict[str, Any]:
    """Materialize a fixed-dimension `FLOAT[dim]` projection table for DuckDB VSS HNSW."""
    if dim <= 0:
        raise ValueError("dim must be positive")
    config: dict[str, tuple[str, str]] = {
        "canonical_invariants": ("invariant_id", "embedding"),
        "mined_predicates": ("predicate_id", "embedding"),
        "invariant_clusters": ("cluster_id", "centroid"),
    }
    if source_table not in config:
        raise ValueError(f"Unsupported source_table: {source_table}")

    pk_col, vec_col = config[source_table]
    dest = target_table or f"{source_table}_vss_{dim}"

    conn.execute(f"DROP TABLE IF EXISTS {dest}")
    conn.execute(
        f"""
        CREATE TABLE {dest} (
            {pk_col} VARCHAR PRIMARY KEY,
            vec FLOAT[{dim}] NOT NULL
        )
        """
    )
    conn.execute(
        f"""
        INSERT INTO {dest} ({pk_col}, vec)
        SELECT {pk_col}, {vec_col}::FLOAT[{dim}]
        FROM {source_table}
        WHERE {vec_col} IS NOT NULL
          AND length({vec_col}) = {dim}
        """
    )

    row = conn.execute(f"SELECT COUNT(*) FROM {dest}").fetchone()
    row_count = int(row[0]) if row else 0

    hnsw_created = False
    hnsw_error: str | None = None
    if create_hnsw and row_count > 0:
        try:
            conn.execute("INSTALL vss")
            conn.execute("LOAD vss")
            conn.execute(
                f"CREATE INDEX idx_{dest}_hnsw ON {dest} USING HNSW (vec) WITH (metric = 'cosine')"
            )
            hnsw_created = True
        except duckdb.Error as exc:
            hnsw_error = str(exc)

    return {
        "table": dest,
        "source_table": source_table,
        "dim": dim,
        "row_count": row_count,
        "hnsw_created": hnsw_created,
        "hnsw_error": hnsw_error,
    }


@dataclass
class QueryHit:
    """Single ranked hit from the hybrid Autogram + BM25 (+ optional vector) ranker."""

    tier: str
    item_id: str
    name: str
    structural_pattern: str | None
    domains: list[str]
    summary: str
    formalized: bool
    empirical_predicate_count: int
    lean_symbols: list[str]
    when_to_use: list[str]
    common_exceptions: list[str]
    inductive_helpers: list[str]
    score: float
    bm25_score: float
    autogram_score: float
    vector_score: float
    confident: bool = False
    matched_terms: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Serialize hit to JSON-friendly dictionary."""
        return {
            "tier": self.tier,
            "id": self.item_id,
            "name": self.name,
            "structural_pattern": self.structural_pattern,
            "domains": self.domains,
            "summary": self.summary,
            "formalized": self.formalized,
            "empirical_predicate_count": self.empirical_predicate_count,
            "lean_symbols": self.lean_symbols,
            "when_to_use": self.when_to_use,
            "common_exceptions": self.common_exceptions,
            "inductive_helpers": self.inductive_helpers,
            "score": round(self.score, 4),
            "confident": self.confident,
            "matched_terms": self.matched_terms,
            "bm25_score": round(self.bm25_score, 4),
            "autogram_score": round(self.autogram_score, 4),
            "vector_score": round(self.vector_score, 4),
        }


def _check_filter(name: str, value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise TypeError(f"{name} must be a string, got {type(value).__name__}")
    return value or None


def _fetch_candidates(
    conn: duckdb.DuckDBPyConnection,
    *,
    query_embedding: list[float] | None,
    include_unmapped_clusters: bool,
) -> list[dict[str, Any]]:
    """Load every searchable card (both tiers) with its optional cosine similarity."""

    def vec_expr(column: str) -> tuple[str, list[Any]]:
        if query_embedding is None:
            return "0.0::DOUBLE AS vec_sim", []
        dim = len(query_embedding)
        sql = (
            f"CASE WHEN {column} IS NOT NULL AND length({column}) = {dim} "
            f"THEN COALESCE(list_cosine_similarity({column}, ?::FLOAT[]), 0.0) "
            "ELSE 0.0 END AS vec_sim"
        )
        return sql, [query_embedding]

    candidates: list[dict[str, Any]] = []
    expr, params = vec_expr("embedding")
    rows = conn.execute(
        f"""
        SELECT invariant_id, name, structural_pattern, domains, summary, when_to_use,
               common_exceptions, inductive_helpers, empirical_predicate_count, lean_symbols,
               {expr}
        FROM v_agent_invariant_catalog
        ORDER BY invariant_id ASC
        """,
        params,
    ).fetchall()
    for inv_id, name, pattern, domains, summary, w2u, excs, helpers, emp, syms, vec in rows:
        domains, w2u, excs, helpers, syms = (
            list(x or []) for x in (domains, w2u, excs, helpers, syms)
        )
        candidates.append(
            {
                "tier": "canonical",
                "id": inv_id,
                "name": name,
                "structural_pattern": pattern,
                "domains": domains,
                "summary": summary,
                "formalized": len(syms) > 0,
                "empirical_predicate_count": int(emp or 0),
                "lean_symbols": syms,
                "when_to_use": w2u,
                "common_exceptions": excs,
                "inductive_helpers": helpers,
                "card_text": " ".join(
                    [inv_id, name, pattern or "", " ".join(domains), summary, " ".join(w2u),
                     " ".join(excs), " ".join(helpers)]
                ),
                "vec_sim": max(0.0, float(vec or 0.0)),
            }
        )  # fmt: skip

    if include_unmapped_clusters:
        expr, params = vec_expr("centroid")
        rows = conn.execute(
            f"""
            SELECT cluster_id, label, structural_hint, domain_hints, summary, member_count, {expr}
            FROM v_agent_unmapped_clusters
            ORDER BY cluster_id ASC
            """,
            params,
        ).fetchall()
        for cid, label, hint, dom_hints, summary, member_count, vec in rows:
            dom_hints = list(dom_hints or [])
            summary_str = summary or ""
            candidates.append(
                {
                    "tier": "empirical_cluster",
                    "id": cid,
                    "name": label,
                    "structural_pattern": hint,
                    "domains": dom_hints,
                    "summary": summary_str,
                    "formalized": False,
                    "empirical_predicate_count": int(member_count or 0),
                    "lean_symbols": [],
                    "when_to_use": [],
                    "common_exceptions": [],
                    "inductive_helpers": [],
                    "card_text": " ".join(
                        [cid, label, hint or "", " ".join(dom_hints), summary_str]
                    ),
                    "vec_sim": max(0.0, float(vec or 0.0)),
                }
            )
    return candidates


def card_texts(
    conn: duckdb.DuckDBPyConnection,
    *,
    include_unmapped_clusters: bool = False,
) -> dict[str, str]:
    """Return `{item_id: card text}` exactly as the ranker indexes it (for baselines/audits)."""
    candidates = _fetch_candidates(
        conn, query_embedding=None, include_unmapped_clusters=include_unmapped_clusters
    )
    return {item["id"]: item["card_text"] for item in candidates}


def card_tokens(text: str) -> list[str]:
    """Identifier tokens of `text` (shared tokenizer, duplicates kept, no stemming)."""
    return _tokenize_doc(text)


def suggest_invariants(
    conn: duckdb.DuckDBPyConnection,
    query_text: str,
    *,
    query_embedding: list[float] | None = None,
    domain: str | None = None,
    structural_pattern: str | None = None,
    include_unmapped_clusters: bool = True,
    limit: int = 10,
    expand_concepts: bool = True,
) -> dict[str, Any]:
    """Rank catalog items for a code/DDL/spec snippet and say whether any match is confident.

    Scoring is the same function on every query, so scores are comparable across queries:

    * `bm25_score`: raw BM25 of the query's identifier tokens against the item's card text.
      Tokens are split by `tokenize_identifier` and lightly stemmed. Words in
      `GENERIC_CODE_WORDS` count at `GENERIC_WEIGHT`; a token the card lacks can still match
      through a `CONCEPT_LEXICON` synonym at `CONCEPT_WEIGHT`. Document statistics come from
      all cards of the item's tier, never from the query or its filters, and Tier 2 scores
      are rescaled so that a term unique to one card weighs the same in both tiers. It is
      a sum over the query's terms and so grows with the amount of text.
    * `score = e / (e + SCORE_HALF_SATURATION)`, a fixed squash to [0, 1), where `e` is
      `bm25_score` scaled for the size of the query: unchanged up to `QUERY_SIZE_REFERENCE`
      and multiplied by `sqrt(QUERY_SIZE_REFERENCE / size)` above it (see the comment on
      that constant). The scale is the same for every hit of a query, so it never changes
      their lexical order. No tier gets a bonus.
    * With `query_embedding`, `score = 0.7 * lexical + 0.3 * cosine`. The CLI and the MCP
      server never pass an embedding; this path is for API users who bring their own model.
    * `autogram_score` is the share of the query's identifier tokens found in the card
      (directly or through a concept). It is reported for inspection and breaks ties.
    * `matched_terms` lists the evidence: literal tokens, then `token~concept` synonym hits.

    A hit is `confident` when its lexical score reaches the threshold of its tier:
    `CONFIDENCE_THRESHOLD` for a canonical card, the stricter `CLUSTER_CONFIDENCE_THRESHOLD`
    for a Tier 2 cluster. There are many more clusters than cards, so the best of them
    scores higher on unrelated code; the higher bar keeps the query as a whole as rarely
    confident by accident with clusters as without. Scores and ranks are not adjusted, so
    a cluster that is not confident can be listed above a canonical card that is: read the
    flag, not the position. `confidence_threshold` in the result is the canonical one.

    Items with no evidence at all are not returned, so an empty or unrelated query returns
    no hits. `no_confident_match` is true when no returned hit is confident; whatever is
    returned then is a list of low-confidence leads, not suggestions.

    Because of the size scaling, unrelated code is no more likely to be called confident
    at 200 lines than at 6. The cost is that a few relevant lines inside a long unrelated
    file usually stay below the threshold: pass the relevant function, not the file.
    """
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise TypeError(f"limit must be an integer, got {type(limit).__name__}")
    if limit < 1:
        raise ValueError(f"limit must be >= 1, got {limit}")
    if not isinstance(query_text, str):
        raise TypeError(f"query_text must be a string, got {type(query_text).__name__}")
    domain = _check_filter("domain", domain)
    structural_pattern = _check_filter("structural_pattern", structural_pattern)

    report: dict[str, Any] = {
        "results": [],
        "no_confident_match": True,
        "confidence_threshold": CONFIDENCE_THRESHOLD,
    }
    query = _analyze(query_text, expand_concepts=expand_concepts)
    if not query.terms and query_embedding is None:
        return report

    weights = _query_weights(query)
    length_scale = _length_scale(weights)
    surface = query.surface
    literal_terms = [t for t in weights if not t.startswith(_CONCEPT_PREFIX)]

    candidates = _fetch_candidates(
        conn,
        query_embedding=query_embedding,
        include_unmapped_clusters=include_unmapped_clusters,
    )
    by_tier: dict[str, list[int]] = {}
    for idx, item in enumerate(candidates):
        by_tier.setdefault(item["tier"], []).append(idx)
    corpora = {
        tier: _Bm25Corpus(
            [
                _analyze(candidates[i]["card_text"], expand_concepts=expand_concepts).terms
                for i in idxs
            ]
        )
        for tier, idxs in by_tier.items()
    }
    canonical_unit = corpora["canonical"].unit_idf if "canonical" in corpora else None

    hits: list[QueryHit] = []
    for tier, idxs in by_tier.items():
        corpus = corpora[tier]
        tier_scale = 1.0
        if canonical_unit is not None and corpus.unit_idf > 0:
            tier_scale = canonical_unit / corpus.unit_idf
        for pos, cand_idx in enumerate(idxs):
            item = candidates[cand_idx]
            if domain and domain not in item["domains"]:
                continue
            if structural_pattern and item["structural_pattern"] != structural_pattern:
                continue
            bm25_raw, matched = corpus.score(weights, query.triggers, pos)
            bm25_val = bm25_raw * tier_scale
            evidence = bm25_val * length_scale
            lexical = evidence / (evidence + SCORE_HALF_SATURATION)
            vec_val = item["vec_sim"]
            combined = lexical if query_embedding is None else 0.7 * lexical + 0.3 * vec_val
            if combined <= 0.0:
                continue

            covered = {t for t in matched if not t.startswith(_CONCEPT_PREFIX)}
            covered.update(
                _stem(tok)
                for t in matched
                if t.startswith(_CONCEPT_PREFIX)
                for tok in surface[t].split()
            )
            coverage = len(covered.intersection(literal_terms)) / max(len(literal_terms), 1)
            hits.append(
                QueryHit(
                    tier=item["tier"],
                    item_id=item["id"],
                    name=item["name"],
                    structural_pattern=item["structural_pattern"],
                    domains=item["domains"],
                    summary=item["summary"],
                    formalized=item["formalized"],
                    empirical_predicate_count=item["empirical_predicate_count"],
                    lean_symbols=item["lean_symbols"],
                    when_to_use=item["when_to_use"],
                    common_exceptions=item["common_exceptions"],
                    inductive_helpers=item["inductive_helpers"],
                    score=combined,
                    bm25_score=bm25_val,
                    autogram_score=coverage,
                    vector_score=vec_val,
                    confident=lexical >= confidence_threshold_for(item["tier"]),
                    matched_terms=_matched_surface_terms(matched, surface),
                )
            )

    hits.sort(
        key=lambda h: (
            -h.score,
            -h.autogram_score,
            0 if h.formalized else 1,
            -h.empirical_predicate_count,
            h.item_id,
        )
    )
    top = hits[:limit]
    report["results"] = [h.to_dict() for h in top]
    report["no_confident_match"] = not any(h.confident for h in top)
    return report


def hybrid_query(
    conn: duckdb.DuckDBPyConnection,
    query_text: str,
    *,
    query_embedding: list[float] | None = None,
    domain: str | None = None,
    structural_pattern: str | None = None,
    include_unmapped_clusters: bool = True,
    limit: int = 10,
) -> list[dict[str, Any]]:
    """Run hybrid Autogram + BM25 + optional cosine-similarity retrieval across both tiers.

    Returns the ranked hits of `suggest_invariants` (which also reports
    `no_confident_match`). Each hit carries a `score` on one scale for every query, whatever
    its length, a `confident` flag and the `matched_terms` that produced it. An empty query
    returns no hits.
    """
    return suggest_invariants(
        conn,
        query_text,
        query_embedding=query_embedding,
        domain=domain,
        structural_pattern=structural_pattern,
        include_unmapped_clusters=include_unmapped_clusters,
        limit=limit,
    )["results"]
