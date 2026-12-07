# Invariant Catalog

Deterministically exported from DuckDB (`v_agent_invariant_catalog` and `v_agent_unmapped_clusters`).

## Corpus Summary

- **Repositories mined** (pinned in `data/corpus_manifest.json`): 53
- **Mined predicates**: 15586 (1762 from repositories without a permissive license are stored as identifier-abstracted shapes only)
- **Clusters**: 232 covering 7911 predicates; the other 7675 predicates are unclustered outliers
  - linked to a Tier 1 invariant after review: 6 clusters (130 predicates)
  - open Tier 2 clusters with a coherent theme: 167 clusters (5339 predicates)
  - reviewed as having no coherent theme (`Noise`): 59 clusters (2442 predicates)
- **Tier 1 canonical invariants**: 25
- **Lean 4 bindings**: 190 (140 theorems); existence, kind and axioms are checked in CI

| Language | Predicates |
| --- | ---: |
| Go | 3096 |
| Rust | 2579 |
| TypeScript | 1966 |
| Java | 1932 |
| Python | 1122 |
| C++ | 1075 |
| Dafny | 797 |
| Zig | 755 |
| C | 753 |
| Solidity | 515 |
| Certora | 448 |
| TLA+ | 404 |
| Lean | 62 |
| SQL | 59 |
| JavaScript | 23 |

| Source kind | Predicates |
| --- | ---: |
| `runtime_guard` | 12574 |
| `formal_spec` | 2312 |
| `property_test` | 565 |
| `bugfix_diff` | 76 |
| `sql_constraint` | 59 |

"Empirical support" below is the number of predicates in clusters a reviewer linked to the invariant; see `data/curation/cluster_labels.json` for each link's rationale.

---

## Layer 1: Structural Patterns (`InvariantDB.Core.Patterns`)

| Pattern | Canonical Entries | Formal Intuition | Common Inductive Helpers | Typical Exceptions |
| --- | ---: | --- | --- | --- |
| [`Bounded`](patterns/bounded.md) | 5 | `lo ≤ measure s ∧ measure s ≤ hi` | Capacity headroom (`allocated + req ≤ cap`) | Soft limits or administrative overrides |
| [`Conserved`](patterns/conserved.md) | 3 | `measure s' = measure s` across every step | Sum decomposition over `Finsupp`/`Finset`; clearing/fee account conservation | Explicit mint/burn operations; rounding dust |
| [`DisjointAlloc`](patterns/disjointalloc.md) | 1 | `o₁ ≠ o₂ → Disjoint (alloc s o₁) (alloc s o₂)` | Interval/slot non-overlap checks before allocation | Read-only shared fixtures |
| [`Exclusive`](patterns/exclusive.md) | 2 | At most one principal holds resource `r` | Lock-owner token or linear ownership check | Shared read locks vs. exclusive write locks |
| [`Frame`](patterns/frame.md) | 3 | Untouched keys satisfy `proj s' k = proj s k` | Explicit `touched : Act → Set Key` footprint | Global sweeps, epoch rollovers, migrations |
| [`Idempotent`](patterns/idempotent.md) | 1 | Repeating `a` from `s₁` keeps `s₂ = s₁` | Deduplication key / idempotency token set | Side-effecting audit logs or timestamps |
| [`Monotonic`](patterns/monotonic.md) | 2 | `measure s ≤ measure s'` across every step | Non-decreasing sequence numbers / timestamps | Explicit resets in new epochs or admin rollbacks |
| [`NonNegative`](patterns/nonnegative.md) | 1 | `∀ k ∉ exempt, 0 ≤ val s k` | Precondition guards on debits (`amount ≤ balance`) | System/treasury/overdraft accounts in `exempt` |
| [`Referential`](patterns/referential.md) | 6 | `refs s ⊆ valid s` | Foreign-key checks on insert; cascade/restrict on delete | Soft-deleted rows or asynchronous tombstones |
| [`RoundTrip`](patterns/roundtrip.md) | 1 | `decode (encode a) = some a` | Bijective field serialization + version tags | Lossy normalization or deprecated fields |

---

## Layer 2: Domain Bundles (`InvariantDB.Domains`)

