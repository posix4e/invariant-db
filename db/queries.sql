-- Example SQL + vector-similarity queries for coding & verification agents.

-- 1. Browse the agent catalog ranked by empirical GitHub support.
SELECT
    invariant_id,
    name,
    structural_pattern,
    domains,
    empirical_predicate_count,
    lean_symbols
FROM v_agent_invariant_catalog
ORDER BY empirical_predicate_count DESC, name ASC;

-- 2. Filter the catalog by domain and structural pattern.
SELECT
    invariant_id,
    name,
    summary,
    when_to_use,
    common_exceptions,
    inductive_helpers,
    lean_symbols
FROM v_agent_invariant_catalog
WHERE list_contains(domains, 'ledger')
  AND structural_pattern = 'Conserved';

-- 3. Semantic vector similarity search over canonical_invariants.
-- Replace the literal query vector with your embedding model's output.
-- Note: For large fixed-dimension embeddings FLOAT[N], DuckDB's `vss` extension
-- can be enabled (`INSTALL vss; LOAD vss; CREATE INDEX ... USING HNSW (...)`)
-- for accelerated cosine similarity search.
SELECT
    invariant_id,
    name,
    structural_pattern,
    domains,
    list_cosine_similarity(embedding, [0.1, 0.2, 0.3]::FLOAT[]) AS similarity
FROM canonical_invariants
WHERE embedding IS NOT NULL
  AND length(embedding) = 3
ORDER BY similarity DESC
LIMIT 10;

-- 4. Hybrid SQL + vector query over mined_predicates matching variable hints.
SELECT
    mp.predicate_id,
    mp.language,
    mp.source_kind,
    mp.raw_expression,
    mp.variable_names,
    r.url AS repo_url,
    list_cosine_similarity(mp.embedding, [0.1, 0.2, 0.3]::FLOAT[]) AS similarity
FROM mined_predicates AS mp
JOIN repos AS r
    ON r.repo_id = mp.repo_id
WHERE mp.embedding IS NOT NULL
  AND length(mp.embedding) = 3
  AND (
      list_contains(mp.variable_names, 'balance')
      OR list_contains(mp.variable_names, 'amount')
  )
ORDER BY similarity DESC
LIMIT 20;

-- 5. Inspect empirical GitHub evidence supporting a canonical invariant.
SELECT
    ci.invariant_id,
    ci.name,
    ic.cluster_id,
    ic.label AS cluster_label,
    mp.language,
    mp.source_kind,
    mp.raw_expression,
    r.url AS repo_url,
    mp.file_path,
    mp.line_start
FROM canonical_invariants AS ci
JOIN invariant_cluster_links AS icl
    ON icl.invariant_id = ci.invariant_id
JOIN invariant_clusters AS ic
    ON ic.cluster_id = icl.cluster_id
JOIN cluster_memberships AS cm
    ON cm.cluster_id = ic.cluster_id
JOIN mined_predicates AS mp
    ON mp.predicate_id = cm.predicate_id
JOIN repos AS r
    ON r.repo_id = mp.repo_id
WHERE ci.invariant_id = 'ledger.conserved_total_supply'
ORDER BY cm.confidence DESC NULLS LAST;

-- 6. Surface unmapped clusters for bottom-up discovery of new invariant categories.
SELECT
    ic.cluster_id,
    ic.label,
    ic.structural_hint,
    ic.domain_hints,
    ic.member_count,
    ic.summary
FROM invariant_clusters AS ic
LEFT JOIN invariant_cluster_links AS icl
    ON icl.cluster_id = ic.cluster_id
WHERE icl.cluster_id IS NULL
ORDER BY ic.member_count DESC, ic.cluster_id ASC;

-- 7. List Lean 4 symbol bindings for CI cross-validation.
SELECT
    lb.binding_id,
    lb.invariant_id,
    lb.lean_module,
    lb.lean_symbol,
    lb.kind,
    lb.verified_in_ci
FROM lean_bindings AS lb
ORDER BY lb.lean_module ASC, lb.lean_symbol ASC;
