"""Specification-language extractors: Verus, Dafny, TLA+, Certora CVL, Lean, and SQL."""

from __future__ import annotations

import re

from invariant_miner.extractors.common import _Capture, _one_line, _strip_parens, _trim_span
from invariant_miner.lexing import ParsedSource, match_bracket, split_top_level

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
    rb"^[ \t]*([A-Za-z_][A-Za-z0-9_]*)[ \t]*(\([^)\n]*\))?[ \t]*==",
    re.MULTILINE,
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
    rb"\b(CHECK|UNIQUE|EXCLUDE\s+USING\s+\w+|FOREIGN\s+KEY)\s*\(",
    re.IGNORECASE,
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
