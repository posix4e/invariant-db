# Architecture

`invariant-db` pairs an **empirical database of mined software invariants** (DuckDB) with a **Mathlib-backed Lean 4 template library**. The goal is to let engineers and agents start from invariant patterns that occur in real code, see their common exceptions and inductive strengthening helpers, and instantiate machine-checked Lean 4 specifications.

This document describes the design and what the code does. It contains no corpus sizes or benchmark scores: those are generated, and live in [`catalog/README.md`](catalog/README.md), on the site and in [`benchmarks/RESULTS.md`](benchmarks/RESULTS.md).

---

## 1. End-to-End Pipeline

```text
data/corpus_manifest.json
   curated list of public repositories, each pinned to a commit, with path exclusions
   (optional stratified GitHub discovery via `sampler.discover_permissive_repos` / `--discover-manifest`)
   │
   ▼
[1. Harvest]  clone at the pinned commit (sequential or `--workers N`), record SPDX license ──► repos
   │
   ▼
[2. Extractors (`extractors/`) + bug-fix diff miner + filters]
   │  - Captures whole assertions, early-exit guards (stored as the negated condition),
   │    specification clauses (requires / ensures / invariant, TLA+, CVL), SQL constraints,
   │    property-test bodies, and guards added by bug-fix commits
   │  - Drops unit-test code, vendored and generated files, trivial guards, and duplicates
   │    within a repository (ADR-6)
   │  - Applies the license policy at extraction time (ADR-7)
   │  - Records commit_sha for a permanent GitHub permalink
   ▼
mined_predicates (raw_expression?, normalized_expr, context_snippet?, variable_names, commit_sha)
   │
   ▼
[3. Embedding + clustering]
   │  - Default (zero-extra; used for `data/`, release builds and core CI):
   │    TF-IDF + truncated SVD (`lsa`) followed directly by HDBSCAN (`hdbscan`)
   │  - Optional `[scale]` extra (`fastembed`, `hnswlib`, `igraph`, `leidenalg`):
   │    dense ONNX embeddings (`--embedding-backend fastembed`, default
   │    `sentence-transformers/all-MiniLM-L6-v2`), structural pre-deduplication,
   │    cosine HNSW k-NN graph and Leiden community detection (`--cluster-algorithm leiden`,
   │    plus incremental `assign_to_existing_clusters`)
   │  - Each cluster gets a rule-based label, structural_hint and domain_hints
   ▼
invariant_clusters ◄──► cluster_memberships            [Tier 2: empirical evidence]
   │
   ▼
[4. Review]  dump-clusters / sample-audit / label-clusters ──► data/curation/cluster_labels.json ──► apply-cluster-labels
   │  - Replaces the rule-based label, summary and hints with curated ones
   │  - Marks clusters that state no invariant as `Noise` (quarantined from the agent views)
   │  - Creates the links from clusters to canonical invariants
   ▼
canonical_invariants ◄──► invariant_cluster_links      [Tier 1: curated catalog]
   │
   ├──► [5a. Markdown exporter]        ──► catalog/
   ├──► [5b. CLI + stdio MCP + Skill]  ──► v_agent_invariant_catalog, v_agent_unmapped_clusters
   ├──► [5c. Lean cross-check]         ──► lean_bindings ◄──► lean/InvariantDB/
   ├──► [5d. Site builder]             ──► web/ (explorer + paper.html + data.json) ──► GitHub Pages
   ├──► [5e. Release workflow]         ──► DuckDB file + embedding Parquet on GitHub Releases
   └──► [5f. Scaled shard packager]    ──► build_scaled_shards.py (out-of-git ZSTD Parquet + SHA256SUMS)
```

