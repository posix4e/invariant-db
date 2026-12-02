# Architecture

`invariant-db` pairs an **empirical database of mined software invariants** (DuckDB + vector embeddings) with a **formal, Mathlib-backed Lean 4 template library**. Its goal is to let both engineers and AI agents start from real-world invariant patterns, understand common edge cases and inductive strengthening helpers, and immediately instantiate machine-checked Lean 4 specifications.

---

## 1. End-to-End Pipeline

```text
GitHub Public Repos
   │
   ▼
[1. Repo Sampler] ──► repos (metadata, language, license, domain_hint)
   │
   ▼
[2. Multi-Language Extractors & Bug-Fix Diff Miner]
   │  - Runtime guards: assert, require, debug_assert!, revert
   │  - SQL DDL: CHECK, UNIQUE, FOREIGN KEY, EXCLUDE
   │  - Property tests: Hypothesis, proptest, fast-check, Foundry invariant_*
   │  - Formal specs: TLA+, Dafny, Verus, Lean 4, Certora CVL
   │  - Bug-fix diffs introducing missing guards
   ▼
mined_predicates (raw_expression, context_snippet, variable_names, FLOAT[] embedding)
   │
   ▼
[3. Normalizer + Unsupervised Semantic Clustering + LLM Synthesis]
   │  - Canonicalize identifiers/literals while preserving semantic roles
   │  - HDBSCAN / UMAP over predicate embeddings
   │  - Synthesize label, summary, structural_hint, when_to_use,
   │    common_exceptions, inductive_helpers; surface unmapped clusters
   ▼
invariant_clusters ◄──► cluster_memberships
   │
   ▼
canonical_invariants ◄──► invariant_cluster_links
   │
   ├──► [4a. Deterministic Markdown Exporter] ──► catalog/
   ├──► [4b. Agent Retrieval (SQL + VSS)]     ──► v_agent_invariant_catalog
   └──► [4c. Lean 4 Cross-Validator]          ──► lean_bindings ──► lean/InvariantDB/
```

---

## 2. Research Foundations

The mining, clustering, and formalization taxonomy is grounded in five lines of prior work:

- **Raven**: Mining real-world guard predicates from production codebases and semantically clustering them to discover recurring specification idioms rather than relying solely on synthetic examples.
- **Kondo (OSDI '24)**: Separating **Regular Invariants**—local/structural properties grouped into *Message*, *Monotonicity*, and *Ownership* patterns—from **Protocol Invariants** that require global or cross-participant reasoning.
- **Autogram**: Exploiting the observation that developer-chosen variable and field names (`balance`, `tenant_id`, `epoch`, `reserved`, `nonce`) carry strong latent grammar indicating which invariants apply.
- **Goldberry**: Organizing discovered invariants into a domain-oriented cluster taxonomy with explicit trigger conditions and exception patterns.
- **Dwyer et al. (Property Specification Patterns / PSP)**: Providing canonical temporal and state-transition pattern templates that bridge informal developer intent and formal logic.

---

## 3. DuckDB Schema & Artifact Strategy (`db/schema.sql`)

### Why DuckDB + JSONL/Parquet Snapshots (Not Binary `.duckdb` in Git)

Binary `.duckdb` files do not diff cleanly in Git and bloat repository history across updates. Instead:

- `db/schema.sql` is the single canonical DDL source of truth.
- Reproducible **JSONL / Parquet snapshots** (and release artifacts) store mined data deterministically and rebuild into a local `.duckdb` file via `invariant-miner`.
- `*.duckdb` files are ignored in `.gitignore`.

### Tables & View

| Object | Role |
| --- | --- |
| `repos` | Crawled GitHub repositories, primary language, license, stars, and domain hint. |
| `mined_predicates` | Extracted guards, constraints, property tests, formal specs, and diff-mined guards with `variable_names VARCHAR[]` and `embedding FLOAT[]`. |
| `invariant_clusters` | Clusters produced by unsupervised embedding clustering (`centroid FLOAT[]`, `structural_hint`, `domain_hints VARCHAR[]`, `member_count`). |
| `cluster_memberships` | Many-to-many weighted membership mapping `mined_predicates` to `invariant_clusters`. |
| `canonical_invariants` | Curated/synthesized invariant catalog entries (`structural_pattern`, `domains`, `formal_sketch`, `when_to_use`, `common_exceptions`, `inductive_helpers`, `embedding`). |
| `invariant_cluster_links` | Provenance links connecting `canonical_invariants` to empirical `invariant_clusters`. |
| `lean_bindings` | Links each `canonical_invariant` to a concrete `(lean_module, lean_symbol, kind)` checked in CI. |
| `v_agent_invariant_catalog` | Agent-ready view pre-aggregating `empirical_predicate_count` from linked clusters and `lean_symbols` from `lean_bindings` without Cartesian double-counting. |

### Hybrid SQL + Vector Retrieval

Agents query `canonical_invariants` and `mined_predicates` using DuckDB's `list_cosine_similarity` over `FLOAT[]` embeddings combined with SQL filters over `domains`, `structural_pattern`, `language`, and `variable_names` (with optional DuckDB `vss` HNSW indexing over fixed-dimension `FLOAT[N]` projections).

---

## 4. Two-Layer Lean 4 + Mathlib Library (`lean/`)

Pinned to `leanprover/lean4:v4.36.0` and `mathlib4` `v4.36.0` with `relaxedAutoImplicit = false`:

### Layer 1: `InvariantDB.Core`

- **`InvariantDB.Core.TransitionSystem`**:
  - `TransitionSystem State Act` (`init`, `step`)
  - `Reachable ts s`
  - `IsInvariant ts P`
  - `IsInductive ts P`
  - Meta-theorems: `IsInductive.isInvariant`, `IsInductive.and`, `isInvariant_of_strengthening`
- **`InvariantDB.Core.Patterns`**:
  - 10 reusable structural templates: `Conserved` (with `Conserved.const_on_reachable`), `NonNegative` (parameterized by an `exempt` set), `Bounded`, `Frame`, `Monotonic`, `Exclusive`, `Idempotent`, `Referential`, `DisjointAlloc`, and `RoundTrip`.

### Layer 2: `InvariantDB.Domains`

Mathlib-backed domain bundles and compiling worked examples across six v1 domains, plus new domains surfaced bottom-up from M2 clustering:

1. **Financial Ledgers & Accounting** (`InvariantDB.Domains.Ledger`, scaffolded with `Finsupp`-backed `totalSupply`, `ClosedLedgerSpec`, and `ClosedLedgerSpec.zero_net_supply`)
2. **Auth, RBAC & Multi-Tenancy** (`InvariantDB.Domains.Auth`)
3. **Workflows & State Machines** (`InvariantDB.Domains.Workflow`)
4. **Resource Allocation, Inventory & Booking** (`InvariantDB.Domains.Allocation`)
5. **Distributed Protocols & Consensus** (`InvariantDB.Domains.Consensus`)
6. **Caches, Storage & Serialization** (`InvariantDB.Domains.Storage`)

### CI Cross-Validation

Every `lean_bindings` row in DuckDB identifies a `lean_module` and `lean_symbol`. In Milestone 1, CI generates a Lean verification module containing `#check` assertions for every registered symbol so that renames, deletions, or broken module paths fail the build immediately.