| Domain | Lean Module | Canonical Entries | Empirical Support |
| --- | --- | ---: | ---: |
| [Accounting & Bookkeeping](domains/accounting.md) (`accounting`) | `InvariantDB.Domains.Ledger` | 1 | 0 |
| [Resource Allocation, Inventory & Booking](domains/allocation.md) (`allocation`) | `InvariantDB.Domains.Allocation` | 5 | 0 |
| [Auth, RBAC & Multi-Tenancy](domains/auth.md) (`auth`) | `InvariantDB.Domains.Auth` | 6 | 84 |
| [Distributed Protocols & Consensus](domains/consensus.md) (`consensus`) | `InvariantDB.Domains.Consensus` | 3 | 0 |
| [Additional Hand-Written Templates](domains/discovered.md) (`discovered`) | `InvariantDB.Domains.Discovered` | 3 | 0 |
| [Financial Ledgers & Accounting](domains/ledger.md) (`ledger`) | `InvariantDB.Domains.Ledger` | 7 | 70 |
| [Pricing, Slippage & Rollouts](domains/pricing_slippage.md) (`pricing_slippage`) | `InvariantDB.Domains.Discovered` | 1 | 0 |
| [Rate Limiting & Throttling](domains/rate_limiting.md) (`rate_limiting`) | `InvariantDB.Domains.Discovered` | 1 | 0 |
| [Replay Protection & Nonces](domains/replay_security.md) (`replay_security`) | `InvariantDB.Domains.Discovered` | 1 | 0 |
| [Application Security & Boundary Safety](domains/security.md) (`security`) | `InvariantDB.Domains.Security` | 5 | 0 |
| [Caches, Storage & Serialization](domains/storage.md) (`storage`) | `InvariantDB.Domains.Storage` | 3 | 46 |
| [Workflows & State Machines](domains/workflow.md) (`workflow`) | `InvariantDB.Domains.Workflow` | 2 | 0 |

---

## Top Open Empirical Clusters (`v_agent_unmapped_clusters`)

| Cluster ID | Label | Structural Hint | Domains | Members |
| --- | --- | --- | --- | ---: |
| `cluster:59a8752e695b` | TLA+ type invariants (TypeOK) and safety predicates over process/pc state variables | `Referential` | `formal`, `consensus` | 127 |
| `cluster:b53a747f29c1` | Collection must be non-empty (len == 0 rejected); a few exact-length assertions | `Bounded` | `general` | 119 |
| `cluster:99ca0f473584` | Kind/variant tag must be the expected one (expr.kind, reflect.Kind, message kind) | `Bounded` | `compiler`, `general` | 101 |
| `cluster:a2e213a603dc` | Version must be supported, compatible, or equal to the expected version | `Bounded` | `general`, `storage`, `networking` | 98 |
| `cluster:f6095241d677` | Membership checks via contains: value must (or must not) be in a collection, set or range | `Referential` | `general`, `formal` | 83 |
| `cluster:a7c84b1a6cb6` | Numeric input must be a valid number: not NaN, finite, integer or non-negative | `Bounded` | `general` | 81 |
| `cluster:23e62dec1318` | Generic numeric bound comparisons (a <= b; parameter must be positive or in range) | `Bounded` | `general`, `formal` | 77 |
| `cluster:08fe91e8d86d` | Entity status must (or must not) equal a specific lifecycle status before proceeding | `Bounded` | `workflow`, `general` | 75 |
| `cluster:179784cd66a5` | JS/TS runtime type guards: value must be an object, string or number of expected shape | `Bounded` | `general` | 75 |
| `cluster:bc7fa436e7b7` | Generic lower-bound assertions: value >= 0 or >= a minimum | `Bounded` | `general` | 71 |
| `cluster:bf2f8c1d711a` | Receiver's own state field must be in the expected state (often idle) before proceeding | `Bounded` | `workflow`, `general` | 71 |
| `cluster:dc536b0c38ce` | Argument-list checks, mostly expected argument count (arity) | `Bounded` | `compiler`, `general` | 70 |
| `cluster:c3923c9378d9` | Optional TypeScript fields: must be defined, or if defined must match/validate | `Referential` | `general` | 69 |
| `cluster:1ea4b01f16bc` | Numeric bound checks: quantities vs totals (MathBN) and integer-width overflow limits | `Bounded` | `general`, `allocation` | 65 |
| `cluster:52ddac67da8b` | Name validation: well-formed identifier and no clash with an existing name | `Bounded` | `general`, `compiler` | 64 |
| `cluster:eeda43adce60` | Verus postconditions on a &mut ghost resource's final value relative to its old value | `Monotonic` | `formal` | 64 |
| `cluster:15c0ac0a3e34` | Buffer length, index or size stays within the buffer's bounds or a size limit | `Bounded` | `storage`, `general` | 60 |
| `cluster:075ccf5e5a6a` | Offset validity checks: non-negative, below buffer/limit, expected numeric type | `Bounded` | `storage`, `general` | 58 |
| `cluster:5de308b8f687` | Expiry and timeout checks: current time must not be past the expiry or deadline | `Bounded` | `auth`, `general` | 57 |
| `cluster:94f30a9c771d` | Solana program account checks: supplied account key must match the key stored in state | `Referential` | `security`, `ledger` | 55 |
