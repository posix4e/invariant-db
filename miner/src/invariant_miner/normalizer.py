"""Expression canonicalizer and Autogram structured card builder."""

from __future__ import annotations

import re

from invariant_miner.extractors import extract_variable_names
from invariant_miner.models import MinedPredicate

_OP_ALIASES: tuple[tuple[str, str], ...] = (
    ("===", "=="),
    ("!==", "!="),
    ("&&", " and "),
    ("||", " or "),
)


def normalize_expression(raw_expr: str, language: str = "") -> str:
    """Canonicalize literals and spacing while preserving Autogram identifiers & operators."""
    expr = raw_expr.strip()
    expr = re.sub(r"0x[0-9a-fA-F]+", "<HEX>", expr)
    expr = re.sub(r"\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'", "<STR>", expr)
    expr = re.sub(r"\b\d+(?:\.\d+)?\b", "<NUM>", expr)
    for src, dst in _OP_ALIASES:
        expr = expr.replace(src, dst)
    expr = re.sub(r"\s+", " ", expr).strip()
    if language:
        return f"[{language.lower()}] {expr}"
    return expr


def build_predicate_card(pred: MinedPredicate) -> str:
    """Build a structured semantic card for embedding a mined predicate."""
    vars_str = " ".join(pred.variable_names) if pred.variable_names else ""
    expr = pred.normalized_expr or pred.raw_expression or ""
    return " | ".join(
        part
        for part in (
            pred.source_kind,
            pred.language,
            vars_str,
            expr,
        )
        if part
    )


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
