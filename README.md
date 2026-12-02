# invariant-db

**Queryable database of mined software application invariants (DuckDB + embeddings) paired with a Mathlib-backed Lean 4 library of reusable invariant templates and domain bundles.**

- **Interactive Progress & Catalog Explorer**: https://posix4e.github.io/invariant-db/
- **Architecture & Decisions**: [`ARCHITECTURE.md`](ARCHITECTURE.md) · **Browse Catalog**: [`catalog/README.md`](catalog/README.md) · **Data Release**: [`v0.1.0`](https://github.com/posix4e/invariant-db/releases/tag/v0.1.0)

`invariant-db` is built for both **human engineers** and **AI coding/verification agents**. It bridges the gap between empirical invariants written in real-world production software and machine-checked formal specifications in Lean 4.

---

## Core Architecture

1. **Two-Tier DuckDB Catalog (`db/`, `miner/`)**
   - **Tier 1 (`canonical_invariants`)**: Curated, PR-reviewed entries (~50–300 high-signal invariants) paired with CI-verified Lean 4 bindings (`lean_bindings`), trigger signals (`when_to_use`), `common_exceptions`, and `inductive_helpers`.
   - **Tier 2 (`invariant_clusters`, `mined_predicates`)**: Open empirical clusters (1,000s) directly queryable by agents via `v_agent_unmapped_clusters` as informal evidence even before formalization.
   - **Offline-first versioning**: All non-embedding tables are versioned directly in git (curated JSONL + compact mined Parquet); per-model float embedding Parquet files live on GitHub Releases and hydrate `FLOAT[]` columns locally. Binary `.duckdb` files are excluded from git.
2. **Bottom-Up Empirical Mining & Clustering (`miner/`)**
   - Stratified multi-source sampling across Rust, TypeScript, Go, Python, Solidity, SQL, Java, TLA+, Dafny, Verus, and Lean — excluding unit-test fixtures (except property/invariant tests), filtering trivial null/type boilerplate, and overweighting SQL DDL, property tests, formal specs, and bug-fix guard diffs.
   - Allows permissive and copyleft repos while recording `commit_sha` for permanent GitHub permalinks and stripping verbatim `raw_expression` and `context_snippet` on non-permissive repos.
   - Design informed by **Raven**, **Kondo (OSDI '24)**, **Autogram**, **Goldberry**, and **Dwyer et al. PSP** (see [`ARCHITECTURE.md`](ARCHITECTURE.md)).
3. **Mathlib-Backed Lean 4 Library (`lean/`)**
   - Pinned to `leanprover/lean4:v4.36.0` and `mathlib4` tag `v4.36.0`, using Lean 4's `module` system with targeted granular Mathlib imports.
   - **Layer 1 (`InvariantDB.Core`)**: Mathlib-free `TransitionSystem`, `Reachable`, `IsInvariant`, `IsInductive`, deterministic `FuncSystem` / `ExceptSystem` adapters, meta-theorems, and 10 reusable structural patterns (`Conserved`, `NonNegative`, `Bounded`, `Frame`, `Monotonic`, `Exclusive`, `Idempotent`, `Referential`, `DisjointAlloc`, `RoundTrip`).
   - **Layer 2 (`InvariantDB.Domains`)**: Domain bundles + worked examples across 6 v1 domains (Financial Ledgers & Accounting; Auth, RBAC & Multi-Tenancy; Workflows & State Machines; Resource Allocation, Inventory & Booking; Distributed Protocols & Consensus; Caches, Storage & Serialization) plus new categories surfaced bottom-up by clustering.
4. **Deterministic Catalog & Local-First Agent Tooling (`catalog/`)**
   - Deterministically exported Markdown summaries under `catalog/`.
   - Local-first Python CLI (JSON output), stdio MCP server, and bundled Agent Skill (`SKILL.md`) using hybrid Autogram token extraction + DuckDB FTS (BM25) + optional cosine similarity — with zero required LLM calls at query time.

---

## Repository Layout

```text
invariant-db/
├── README.md
├── ARCHITECTURE.md
├── LICENSE
├── .gitignore
├── .github/
│   └── workflows/
│       ├── lean.yml
│       └── db-and-miner.yml
├── db/
│   ├── schema.sql
│   └── queries.sql
├── miner/
│   ├── pyproject.toml
│   ├── src/invariant_miner/
│   │   ├── __init__.py
│   │   ├── models.py
│   │   └── db.py
│   └── tests/
│       └── test_db.py
├── catalog/
│   └── README.md
└── lean/
    ├── lean-toolchain
    ├── lakefile.toml
    ├── InvariantDB.lean
    └── InvariantDB/
        ├── Core/
        │   ├── TransitionSystem.lean
        │   └── Patterns.lean
        └── Domains/
            └── Ledger.lean
```

---

## Quickstart

### 1. DuckDB Schema & `invariant-miner` (Python 3.12+)

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -e "./miner[dev]"

# Initialize a local DuckDB database from db/schema.sql
python -c "from invariant_miner.db import init_db; conn = init_db('invariant.duckdb'); print(conn.execute('SHOW ALL TABLES').fetchall())"

# Run validation checks
ruff check miner
pytest miner
```

See [`db/queries.sql`](db/queries.sql) for agent-facing SQL and cosine-similarity queries against `v_agent_invariant_catalog`, `v_agent_unmapped_clusters`, `canonical_invariants`, and `mined_predicates`.

### 2. Lean 4 + Mathlib Library

Requires [`elan`](https://github.com/leanprover/elan).

```bash
cd lean
lake exe cache get
lake build
```

---

## Roadmap

Development is organized into four milestones tracked in GitHub Issues:

- **M1: Foundation** — DuckDB schema validation, git-tracked JSONL/Parquet + release embedding snapshots, VSS hybrid query layer, Lean 4 + Mathlib CI, and DB-to-Lean symbol cross-validation.
- **M2: Mining & Clustering** — Stratified GitHub repo sampling, multi-language predicate extraction, bug-fix diff mining, embeddings, bottom-up clustering, and v0.1 seed harvest (10k+ predicates).
- **M3: Lean 4 Library** — Complete Mathlib-backed domain bundles and compiling worked examples across all 6 v1 domains plus newly discovered clusters.
- **M4: Catalog & Agents** — Deterministic DuckDB-to-Markdown exporter (`catalog/`), local-first Python CLI / stdio MCP server / Agent Skill, and invariant-suggestion recall benchmark.

See [`ARCHITECTURE.md`](ARCHITECTURE.md) for the full system design and architectural decision records.
