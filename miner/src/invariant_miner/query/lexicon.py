"""Ranking-time concept lexicon, stemming, and text analysis."""

from __future__ import annotations

import functools
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from invariant_miner.query.tokens import _tokenize_doc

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
    # --- application security and boundary safety ---
    "xss": (
        "xss", "cross site scripting", "script injection", "htmlspecialchars", "dompurify",
        "innerhtml", "outerhtml", "dangerouslysetinnerhtml", "escape html", "html escape",
        "encode html", "html encode", "markup", "metacharacter", "character entity",
        "html entity", "autoescape", "csp", "sanitize html",
    ),
    "sanitize": (
        "sanitize", "sanitizer", "sanitization", "sanitise", "scrub", "cleanse", "neutralize",
        "untainted", "tainted", "taint",
    ),
    "traversal": (
        "traversal", "path traversal", "directory traversal", "dotdot", "realpath",
        "canonicalize", "canonicalization", "abspath", "normpath", "chroot", "jail", "basedir",
        "rootdir", "symlink", "lstat", "readlink", "openat", "zip slip", "zipslip", "lfi",
    ),
    "exhaustion": (
        "exhaustion", "oom", "out of memory", "dos", "denial of service", "redos", "zip bomb",
        "billion laughs", "max bytes", "max payload", "max body", "max depth", "max memory",
        "content length", "allocation limit", "memory limit", "memory budget", "body limit",
        "payload limit", "oversized", "unbounded",
    ),
    "redact": (
        "redact", "redacted", "redaction", "confidential", "secret", "secrets", "pii", "ssn",
        "password hash", "signing key", "sensitive", "stack trace", "stacktrace", "traceback",
        "noninterference", "non interference", "info leak", "information disclosure",
        "information exposure", "censor", "anonymize",
    ),
    "allowlist": (
        "allowlist", "allowlisted", "allow list", "whitelist", "whitelisted", "white list",
        "untrusted", "malformed", "schema validation", "charset", "permitted scheme",
        "allowed scheme", "safe scheme", "input validation",
    ),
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
        "hide", "html", "http", "id", "idx", "image", "impl", "index", "info", "init", "input", "insert",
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


@dataclass(frozen=True)
class _Analysis:
    """Ranking terms of one text: stems and `~concept` keys, with how each concept arose."""

    terms: tuple[str, ...] = ()
    surface: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    # concept key -> stems of the single words that produced it (`_PHRASE_TRIGGER` for a phrase)
    triggers: Mapping[str, frozenset[str]] = field(default_factory=lambda: MappingProxyType({}))


@functools.lru_cache(maxsize=16_384)
def _analyze_cached(text: str, expand_concepts: bool) -> _Analysis:
    raw = _tokenize_doc(text)
    stems = [_stem(tok) for tok in raw]
    terms: list[str] = []
    surface: dict[str, str] = {}
    triggers: dict[str, set[str]] = {}
    for tok, stem in zip(raw, stems, strict=True):
        if tok in _RANK_STOPWORDS or stem in _RANK_STOP_STEMS:
            continue
        terms.append(stem)
        surface.setdefault(stem, tok)
        if expand_concepts:
            for concept in _CONCEPT_SINGLE.get(stem, ()):
                key = _CONCEPT_PREFIX + concept
                terms.append(key)
                surface.setdefault(key, tok)
                triggers.setdefault(key, set()).add(stem)
    if expand_concepts:
        for n in _PHRASE_LENGTHS:
            for i in range(len(stems) - n + 1):
                for concept in _CONCEPT_PHRASES.get(tuple(stems[i : i + n]), ()):
                    key = _CONCEPT_PREFIX + concept
                    terms.append(key)
                    surface.setdefault(key, " ".join(raw[i : i + n]))
                    triggers.setdefault(key, set()).add(_PHRASE_TRIGGER)
    return _Analysis(
        terms=tuple(terms),
        surface=MappingProxyType(surface),
        triggers=MappingProxyType({k: frozenset(v) for k, v in triggers.items()}),
    )


def _analyze(text: str, *, expand_concepts: bool = True) -> _Analysis:
    """Turn text into ranking terms (stems plus `~concept` keys) and their surface forms."""
    return _analyze_cached(text, expand_concepts)
