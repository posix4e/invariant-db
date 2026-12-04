-- Canonical DuckDB schema for invariant-db.
-- Non-embedding tables are versioned in git (curated JSONL + compact mined Parquet);
-- per-model float embedding Parquet artifacts live on GitHub Releases and hydrate
-- the FLOAT[] columns locally. Binary .duckdb files are excluded from git.

CREATE TABLE IF NOT EXISTS repos (
    repo_id VARCHAR PRIMARY KEY,
    url VARCHAR NOT NULL,
    primary_lang VARCHAR,
    license VARCHAR,
    stars INTEGER,
    domain_hint VARCHAR,
    crawled_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS mined_predicates (
    predicate_id VARCHAR PRIMARY KEY,
    repo_id VARCHAR NOT NULL REFERENCES repos(repo_id),
    commit_sha VARCHAR,
    file_path VARCHAR NOT NULL,
    line_start INTEGER,
    line_end INTEGER,
    source_kind VARCHAR NOT NULL,
    language VARCHAR NOT NULL,
    -- License policy (ADR-7): for repositories whose license is not in the permissive
    -- allow-list, raw_expression and context_snippet are NULL and normalized_expr holds an
    -- identifier-abstracted shape (`not (v1 > v2.v3)`), never upstream identifiers.
    -- The CHECK below only guarantees a row has some text; the policy itself is enforced by
    -- the extractor and by `python -m invariant_miner.quality --check` in CI.
    raw_expression VARCHAR,
    normalized_expr VARCHAR,
    context_snippet VARCHAR,
    variable_names VARCHAR[],
    embedding_model VARCHAR,
    -- Kept model-agnostic as FLOAT[]; when scaling past ~50k rows, materialize a
    -- fixed-dimension FLOAT[D] projection table indexed with DuckDB VSS (HNSW).
    embedding FLOAT[],
    mined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    CHECK (raw_expression IS NOT NULL OR normalized_expr IS NOT NULL)
);

CREATE TABLE IF NOT EXISTS invariant_clusters (
    cluster_id VARCHAR PRIMARY KEY,
    algorithm VARCHAR NOT NULL,
    label VARCHAR NOT NULL,
    summary VARCHAR,
    structural_hint VARCHAR,
    domain_hints VARCHAR[],
    member_count INTEGER DEFAULT 0,
    centroid FLOAT[],
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS cluster_memberships (
    cluster_id VARCHAR NOT NULL REFERENCES invariant_clusters(cluster_id),
    predicate_id VARCHAR NOT NULL REFERENCES mined_predicates(predicate_id),
    confidence DOUBLE,
    PRIMARY KEY (cluster_id, predicate_id)
);

CREATE TABLE IF NOT EXISTS canonical_invariants (
    invariant_id VARCHAR PRIMARY KEY,
    name VARCHAR NOT NULL,
    structural_pattern VARCHAR NOT NULL,
    domains VARCHAR[],
    summary VARCHAR NOT NULL,
    formal_sketch VARCHAR,
    when_to_use VARCHAR[],
    common_exceptions VARCHAR[],
    inductive_helpers VARCHAR[],
    embedding_model VARCHAR,
    embedding FLOAT[],
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS invariant_cluster_links (
    invariant_id VARCHAR NOT NULL REFERENCES canonical_invariants(invariant_id),
    cluster_id VARCHAR NOT NULL REFERENCES invariant_clusters(cluster_id),
    support_notes VARCHAR,
    PRIMARY KEY (invariant_id, cluster_id)
);

CREATE TABLE IF NOT EXISTS lean_bindings (
    binding_id VARCHAR PRIMARY KEY,
    invariant_id VARCHAR NOT NULL REFERENCES canonical_invariants(invariant_id),
    lean_module VARCHAR NOT NULL,
    lean_symbol VARCHAR NOT NULL,
    kind VARCHAR NOT NULL,
    verified_in_ci BOOLEAN DEFAULT FALSE,
    notes VARCHAR
);

-- Tier 1 agent catalog: curated canonical invariants with pre-aggregated
-- empirical cluster support and CI-verified Lean 4 symbols.
CREATE OR REPLACE VIEW v_agent_invariant_catalog AS
WITH cluster_stats AS (
    SELECT
        icl.invariant_id,
        SUM(COALESCE(ic.member_count, 0))::BIGINT AS empirical_predicate_count
    FROM invariant_cluster_links AS icl
    JOIN invariant_clusters AS ic
        ON ic.cluster_id = icl.cluster_id
    WHERE COALESCE(ic.structural_hint, '') <> 'Noise'
    GROUP BY icl.invariant_id
),
lean_stats AS (
    SELECT
        lb.invariant_id,
        LIST(
            lb.lean_module || '.' || lb.lean_symbol
            ORDER BY lb.lean_module, lb.lean_symbol
        ) AS lean_symbols
    FROM lean_bindings AS lb
    GROUP BY lb.invariant_id
)
SELECT
    ci.invariant_id,
    ci.name,
    ci.structural_pattern,
    ci.domains,
    ci.summary,
    ci.formal_sketch,
    ci.when_to_use,
    ci.common_exceptions,
    ci.inductive_helpers,
    ci.embedding_model,
    ci.embedding,
    ci.updated_at,
    COALESCE(cs.empirical_predicate_count, 0)::BIGINT AS empirical_predicate_count,
    COALESCE(ls.lean_symbols, []::VARCHAR[]) AS lean_symbols
FROM canonical_invariants AS ci
LEFT JOIN cluster_stats AS cs
    ON cs.invariant_id = ci.invariant_id
LEFT JOIN lean_stats AS ls
    ON ls.invariant_id = ci.invariant_id;

-- Tier 2 open empirical clusters: reviewed clusters with a coherent theme that are not
-- linked to a canonical invariant (clusters reviewed as `Noise` are excluded). They are
-- informal evidence only; nothing about them is machine-checked.
CREATE OR REPLACE VIEW v_agent_unmapped_clusters AS
SELECT
    ic.cluster_id,
    ic.algorithm,
    ic.label,
    ic.summary,
    ic.structural_hint,
    ic.domain_hints,
    ic.member_count,
    ic.centroid,
    ic.created_at
FROM invariant_clusters AS ic
LEFT JOIN invariant_cluster_links AS icl
    ON icl.cluster_id = ic.cluster_id
WHERE icl.cluster_id IS NULL
  AND COALESCE(ic.structural_hint, '') <> 'Noise';