Steps 1 to 3 are run by `python -m invariant_miner.harvest`, either all at once (`--stage all`, default) or as separate resumable stages (`--stage harvest|embed|cluster` against a persistent `--db-out` DuckDB file), with optional parallel repository mining (`--workers N`, `--no-keep-clones`) and manifest generation (`--discover-manifest`). When omitted on the CLI, `harvest` resolves algorithm-specific clustering defaults: `min_cluster_size=12, min_repos=1, min_distinct_exprs=1` for default `hdbscan`, and `min_cluster_size=5, min_repos=2, min_distinct_exprs=3` (with `k_neighbors=20`, `min_similarity=0.78`, `resolution=1.5`) for `leiden`. The committed `data/` snapshot, release builds and core CI use only the zero-extra `lsa` + `hdbscan` path. Step 4 is run by `invariant-db dump-clusters`, `invariant-db sample-audit` (stratified audit sample export), optional batch `invariant-db label-clusters` (`cluster_labeler.py`, supporting offline deterministic `--dry-run` batch JSONL emission, `--resume` persistence and schema/support validation against `cluster_review.validate_label_entries`), and `invariant-db apply-cluster-labels`. The labels produced by step 3 are heuristics (`DeterministicClusterSynthesizer`, frequency-weighted keyword/operator cue scoring over cluster variables and sample expressions) and are only a starting point for step 4. For security advisories, `benchmarks/cve_corpus/mine_fix_guards.py` (Stage 5) reuses `diff_miner.new_guards_between` and strict ADR-7 stripping to mine newly introduced guards from whole pre-/post-fix files into a local git-ignored archive and optional Parquet export. Regardless of which embedding or clustering backend built Tier 2, CLI and MCP retrieval remain offline lexical BM25 (ADR-3).

---

## 2. Research Foundations

The mining, clustering, and formalization taxonomy is grounded in five lines of prior work:

