"""Pydantic v2 models mirroring db/schema.sql."""

from datetime import datetime

from pydantic import BaseModel, Field, model_validator


class Repo(BaseModel):
    """Crawled repository metadata stored in `repos`."""

    repo_id: str
    url: str
    primary_lang: str | None = None
    license: str | None = None
    stars: int | None = None
    domain_hint: str | None = None
    crawled_at: datetime | None = None


class MinedPredicate(BaseModel):
    """Extracted predicate or guard stored in `mined_predicates`."""

    predicate_id: str
    repo_id: str
    commit_sha: str | None = None
    file_path: str
    line_start: int | None = None
    line_end: int | None = None
    source_kind: str
    language: str
    raw_expression: str | None = None
    normalized_expr: str | None = None
    context_snippet: str | None = None
    variable_names: list[str] = Field(default_factory=list)
    embedding_model: str | None = None
    embedding: list[float] | None = None
    mined_at: datetime | None = None

    @model_validator(mode="after")
    def require_raw_or_normalized(self) -> "MinedPredicate":
        """Ensure either `raw_expression` or `normalized_expr` is populated."""
        if self.raw_expression is None and self.normalized_expr is None:
            raise ValueError("Either raw_expression or normalized_expr must be provided.")
        return self


class InvariantCluster(BaseModel):
    """Semantic predicate cluster stored in `invariant_clusters`."""

    cluster_id: str
    algorithm: str
    label: str
    summary: str | None = None
    structural_hint: str | None = None
    domain_hints: list[str] = Field(default_factory=list)
    member_count: int = 0
    centroid: list[float] | None = None
    created_at: datetime | None = None


class ClusterMembership(BaseModel):
    """Cluster-to-predicate assignment stored in `cluster_memberships`."""

    cluster_id: str
    predicate_id: str
    confidence: float | None = None


class CanonicalInvariant(BaseModel):
    """Canonical invariant entry stored in `canonical_invariants`."""

    invariant_id: str
    name: str
    structural_pattern: str
    domains: list[str] = Field(default_factory=list)
    summary: str
    formal_sketch: str | None = None
    when_to_use: list[str] = Field(default_factory=list)
    common_exceptions: list[str] = Field(default_factory=list)
    inductive_helpers: list[str] = Field(default_factory=list)
    embedding_model: str | None = None
    embedding: list[float] | None = None
    updated_at: datetime | None = None


class InvariantClusterLink(BaseModel):
    """Provenance link stored in `invariant_cluster_links`."""

    invariant_id: str
    cluster_id: str
    support_notes: str | None = None


class LeanBinding(BaseModel):
    """Link from a canonical invariant to a Lean 4 symbol in `lean_bindings`."""

    binding_id: str
    invariant_id: str
    lean_module: str
    lean_symbol: str
    kind: str
    verified_in_ci: bool = False
    notes: str | None = None


class AgentInvariantCatalogEntry(CanonicalInvariant):
    """Catalog row returned by `v_agent_invariant_catalog`."""

    empirical_predicate_count: int = 0
    lean_symbols: list[str] = Field(default_factory=list)
