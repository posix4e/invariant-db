-- Example SQL queries for coding & verification agents.
--
-- Every statement runs against a database built from db/schema.sql + data/
-- (`invariant-db rebuild-db <file>`); CI executes this file on each push.
--
-- These queries are plain SQL. The `invariant-db query-by-code` command does its own
-- ranking in Python (identifier/type tokens plus a BM25 scorer in
-- `invariant_miner.query`); it does not use DuckDB's FTS extension, which is never loaded.
--
-- Queries 3 and 4 use vectors. The git-tracked snapshots carry no embeddings, so on a
-- database rebuilt from a plain checkout they run and return zero rows. They return
-- results once vectors are hydrated from a release: either open the release .duckdb
-- file, or download the release Parquet files and rebuild with
-- `invariant-db --embeddings-dir <dir> rebuild-db <file>`.

-- 1. Browse the curated Tier 1 agent catalog ranked by empirical GitHub support.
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

-- 3. Vector similarity over canonical_invariants: the nearest neighbours of one entry.
-- Requires hydrated embeddings (see the header); returns zero rows without them.
-- The query vector is the stored embedding of a named invariant, so the query works for
-- any embedding model and dimension. To search with your own vector, replace the `query`
-- CTE with `SELECT [...]::FLOAT[] AS vec` produced by the same model as the stored rows.
-- Note: for large fixed-dimension embeddings FLOAT[D] (>50k rows), materialize
-- a per-model table and enable DuckDB's `vss` HNSW index (with persistence enabled for
-- file-backed databases):
--   INSTALL vss; LOAD vss;
--   SET hnsw_enable_experimental_persistence = true;
--   CREATE INDEX ... USING HNSW (...) WITH (metric = 'cosine');
WITH query AS (
    SELECT embedding AS vec
    FROM canonical_invariants
    WHERE invariant_id = 'ledger.conserved_total_supply'
      AND embedding IS NOT NULL
)
SELECT
    ci.invariant_id,
    ci.name,
    ci.structural_pattern,
    ci.domains,
    list_cosine_similarity(ci.embedding, query.vec) AS similarity
FROM canonical_invariants AS ci
CROSS JOIN query
WHERE ci.embedding IS NOT NULL
  AND length(ci.embedding) = length(query.vec)
  AND ci.invariant_id <> 'ledger.conserved_total_supply'
ORDER BY similarity DESC, ci.invariant_id ASC
LIMIT 10;

-- 4. Hybrid SQL + vector query: mined predicates that mention `balance` or `amount`,
-- ranked by similarity to a canonical invariant's embedding (predicates and canonical
-- invariants are embedded into the same space).
-- Requires hydrated embeddings (see the header); returns zero rows without them.
-- For repositories outside the permissive license allow-list `raw_expression` is NULL
-- and `normalized_expr` is an identifier-abstracted shape; follow the permalink to read
-- the source.
WITH query AS (
    SELECT embedding AS vec
    FROM canonical_invariants
    WHERE invariant_id = 'ledger.conserved_total_supply'
      AND embedding IS NOT NULL
)
SELECT
    mp.predicate_id,
    mp.language,
    mp.source_kind,
    COALESCE(mp.raw_expression, mp.normalized_expr) AS predicate_text,
    mp.variable_names,
    CASE
        WHEN mp.commit_sha ~ '^[0-9a-f]{7,40}$'
         AND mp.file_path IS NOT NULL
         AND mp.file_path <> ''
         AND NOT starts_with(mp.file_path, '/')
         AND NOT contains(mp.file_path, '\')
         AND NOT list_contains(string_split(mp.file_path, '/'), '..')
         AND NOT list_contains(string_split(mp.file_path, '/'), '.')
         AND NOT list_contains(string_split(mp.file_path, '/'), '')
        THEN
            r.url || '/blob/' || mp.commit_sha || '/'
            || replace(url_encode(mp.file_path), '%2F', '/')
            || CASE
                WHEN mp.line_start IS NOT NULL AND mp.line_start > 0 THEN
                    '#L' || mp.line_start || COALESCE('-L' || mp.line_end, '')
                ELSE ''
               END
        ELSE r.url
    END AS permalink,
    list_cosine_similarity(mp.embedding, query.vec) AS similarity
FROM mined_predicates AS mp
JOIN repos AS r
    ON r.repo_id = mp.repo_id
CROSS JOIN query
WHERE mp.embedding IS NOT NULL
  AND length(mp.embedding) = length(query.vec)
  AND (
      list_contains(mp.variable_names, 'balance')
      OR list_contains(mp.variable_names, 'amount')
  )
ORDER BY similarity DESC, mp.predicate_id ASC
LIMIT 20;

-- 5. Inspect empirical GitHub evidence supporting a canonical invariant.
SELECT
    ci.invariant_id,
    ci.name,
    ic.cluster_id,
    ic.label AS cluster_label,
    mp.language,
    mp.source_kind,
    r.license,
    COALESCE(mp.raw_expression, mp.normalized_expr) AS predicate_text,
    r.url AS repo_url,
    mp.commit_sha,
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
WHERE ci.invariant_id = 'core.frame_isolation'
ORDER BY cm.confidence DESC NULLS LAST;

-- 6. Query Tier 2 unmapped empirical clusters (not yet promoted to canonical_invariants).
SELECT
    cluster_id,
    label,
    structural_hint,
    domain_hints,
    member_count,
    summary
FROM v_agent_unmapped_clusters
ORDER BY member_count DESC, cluster_id ASC;

-- 7. List the Lean 4 symbol bindings. CI checks each one against the library: the
-- symbol exists, has this `kind`, and depends only on Lean's standard axioms.
SELECT
    lb.binding_id,
    lb.invariant_id,
    lb.lean_module,
    lb.lean_symbol,
    lb.kind,
    lb.verified_in_ci
FROM lean_bindings AS lb
ORDER BY lb.lean_module ASC, lb.lean_symbol ASC;