- **Raven**: Mining real-world guard predicates from production codebases and semantically clustering them to discover recurring specification idioms rather than relying solely on synthetic examples.
- **Kondo (OSDI '24)**: Separating **Regular Invariants** (local/structural properties grouped into *Message*, *Monotonicity*, and *Ownership* patterns) from **Protocol Invariants** that require global or cross-participant reasoning.
- **Autogram**: Exploiting the observation that developer-chosen variable and field names (`balance`, `tenant_id`, `epoch`, `reserved`, `nonce`) carry strong latent grammar indicating which invariants apply.
- **Goldberry**: Organizing discovered invariants into a domain-oriented cluster taxonomy with explicit trigger conditions and exception patterns.
- **Dwyer et al. (Property Specification Patterns / PSP)**: Providing canonical temporal and state-transition pattern templates that bridge informal developer intent and formal logic.

---

## 3. Architectural Decisions (ADRs)

| # | Area | Decision |
| --- | --- | --- |
| **ADR-1** | **Two-Tier Catalog Ontology** | Keep two tiers. Tier 1 is `canonical_invariants`: a small curated set, each entry with Lean bindings that CI checks. Tier 2 is the open set of empirical `invariant_clusters`, queryable through `v_agent_unmapped_clusters` as informal evidence before formalization. Curation happens in the JSONL files under `data/canonical/` and in the reviewed cluster label file; clusters marked `Noise` appear in neither agent view. |
| **ADR-2** | **Model-Agnostic Vectors & Pluggable Clustering** | `embedding` and `centroid` columns are `FLOAT[]` (paired with `embedding_model`) so the embedding model can change without a schema change. `embeddings.create_embedding_provider` supports the default zero-extra `lsa` backend (local TF-IDF + truncated SVD) and the optional `[scale]` `fastembed` ONNX backend (defaulting to `DEFAULT_FASTEMBED_MODEL = "sentence-transformers/all-MiniLM-L6-v2"`; `min_similarity` should be recalibrated if switching models). Likewise, `clustering.cluster_predicates` supports default `hdbscan` and optional `[scale]` `leiden` (structural pre-deduplication, `hnswlib` cosine k-NN graph, `igraph`/`leidenalg` community detection), plus incremental `assign_to_existing_clusters`. Vectors are not stored in git; release builds compute `lsa` vectors and ship them as release Parquet files. If a table grows past roughly 50k rows, materialize a fixed-dimension `FLOAT[D]` projection and index it with DuckDB's `vss` HNSW index (`query/vss.py`, re-exported as `query.materialize_vss_table`). |
| **ADR-3** | **Local-First Two-Stage Lexical Retrieval** | `query-by-code` is a **two-stage lexical ranker** implemented in Python (`invariant_miner.query/` package: `query/bm25.py`, `query/ranker.py`, `query/lexicon.py`, `query/tokens.py`, `query/vss.py`). Stage 1 uses an inverted lexical postings index (always keeping all Tier 1 canonical cards) to pull up to `DEFAULT_CANDIDATE_POOL` Tier 2 unmapped clusters by BM25 upper bound; Stage 2 performs exact length-normalized BM25 + concept-lexicon rescoring (`_length_scale`, `QUERY_SIZE_REFERENCE`), anchoring canonical unit-IDF with `CANONICAL_COUNT_REFERENCE` so growing Tier 1 does not inflate single-term weights. Confidence bars are computed by `confidence_threshold_for(tier, n_clusters=...)` (`CONFIDENCE_THRESHOLD` canonical vs `CLUSTER_CONFIDENCE_THRESHOLD` for Tier 2, scaled logarithmically above `CLUSTER_COUNT_REFERENCE` via `CLUSTER_EVIDENCE_LOG_SLOPE`). On lexical queries, confident hits precede unconfident leads and unconfident leads compare via `calibrated_lexical_score` when the top canonical lead matches multiple terms (leaving raw `score` unchanged). DuckDB's FTS extension is not used. Nothing calls an LLM or an embedding model at query time—even when `[scale]` is installed. **Vectors are optional and API-only**: `hybrid_query(query_embedding=...)` unions the Stage 1 lexical pool with `DenseCandidateIndex` dense cosine neighbors (using in-memory `hnswlib` HNSW when installed and above `HNSW_MIN_ITEMS`). The CLI and MCP server never embed a query, so they are lexical only. |
| **ADR-4** | **Relational + Functional Lean Core** | Keep relational `TransitionSystem` as the universal Layer 1 foundation (it covers nondeterministic protocols), paired with first-class deterministic `FuncSystem` (`Option State`) and `ExceptSystem` (`Except Err State`) adapters (`.toTransitionSystem`, `.isInductive_of_exec`, `.isInvariant_of_exec`) in `InvariantDB.Core`. |
| **ADR-5** | **Lean 4 `module` System & Import Hygiene** | Use Lean 4's `module` system (`module`, `public import`, `@[expose] public section`) in every `InvariantDB` file. Keep `InvariantDB.Core.TransitionSystem` free of Mathlib, and use targeted Mathlib imports (never `import Mathlib`) in `Patterns` and `Domains`. CI builds with `lake build --wfail`, so a warning fails the build. |
| **ADR-6** | **Corpus Selection & Filtering** | See [ADR-6 in detail](#adr-6-in-detail-what-is-and-is-not-filtered). |
| **ADR-7** | **License Policy** | See [ADR-7 in detail](#adr-7-in-detail-license-policy). |
| **ADR-8** | **Git vs. Release Split & Agent Packaging** | Version every non-embedding table in git (curated JSONL + mined Parquet) so that `git clone` gives a complete, offline-queryable catalog. Keep heavy scaling dependencies (`fastembed`, `hnswlib`, `igraph`, `leidenalg`) strictly behind the optional `[scale]` extra (`pip install -e "./miner[scale]"`) outside `miner/constraints.txt`, core CI and release builds, and keep large external pilot outputs out of git. Publish a prebuilt DuckDB file and the default `lsa` embedding Parquet files on GitHub Releases, built by CI from the tagged commit (`release.yml`), never uploaded by hand. Distribute agent access as a local-first Python CLI (JSON), a stdio MCP server and a bundled Agent Skill. |

### ADR-6 in detail: what is and is not filtered

The committed corpus is the list in `data/corpus_manifest.json`: repositories chosen by hand to cover the target domains, each pinned to a commit. It is a curated seed list, not a random or stratified sample, so frequencies in the corpus say nothing about software in general. (For larger out-of-git harvests, `sampler.discover_permissive_repos` / `python -m invariant_miner.harvest --discover-manifest` generates a stratified manifest of permissive GitHub repositories seeded from a baseline manifest.)

Filtered out before a row is stored:

- **Paths**: vendored, build and generated directories and generated-file suffixes; files above a size limit; the per-repository `exclude` globs in the manifest (used for verifier and property-test self-tests, vendored code and generated code).
- **Unit-test code**: excluded both by path (test, fixture, benchmark and sample directories and test-file naming patterns) and by syntactic scope (test functions, modules and blocks). Assertions inside property-based-test constructs are kept and stored with `source_kind = 'property_test'`.
- **Trivial guards**: null, type and truthiness checks, bare names, and expressions that state no relation or are too short or too long.
- **Duplicates within a repository**: one row per normalized expression per repository. When the same expression is found more than once, the row kept comes from, in order of preference, a bug-fix diff, a formal spec, a SQL constraint, a property test, a runtime guard.
- **Volume**: at most a fixed number of files and of predicates per repository (both limits are in the manifest), sampled evenly across directories rather than taken as an alphabetical prefix.

Not filtered:

- **Duplicates across repositories.** The same normalized expression in two repositories is two rows.
- **Relevance.** Extraction is syntactic. Nothing judges whether a captured guard is an application invariant; that judgement is made per cluster in review, where clusters are either labelled or marked `Noise`.
- **Unclustered and `Noise` rows.** Predicates left unclustered (by HDBSCAN, or by Leiden's cluster-size and cross-repo gates), and members of `Noise` clusters, stay in `mined_predicates`. They are reachable with SQL but through neither agent view.
- **Source kinds are not reweighted.** No source kind is over- or under-sampled; the preference order above only decides which duplicate survives.

`python -m invariant_miner.quality --data-dir data --check` re-measures these properties on the committed snapshot (declaration-only rows, dropped relations, unbalanced captures, test-path guards, within-repository duplicates, one repository dominating the corpus, and more) and fails CI on any violation.

### ADR-7 in detail: license policy

Repositories under any license may be mined. What is stored depends on whether the repository's SPDX license is on the permissive allow-list (`sampler.PERMISSIVE_LICENSES`). A missing or unrecognised license is treated as not permissive.

| Column | Permissive license | Any other license |
| --- | --- | --- |
| `raw_expression` | verbatim expression | `NULL` |
| `context_snippet` | surrounding lines | `NULL` |
| `normalized_expr` | expression with literals masked | **identifier-abstracted shape**: every project identifier is replaced by a positional placeholder (`v1`, `v2`, …); only operators, keywords, literal placeholders and bracket structure remain |
| `variable_names` | kept, in order of appearance | kept as an alphabetically sorted bag of identifier tokens (used for retrieval; the order carries no code structure) |
| `commit_sha`, `file_path`, lines | kept | kept, so the permalink still leads to the original source |

For a non-permissive repository the database therefore holds a pointer to the source and a description of its shape, and no line of the source can be reconstructed from the row.

How it is enforced:

- **At extraction time**, the extractor writes these values itself when the repository is not permissive.
- **By a test** in the miner test suite, and **by the CI gate** `python -m invariant_miner.quality --data-dir data --check`, which fails if any row of a non-permissive repository has a non-`NULL` `raw_expression` or `context_snippet`, or a `normalized_expr` that contains anything other than placeholders and keep-words.
- **Not by the schema.** `CHECK (raw_expression IS NOT NULL OR normalized_expr IS NOT NULL)` in `db/schema.sql` only guarantees that every row has some expression text. It says nothing about licenses and does not enforce this policy.

---

## 4. DuckDB Schema (`db/schema.sql`)

| Object | Role |
| --- | --- |
| `repos` | Mined GitHub repositories: URL, primary language, SPDX license, stars, domain hint. |
| `mined_predicates` | Extracted guards, constraints, property-test assertions, formal-spec clauses and bug-fix guards, with `commit_sha`, nullable `raw_expression` and `context_snippet`, `normalized_expr`, `variable_names VARCHAR[]` and an optional `embedding FLOAT[]`. |
| `invariant_clusters` | Clusters of predicates (`label`, `summary`, `structural_hint`, `domain_hints VARCHAR[]`, `member_count`, optional `centroid FLOAT[]`). `structural_hint = 'Noise'` marks a quarantined cluster. |
| `cluster_memberships` | Membership of `mined_predicates` in `invariant_clusters`, with a confidence. |
| `canonical_invariants` | Curated Tier 1 entries (`structural_pattern`, `domains`, `formal_sketch`, `when_to_use`, `common_exceptions`, `inductive_helpers`, optional `embedding`). |
| `invariant_cluster_links` | Links from `canonical_invariants` to the empirical `invariant_clusters` that support them. |
| `lean_bindings` | Binds a canonical invariant to a Lean declaration `(lean_module, lean_symbol, kind)`. CI checks every row against the library (section 6). |
| `v_agent_invariant_catalog` | Tier 1 view with `empirical_predicate_count` aggregated from linked clusters and `lean_symbols` from `lean_bindings`, without double counting. |
| `v_agent_unmapped_clusters` | Tier 2 view: clusters that are not linked to a canonical invariant and are not `Noise`. |

The vector columns are `NULL` in a database rebuilt from a plain checkout; they are filled when a release's embedding Parquet files are supplied (`--embeddings-dir`).

---

## 5. Two-Layer Lean 4 + Mathlib Library (`lean/`)

Pinned to `leanprover/lean4:v4.36.0` and Mathlib `v4.36.0` with `relaxedAutoImplicit = false`.

### Layer 1: `InvariantDB.Core`

- **`InvariantDB.Core.TransitionSystem`** *(Mathlib-free)*:
  - `TransitionSystem State Act` (`init`, `step`), `Reachable ts s`, `IsInvariant ts P`, `IsInductive ts P`
  - Deterministic adapters: `FuncSystem` (`Option State`) and `ExceptSystem` (`Except Err State`) with `.toTransitionSystem`, `.isInductive_of_exec`, `.isInvariant_of_exec`
  - Meta-theorems: `IsInductive.isInvariant`, `IsInductive.and`, `isInvariant_of_strengthening`
- **`InvariantDB.Core.Patterns`**: the reusable structural templates `Conserved`, `NonNegative` (parameterized by an `exempt` set), `Bounded`, `Frame`, `Monotonic`, `Exclusive`, `Idempotent`, `Referential`, `DisjointAlloc` and `RoundTrip`, with composition lemmas.

### Layer 2: `InvariantDB.Domains`

Mathlib-backed specification bundles and worked examples, one module per domain:

- **Financial Ledgers & Accounting**: `InvariantDB.Domains.Ledger`
- **Auth, RBAC & Multi-Tenancy**: `InvariantDB.Domains.Auth`
- **Workflows & State Machines**: `InvariantDB.Domains.Workflow`
- **Resource Allocation, Inventory & Booking**: `InvariantDB.Domains.Allocation`
- **Distributed Protocols & Consensus**: `InvariantDB.Domains.Consensus`
- **Caches, Storage & Serialization**: `InvariantDB.Domains.Storage`
- **Application Security** (XSS output encoding, path traversal containment, bounded resource allocation, information exposure non-leakage and strict input validation): `InvariantDB.Domains.Security`
- **Additional hand-written templates** (replay protection, rate limiting, slippage and rollout bounds): `InvariantDB.Domains.Discovered`. These were written top-down; they are not derived from clusters.

Each `lean_bindings` row names a declaration as `lean_module` plus `lean_symbol`, where the symbol is relative to the namespace of the same name as the module (`InvariantDB.Domains.Consensus` + `Example.quorum_agreement`).

---

## 6. Continuous Integration

Five workflows under `.github/workflows/`. Third-party actions are pinned to commit SHAs, and core Python workflows install dependencies at the exact versions in `miner/constraints.txt`.

### `db-and-miner.yml`: data and package validation

`ruff check miner benchmarks .github/workflows/scripts` (using the single root `ruff.toml`), the data-quality and license gate (ADR-6, ADR-7), execution of every statement in `db/queries.sql`, `invariant-db export-catalog --check` (the committed catalog must equal the generated one), `pytest miner` (including retrieval benchmark tests covering `lexical`, `paraphrase`, `negative`, `negative_long`, `cluster_positive` and `fair_clusters` calibration), `pytest benchmarks/cve_corpus` (Method-2 CVE blind evaluation and Stage 5 `mine_fix_guards.py` tests), and a smoke test of `.github/workflows/scripts/build_release_assets.py`.

### `scale-tests.yml`: optional `[scale]` pipeline validation

Runs on a weekly schedule and via manual `workflow_dispatch`. Installs `invariant-miner` with `[dev,scale]` extras (outside `miner/constraints.txt`), confirms `fastembed`, `hnswlib`, `igraph` and `leidenalg` are importable, and executes the scale, clustering, harvest, sampler, review and `build_scaled_shards.py` pytest suites. Core PR validation remains zero-extra.

### `lean.yml`: Lean build and catalog cross-validation

1. **Text guard.** The sources under `lean/` must not contain the words `sorry`, `axiom`, `native_decide` or `admit`.
2. **Build.** `lake build --wfail`: any warning, including "declaration uses 'sorry'", fails the build.
3. **Coverage (Python side).** Every canonical invariant must have at least one `lean_bindings` row (`check_canonical_coverage`) and at least one of kind `theorem` (`check_theorem_coverage`). An invariant bound only to definitions or structures has a name in the library but nothing proved about it.
4. **Cross-check (Lean side).** `invariant_miner.lean_check` generates a plain Lean file that imports `Lean`, the library root and every bound module, and runs one metaprogram per catalog row. `lake env lean` on that file fails when:
   - **existence**: a bound symbol is not a declaration in the environment;
   - **kind**: its declaration kind differs from the row's `kind`. `theorem` must be a theorem, `def` a definition, `structure` a structure. A `def` recorded as a `theorem`, or the reverse, is an error;
   - **axioms**: `Lean.collectAxioms` reports, for a bound declaration, any axiom other than `propext`, `Classical.choice` and `Quot.sound` (a `sorry` shows up here as `sorryAx`), or any axiom at all is declared under the `InvariantDB` namespace or in an `InvariantDB` module;
   - **sketch identifiers**: an identifier in a canonical invariant's `formal_sketch` does not resolve after `open InvariantDB.Core InvariantDB.Core.Patterns` and the namespaces of that invariant's bound modules.
5. **Self-test.** The test suite regenerates the file with a missing symbol, a wrong kind, an unresolvable sketch identifier, a custom axiom and a `sorry`, and requires Lean to reject each one, so a cross-check that silently stopped checking would itself fail CI.

The sketch check is a name check, defined as follows. Identifier tokens are extracted from the sketch text. A token that starts with an uppercase letter (`IsInvariant`, `Patterns.Conserved`, `Example.quorum_agreement`) must resolve to a declaration. A dotted token with a lowercase head (`spec.balances`) is skipped when its head is bound by a binder in the sketch or when no prefix of it names a declaration, since it is then a projection on a variable; otherwise it must resolve in full. Undotted lowercase tokens are never checked, because in a sketch they are placeholder or bound variables. `Prop`, `Type` and `Sort` are ignored. This catches a sketch that refers to a renamed or deleted definition; it does not prove that the sketch type-checks or that a bound theorem states it. Every `formal_sketch` in `data/` is a closed proposition about a worked example, so CI also passes `--elaborate-sketches`: the generator emits each sketch as `example : Prop := (...)` and Lean must elaborate it. A sketch that no longer type-checks therefore fails the build, although CI still does not prove that a bound theorem states the sketch.

What "checked in CI" therefore means for a binding: the declaration exists, is of the stated kind, and rests only on Lean's three standard axioms. Whether a theorem is the right theorem for its canonical invariant is a matter for review.

### `pages.yml`: gated deployment

The site is not deployed on push. The workflow is triggered when either validation workflow completes on `main`, looks up the latest run of both validation workflows for that exact commit, and builds and deploys that commit only if both succeeded and it is still the tip of `main`. `invariant-db build-site` (`site_builder.build_site`) bundles every static file under `web/`—including both the catalog explorer (`web/index.html`) and the interactive technical paper (`web/paper.html`, `web/paper.js`)—alongside the generated `data.json`.

### `release.yml`: data releases

Runs on a `v*` tag or manually with a version. It refuses to run for a commit that has not passed both validation workflows, rebuilds the DuckDB file from `data/`, recomputes the embeddings with the pipeline's own code, writes `SHA256SUMS` and a manifest, and attaches everything to the GitHub release. The job that builds has a read-only token; a separate job that runs no repository code uploads the result. For larger out-of-git pilot snapshots, `.github/workflows/scripts/build_scaled_shards.py` provides an offline packager and `--verify` checker producing deterministic ZSTD Parquet shards, `manifest.json` and `SHA256SUMS` without touching git or uploading automatically.
