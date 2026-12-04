"""invariant-miner: mining, clustering, retrieval, and DuckDB storage for invariant-db."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from invariant_miner._version import __version__
from invariant_miner.cluster_review import apply_cluster_labels, dump_clusters_for_review
from invariant_miner.db import DEFAULT_SCHEMA_PATH, init_db
from invariant_miner.exporter import export_catalog_clean, verify_catalog_up_to_date
from invariant_miner.models import (
    AgentInvariantCatalogEntry,
    CanonicalInvariant,
    ClusterMembership,
    InvariantCluster,
    InvariantClusterLink,
    LeanBinding,
    MinedPredicate,
    Repo,
)
from invariant_miner.query import extract_code_signals, hybrid_query, materialize_vss_table
from invariant_miner.snapshots import export_snapshots, load_snapshots, rebuild_db

if TYPE_CHECKING:
    from invariant_miner.lean_check import check_canonical_coverage, generate_bindings_check
    from invariant_miner.site_builder import build_site, build_site_payload

_LAZY_EXPORTS: dict[str, str] = {
    "check_canonical_coverage": "invariant_miner.lean_check",
    "generate_bindings_check": "invariant_miner.lean_check",
    "build_site": "invariant_miner.site_builder",
    "build_site_payload": "invariant_miner.site_builder",
}


def __getattr__(name: str) -> Any:
    # Lazy-load `lean_check` (and `site_builder`, which imports it) so
    # `python -m invariant_miner.lean_check` triggers no runpy warning.
    mod_name = _LAZY_EXPORTS.get(name)
    if mod_name is not None:
        import importlib

        return getattr(importlib.import_module(mod_name), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "DEFAULT_SCHEMA_PATH",
    "AgentInvariantCatalogEntry",
    "CanonicalInvariant",
    "ClusterMembership",
    "InvariantCluster",
    "InvariantClusterLink",
    "LeanBinding",
    "MinedPredicate",
    "Repo",
    "__version__",
    "apply_cluster_labels",
    "build_site",
    "build_site_payload",
    "check_canonical_coverage",
    "dump_clusters_for_review",
    "export_catalog_clean",
    "export_snapshots",
    "extract_code_signals",
    "generate_bindings_check",
    "hybrid_query",
    "init_db",
    "load_snapshots",
    "materialize_vss_table",
    "rebuild_db",
    "verify_catalog_up_to_date",
]
