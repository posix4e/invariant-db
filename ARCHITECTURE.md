# Architecture

`invariant-db` pairs an **empirical database of mined software invariants** (DuckDB + vector embeddings) with a **formal, Mathlib-backed Lean 4 template library**. Its goal is to let both engineers and AI agents start from real-world invariant patterns, understand common edge cases and inductive strengthening helpers, and immediately instantiate machine-checked Lean 4 specifications.

---

## 1. End-to-End Pipeline

```text
GitHub Public Repos (Permissive + Copyleft)
   │
   ▼
[1. Stratified Repo Sampler] ──► repos (metadata, language, license, domain_hint)
   │
   ▼
[2. Multi-Language Extractors, Bug-Fix Diff Miner & Boilerplate Filter]
   │  - Runtime guards: assert, require, debug_assert!, revert (boilerplate filtered)
   │  - High-signal sources (overweighted): SQL DDL (CHECK/UNIQUE/EXCLUDE/FK),
   │    property tests (Hypothesis/proptest/fast-check/Foundry), formal specs
   │    (TLA+/Dafny/Verus/Lean/Certora), bug-fix guard diffs
   │  - Strip raw_expression & context_snippet for non-permissive licenses;
   │    record commit_sha for permanent GitHub permalinks
   ▼
mined_predicates (raw_expression?, normalized_expr, variable_names, commit_sha, FLOAT[] embedding)
   │
   ▼
[3. Normalizer + Unsupervised Semantic Clustering + LLM Synthesis]
   │  - Canonicalize identifiers/literals while preserving semantic roles
   │  - HDBSCAN / UMAP over predicate embeddings
   │  - Synthesize label, summary, structural_hint, when_to_use,
   │    common_exceptions, inductive_helpers
   ▼
invariant_clusters ◄──► cluster_memberships   [Tier 2: open empirical evidence]
   │
   │  (PR-reviewed curation)
   ▼
canonical_invariants ◄──► invariant_cluster_links   [Tier 1: curated catalog]
   │
   ├──► [4a. Deterministic Markdown Exporter]  ──► catalog/
   ├──► [4b. Local-First CLI + stdio MCP + Skill] ──► v_agent_invariant_catalog & v_agent_unmapped_clusters
   └──► [4c. Lean 4 Cross-Validator]           ──► lean_bindings ──► lean/InvariantDB/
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

## 3. Architectural Decisions (ADRs)

| # | Area | Locked-In Decision |
| --- | --- | --- |
| **ADR-1** | **Two-Tier Catalog Ontology** | Maintain a **two-tier** separation: curated, PR-reviewed `canonical_invariants` (~50–300 high-signal entries with CI-verified Lean bindings) alongside open empirical `invariant_clusters` (1,000s, queryable directly via `v_agent_unmapped_clusters` as informal evidence before formalization). |
| **ADR-2** | **Model-Agnostic Vectors & VSS** | Keep `embedding` columns on source tables model-agnostic as `FLOAT[]` for portability across embedding models. When scaling past ~50k rows, materialize an optional fixed-dimension `FLOAT[D]` projection table indexed with DuckDB's `vss` HNSW index. |
| **ADR-3** | **Hybrid Local-First Agent Retrieval** | Power `query-by-code` via **Autogram variable/type token extraction + DuckDB FTS (BM25) + optional cosine similarity** over structured NL/variable cards. Works fully offline with zero required LLM call at query time. |
| **ADR-4** | **Relational + Functional Lean Core** | Keep relational `TransitionSystem` as the universal Layer 1 foundation (supporting nondeterministic Consensus/Kondo protocols), paired with first-class deterministic `FuncSystem` (`Option State`) and `ExceptSystem` (`Except Err State`) adapters (`.toTransitionSystem`, `.isInductive_of_exec`, `.isInvariant_of_exec`) in `InvariantDB.Core`. |
| **ADR-5** | **Lean 4 `module` System & Import Hygiene** | Adopt Lean 4's `module` system (`module`, `public import`, `@[expose] public section`) across all `InvariantDB` files for zero warnings and fast incremental builds. Keep `InvariantDB.Core.TransitionSystem` 100% Mathlib-free, and use targeted granular Mathlib imports (never `import Mathlib`) in `Patterns` and `Domains`. |
| **ADR-6** | **Stratified Mining & Noise Filtering** | Use stratified multi-source sampling, exclude unit-test fixtures (except property/invariant tests), filter trivial null/type boilerplate before embedding, and overweight high-signal sources (SQL DDL, property tests, formal specs, bug-fix guard diffs). |
| **ADR-7** | **Permissive + Copyleft License Policy** | Allow both permissive and copyleft repos during mining, always record `commit_sha` for permanent GitHub permalinks, and strip verbatim `raw_expression` and `context_snippet` on non-permissive repos (enforced by `CHECK (raw_expression IS NOT NULL OR normalized_expr IS NOT NULL)`). |
| **ADR-8** | **Git vs. Release Split & Agent Packaging** | Version all non-embedding tables directly in git (curated JSONL + compact mined Parquet) so `git clone` provides a complete offline-queryable database; publish per-model float embedding Parquet files on GitHub Releases. Distribute agent access as a local-first Python CLI (JSON) + stdio MCP server + bundled Agent Skill (`SKILL.md`). |

---

## 4. DuckDB Schema (`db/schema.sql`)

| Object | Role |
| --- | --- |
| `repos` | Crawled GitHub repositories, primary language, SPDX license, stars, and domain hint. |
| `mined_predicates` | Extracted guards, constraints, property tests, formal specs, and diff-mined guards with `commit_sha`, nullable `raw_expression`, `normalized_expr`, `variable_names VARCHAR[]`, and `embedding FLOAT[]`. |
| `invariant_clusters` | Clusters produced by unsupervised embedding clustering (`centroid FLOAT[]`, `structural_hint`, `domain_hints VARCHAR[]`, `member_count`). |
| `cluster_memberships` | Many-to-many weighted membership mapping `mined_predicates` to `invariant_clusters`. |
| `canonical_invariants` | Curated Tier 1 catalog entries (`structural_pattern`, `domains`, `formal_sketch`, `when_to_use`, `common_exceptions`, `inductive_helpers`, `embedding`). |
| `invariant_cluster_links` | Provenance links connecting `canonical_invariants` to empirical `invariant_clusters`. |
| `lean_bindings` | Links each `canonical_invariant` to a concrete `(lean_module, lean_symbol, kind)` verified in CI. |
| `v_agent_invariant_catalog` | Tier 1 agent-ready view pre-aggregating `empirical_predicate_count` from linked clusters and `lean_symbols` from `lean_bindings` without Cartesian double-counting. |
| `v_agent_unmapped_clusters` | Tier 2 view exposing empirical `invariant_clusters` not yet promoted/linked into `canonical_invariants`. |

---

## 5. Two-Layer Lean 4 + Mathlib Library (`lean/`)

Pinned to `leanprover/lean4:v4.36.0` and `mathlib4` `v4.36.0` with `relaxedAutoImplicit = false`:

### Layer 1: `InvariantDB.Core`

- **`InvariantDB.Core.TransitionSystem`** *(Mathlib-free)*:
  - `TransitionSystem State Act` (`init`, `step`), `Reachable ts s`, `IsInvariant ts P`, `IsInductive ts P`
  - Deterministic adapters: `FuncSystem` (`Option State`) and `ExceptSystem` (`Except Err State`) with `.toTransitionSystem`, `.isInductive_of_exec`, `.isInvariant_of_exec`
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

Every `lean_bindings` row in DuckDB identifies a `lean_module` and `lean_symbol` for a Tier 1 `canonical_invariant`. In Milestone 1, CI generates a Lean verification module containing `#check` assertions for every registered symbol so that renames, deletions, or broken module paths fail the build immediately.
