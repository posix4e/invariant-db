# invariant-db

**A queryable DuckDB database of invariants mined from public source repositories, paired with a Mathlib-backed Lean 4 library of reusable invariant templates and worked examples.**

- **Site (progress and catalog explorer)**: https://posix4e.github.io/invariant-db/
- **Interactive technical paper**: https://posix4e.github.io/invariant-db/paper.html ([`web/paper.html`](web/paper.html))
- **Architecture and decisions**: [`ARCHITECTURE.md`](ARCHITECTURE.md)
- **Generated catalog, with the measured corpus counts**: [`catalog/README.md`](catalog/README.md)
- **Benchmark method and results**: [`benchmarks/RESULTS.md`](benchmarks/RESULTS.md)
- **Data releases**: [GitHub Releases](https://github.com/posix4e/invariant-db/releases) (read [Data releases](#data-releases) first)

`invariant-db` is meant for engineers and for coding or verification agents. It connects guards, constraints and specification clauses that developers actually wrote to machine-checked Lean 4 statements of the same properties.

This README does not quote corpus sizes or benchmark scores. Those numbers change whenever the data is regenerated, so they are only published where they are computed: the generated catalog, the site and `benchmarks/RESULTS.md`.

---

## What is in the repository

1. **A two-tier catalog in DuckDB (`db/`, `data/`)**
   - **Tier 1, `canonical_invariants`**: a small curated set of invariants. Each entry has a structural pattern, a `formal_sketch`, trigger signals (`when_to_use`), `common_exceptions`, `inductive_helpers`, and one or more `lean_bindings` that CI checks against the Lean library.
   - **Tier 2, `invariant_clusters` and `mined_predicates`**: empirical clusters of mined predicates. Clusters that are not linked to a Tier 1 entry and are not marked as noise are exposed through the view `v_agent_unmapped_clusters` as informal evidence.
   - **Git is the source of truth.** Every non-embedding table is versioned as text or Parquet under `data/` (curated JSONL for Tier 1, Parquet for the mined tables), and the DuckDB database is rebuilt from `db/schema.sql` plus `data/`. Binary `.duckdb` files and float embeddings are not committed.
2. **A mining and clustering pipeline (`miner/`)**
   - The corpus is a curated list of public repositories, each pinned to a commit, in `data/corpus_manifest.json`. It is a hand-picked list chosen to cover the target domains, not a statistical sample of GitHub.
   - Extractors exist for Rust, Solidity, Python, TypeScript and JavaScript, Go, Java, C and C++, Zig, SQL, TLA+, Dafny, Lean and Certora CVL (see `EXT_LANGUAGE` in `miner/src/invariant_miner/extractors/`). Having an extractor does not mean the corpus holds a useful number of rows for that language: the measured counts are in [`catalog/README.md`](catalog/README.md), and `python -m invariant_miner.quality --data-dir data` prints the rows per language.
   - Unit-test code, vendored and generated files, trivial null/type guards and duplicates within a repository are filtered out; assertions inside property-based tests are kept. [`ARCHITECTURE.md`](ARCHITECTURE.md) (ADR-6) lists exactly what is and is not filtered.
   - Every row records the `commit_sha` it was mined at, so it has a permanent GitHub permalink. For repositories whose license is not on the permissive allow-list, no source text is stored (ADR-7).
   - Predicates are embedded locally (`lsa`: TF-IDF + truncated SVD), clustered with HDBSCAN and given a rule-based label by default. An optional `[scale]` extra (`pip install -e "./miner[scale]"`) adds dense ONNX embeddings via `fastembed` (defaulting to `sentence-transformers/all-MiniLM-L6-v2`, configurable with `--embedding-model`) and HNSW + Leiden clustering via `hnswlib`, `igraph` and `leidenalg` (`--cluster-algorithm leiden`, defaulting to `min_cluster_size=5`, `min_repos=2`, `min_distinct_exprs=3`); `python -m invariant_miner.harvest` also supports stratified GitHub repository discovery (`--discover-manifest`) and parallel staged runs (`--workers`, `--stage all|harvest|embed|cluster`). The committed `data/` snapshot, release builds and core CI still default to the zero-extra TF-IDF + SVD + HDBSCAN path so a plain `git clone` stays lightweight. Curated labels, the noise quarantine and the links from clusters to Tier 1 entries are applied from the reviewed label file `data/curation/cluster_labels.json`, which records a rationale for every link (`invariant-db dump-clusters`, `invariant-db sample-audit` for stratified audit exports, optional batch `invariant-db label-clusters` with offline `--dry-run` and `--resume`, and `invariant-db apply-cluster-labels`).
3. **A Lean 4 library (`lean/`)**
   - Pinned to `leanprover/lean4:v4.36.0` and Mathlib `v4.36.0`, written with Lean's `module` system and targeted Mathlib imports.
   - **`InvariantDB.Core`**: a Mathlib-free `TransitionSystem` with `Reachable`, `IsInvariant`, `IsInductive`, deterministic `FuncSystem` / `ExceptSystem` adapters and meta-theorems, plus the structural patterns `Conserved`, `NonNegative`, `Bounded`, `Frame`, `Monotonic`, `Exclusive`, `Idempotent`, `Referential`, `DisjointAlloc` and `RoundTrip`.
   - **`InvariantDB.Domains`**: specification bundles and worked examples for financial ledgers (`Ledger`), auth/RBAC and multi-tenancy (`Auth`), workflows and state machines (`Workflow`), resource allocation and booking (`Allocation`), distributed protocols and consensus (`Consensus`), storage and serialization (`Storage`), application security (`Security`: XSS output encoding, path traversal containment, bounded resource allocation, information exposure non-leakage and strict input validation), and a module of additional hand-written templates (`Discovered`: replay protection, rate limiting, slippage and rollout bounds).
4. **Outputs for people and agents**
   - `catalog/`: Markdown generated deterministically from the database (`invariant-db export-catalog`). CI fails if it is out of date.
   - `invariant-db` CLI (every command prints JSON), a stdio MCP server (`invariant-db mcp`) and an Agent Skill ([`skills/invariant-db/SKILL.md`](skills/invariant-db/SKILL.md)). They work offline from `data/` and make no LLM calls.
   - `web/`: the static site (catalog explorer `index.html` and interactive technical paper [`web/paper.html`](web/paper.html)), built by `invariant-db build-site` and deployed to GitHub Pages.

### How retrieval works

`invariant-db query-by-code` is a **two-stage lexical ranker** implemented in Python (`invariant_miner.query/`, with constants and scoring helpers in `query/bm25.py`, ranking in `query/ranker.py` and optional dense candidate indexing in `query/vss.py`). Stage 1 retrieves up to `DEFAULT_CANDIDATE_POOL` Tier 2 unmapped clusters via an inverted lexical postings index (always retaining all Tier 1 canonical cards); Stage 2 performs exact length-normalized BM25 + concept-lexicon rescoring (`_length_scale`, `QUERY_SIZE_REFERENCE`), keeping canonical unit-IDF anchored with `CANONICAL_COUNT_REFERENCE` so adding Tier 1 cards does not inflate single-term weights. Confidence decisions go through `confidence_threshold_for(tier, n_clusters=...)` (`CONFIDENCE_THRESHOLD` for canonical hits; `CLUSTER_CONFIDENCE_THRESHOLD` for Tier 2 hits, scaled logarithmically in cluster count above `CLUSTER_COUNT_REFERENCE` via `CLUSTER_EVIDENCE_LOG_SLOPE`), and cross-tier lexical ordering ranks confident hits before unconfident leads and applies `calibrated_lexical_score` among unconfident leads when a canonical lead matches multiple terms. It does not use DuckDB's full-text-search extension, and neither the CLI nor the MCP server performs dense or embedding retrieval: they cannot embed a query (even when `[scale]` is installed for offline clustering). Vector similarity is available only through the Python API (`hybrid_query(query_embedding=...)`, which unions Stage 1 lexical candidates with `DenseCandidateIndex` cosine/optional `hnswlib` HNSW neighbors) and plain SQL ([`db/queries.sql`](db/queries.sql), queries 3 and 4), on a database whose embeddings were hydrated from a release or computed locally.

---

## Repository layout

```text
invariant-db/
├── README.md, ARCHITECTURE.md, LICENSE, .gitignore, ruff.toml
├── .github/workflows/        CI: validation, Lean build and cross-check, gated Pages deploy,
│                             release build, scheduled/manual scale-tests.yml
│                             (helper scripts in scripts/, incl. build_scaled_shards.py)
├── db/
│   ├── schema.sql            tables and the two agent-facing views
│   └── queries.sql           example queries; CI executes every statement
├── data/                     git-tracked snapshots: the source of truth for the database
│   ├── corpus_manifest.json  mined repositories, pinned commits, path exclusions
│   ├── curation/             reviewed cluster labels: noise tags and Tier 1 links with rationale
│   ├── canonical/            Tier 1 as JSONL: invariants, cluster links, Lean bindings
│   └── mined/                Tier 2 as Parquet: repos, predicates, clusters, memberships
├── miner/                    Python package `invariant-miner` (installs the `invariant-db` CLI)
│   ├── pyproject.toml        dependencies (incl. optional `[dev]` and `[scale]` extras) and pytest config
│   ├── constraints.txt       exact core/dev versions used by CI and release builds
│   ├── src/invariant_miner/  see the table below
│   └── tests/                pytest suite
├── lean/                     Lean 4 + Mathlib project (toolchain and Mathlib revision pinned)
│   ├── InvariantDB.lean      library root
│   └── InvariantDB/
│       ├── Core/             transition systems and structural patterns
│       └── Domains/          per-domain specification bundles and worked examples
├── catalog/                  generated Markdown catalog; do not edit by hand
├── benchmarks/               retrieval benchmark: fixtures (incl. cluster_positive and
│                             fair_clusters), eval_recall.py, RESULTS.md, and cve_corpus/
│                             (Method-2 CVE blind evaluation + Stage 5 mine_fix_guards.py)
├── skills/invariant-db/      Agent Skill
└── web/                      static site sources (explorer and paper.html)
```

Modules of `miner/src/invariant_miner/`, by role:

| Role | Modules |
| --- | --- |
| Schema, models, snapshots | `db`, `models`, `snapshots` (deterministic export to `data/` and rebuild from it) |
| Corpus and mining | `sampler` (corpus manifest, license allow-list, stratified GitHub repo discovery), `harvest` (staged, optionally parallel end-to-end run), `extractors/` package (`common`, `filters`, `imperative`, `specs`) and `lexing` (per-language extraction), `diff_miner` (guards added by bug-fix commits), `normalizer` |
| Data-quality and license gate | `quality` |
| Embedding, clustering, review | `embeddings` (`lsa` default and optional `fastembed` ONNX provider), `clustering` (`hdbscan` default and optional HNSW + Leiden / incremental assignment), `cluster_review` (`dump-clusters`, `sample-audit`, `apply-cluster-labels`), `cluster_labeler` (`label-clusters`, optional batch HTTP labeling with offline `--dry-run` and `--resume`) |
| Retrieval and agent surface | `query/` package (`bm25`, `lexicon`, `ranker` two-stage pooling & calibrated ordering, `tokens`, `vss` optional `DenseCandidateIndex` / `hnswlib` & DuckDB `vss`), `cli`, `mcp_server` |
| Generated outputs and checks | `exporter` (Markdown catalog), `site_builder` (static site bundle including `paper.html` and `data.json`), `lean_check` (Lean cross-check, template snippets) |

---

## Quickstart

### Python package and database (Python 3.12)

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -c miner/constraints.txt -e "./miner[dev]"

# Query the catalog offline, straight from data/
invariant-db query-by-code --code "fn transfer(from_balance, amount)" --json
invariant-db lookup-domain ledger --json
invariant-db get-lean-template ledger.conserved_total_supply --json

# Build a DuckDB file to query with SQL (see db/queries.sql)
invariant-db rebuild-db invariant.duckdb
```

`invariant-db --help` lists every command.

Optional `[scale]` extra (not needed for offline queries, rebuilding `data/`, or core CI; not pinned in `miner/constraints.txt`):

```bash
pip install -e "./miner[scale]"
```

This adds `fastembed` (`--embedding-backend fastembed`, default `sentence-transformers/all-MiniLM-L6-v2`) and `hnswlib`/`igraph`/`leidenalg` (`--cluster-algorithm leiden`) for larger runs of `python -m invariant_miner.harvest` alongside stratified repo discovery (`--discover-manifest`) and parallel staged execution (`--workers`, `--stage`). Core runs without these flags stay on zero-extra TF-IDF + SVD and HDBSCAN.

The checks CI runs:

```bash
ruff check miner benchmarks .github/workflows/scripts
python -m invariant_miner.quality --data-dir data --check
invariant-db export-catalog --check
pytest miner
pytest benchmarks/cve_corpus
```

### Lean library

Requires [`elan`](https://github.com/leanprover/elan).

```bash
cd lean
lake exe cache get
lake build --wfail
```

To run the catalog cross-check that CI runs (each bound symbol exists, has the recorded kind and uses only Lean's standard axioms; every `formal_sketch` identifier resolves):

```bash
invariant-db check-lean        # writes lean/InvariantDB/Generated/BindingsCheck.lean (git-ignored)
(cd lean && lake env lean InvariantDB/Generated/BindingsCheck.lean)
```

CI also requires every canonical invariant to have at least one binding of kind `theorem`.

---

## Data releases

A plain `git clone` is complete for everything except vectors: it rebuilds the full catalog with no embeddings. Releases add a prebuilt DuckDB file and the embedding Parquet files, which `invariant-db --embeddings-dir <dir> ...` uses to hydrate the `FLOAT[]` columns.

**`v0.1.0` is not the current data.** That release was tagged after the first mining run, before the Lean bindings of milestone M3 and before the cluster curation, so its catalog, cluster labels, links and noise quarantine differ from `main`, and some of its canonical embeddings belong to entries that no longer exist. Do not treat it as a snapshot of this repository. The latest published data release on GitHub Releases is `v0.3.0` (matching the current `invariant-miner` package version `0.3.0`); `main` includes post-`v0.3.0` additions — including `InvariantDB.Domains.Security` entries in `data/canonical/`, the optional `[scale]` pipeline, two-stage calibrated retrieval, `cluster_positive` / `fair_clusters` benchmark splits, `sample-audit` / `label-clusters` CLI tooling, Stage 5 CVE fix-diff guard mining (`benchmarks/cve_corpus/mine_fix_guards.py`), out-of-git shard packaging (`.github/workflows/scripts/build_scaled_shards.py`) and the interactive technical paper — so rebuild from `data/` until the next release tag is cut.

Releases are built only by the [`release.yml`](.github/workflows/release.yml) workflow, from the tagged commit: it rebuilds the database from `data/`, recomputes the default TF-IDF + SVD embeddings, and attaches the files with their SHA-256 sums. Whenever `data/` changes on `main`, a new release has to be cut with that workflow before the release assets reflect those changes; until then, rebuild from `data/`.

---

## Development status

Work is tracked in GitHub milestones: M1 (schema, snapshots, Lean core and CI), M2 (mining and clustering), M3 (Lean domain library), M4 (catalog, CLI, MCP server, Skill and benchmark) and M5 (remediation of the independent audit, tracked in [issue #21](https://github.com/posix4e/invariant-db/issues/21)).

See [`ARCHITECTURE.md`](ARCHITECTURE.md) for the system design and the architectural decision records.
