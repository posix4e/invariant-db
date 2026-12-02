# invariant-db

**Queryable database of mined software application invariants (DuckDB + embeddings) paired with a Mathlib-backed Lean 4 library of reusable invariant templates and domain bundles.**

`invariant-db` is built for both **human engineers** and **AI coding/verification agents**. It bridges the gap between empirical invariants written in real-world production software and machine-checked formal specifications in Lean 4.

---

## Core Architecture

1. **DuckDB + Vector Embeddings (`db/`, `miner/`)**
   - Stores mined guard predicates, SQL constraints, property tests, formal specs, and bug-fix diffs alongside `FLOAT[]` vector embeddings for hybrid SQL + cosine-similarity / DuckDB VSS retrieval.
   - Binary `.duckdb` files are kept out of git; the canonical SQL schema (`db/schema.sql`), example queries (`db/queries.sql`), and reproducible JSONL/Parquet snapshots serve as the versioned source of truth.
2. **Bottom-Up Empirical Mining & Clustering (`miner/`)**
   - Samples diverse public GitHub repositories across Rust, TypeScript, Go, Python, Solidity, SQL, Java, TLA+, Dafny, Verus, and Lean.
   - Extracts `assert` / `require` / `debug_assert!` guards, SQL `CHECK` / `UNIQUE` / `EXCLUDE` constraints, property tests (`Hypothesis`, `proptest`, `fast-check`, Foundry `invariant_*`), formal specs, and bug-fix diffs that introduce missing guards.
   - Clusters predicate embeddings bottom-up and synthesizes canonical invariant entries, trigger signals (`when_to_use`), `common_exceptions`, and `inductive_helpers`.
   - Design informed by **Raven**, **Kondo (OSDI '24)**, **Autogram**, **Goldberry**, and **Dwyer et al. PSP** (see [`ARCHITECTURE.md`](ARCHITECTURE.md)).
3. **Mathlib-Backed Lean 4 Library (`lean/`)**
   - Pinned to `leanprover/lean4:v4.36.0` and `mathlib4` tag `v4.36.0`.
   - **Layer 1 (`InvariantDB.Core`)**: `TransitionSystem`, `Reachable`, `IsInvariant`, `IsInductive`, meta-theorems, and 10 reusable structural patterns (`Conserved`, `NonNegative`, `Bounded`, `Frame`, `Monotonic`, `Exclusive`, `Idempotent`, `Referential`, `DisjointAlloc`, `RoundTrip`).
   - **Layer 2 (`InvariantDB.Domains`)**: Domain bundles + worked examples across 6 v1 domains (Financial Ledgers & Accounting; Auth, RBAC & Multi-Tenancy; Workflows & State Machines; Resource Allocation, Inventory & Booking; Distributed Protocols & Consensus; Caches, Storage & Serialization) plus new categories surfaced bottom-up by clustering.
4. **Deterministic Markdown Catalog (`catalog/`)**
   - Human-browsable Markdown summaries deterministically exported from DuckDB, linking empirical GitHub evidence to CI-verified Lean 4 symbols.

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

See [`db/queries.sql`](db/queries.sql) for agent-facing SQL and cosine-similarity queries against `v_agent_invariant_catalog`, `canonical_invariants`, and `mined_predicates`.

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

- **M1: Foundation** — DuckDB schema validation, JSONL/Parquet snapshots, VSS hybrid query layer, Lean 4 + Mathlib CI, and DB-to-Lean symbol cross-validation.
- **M2: Mining & Clustering** — Broad GitHub repo sampling, multi-language predicate extraction, bug-fix diff mining, embeddings, bottom-up clustering, and v0.1 seed harvest (10k+ predicates).
- **M3: Lean 4 Library** — Complete Mathlib-backed domain bundles and compiling worked examples across all 6 v1 domains plus newly discovered clusters.
- **M4: Catalog & Agents** — Deterministic DuckDB-to-Markdown exporter (`catalog/`), agent query CLI / MCP server, and invariant-suggestion recall benchmark.

See [`ARCHITECTURE.md`](ARCHITECTURE.md) for the full system design.
