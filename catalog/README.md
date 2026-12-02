# Invariant Catalog

Deterministically exported from DuckDB (`v_agent_invariant_catalog` and `v_agent_unmapped_clusters`).

## Corpus Summary

- **Repositories Crawled**: 57
- **Mined Predicates**: 10040
- **Empirical Clusters**: 251
- **Tier 1 Canonical Invariants**: 20
- **CI-Verified Lean 4 Bindings**: 36

---

## Layer 1: Structural Patterns (`InvariantDB.Core.Patterns`)

| Pattern | Canonical Entries | Formal Intuition | Common Inductive Helpers | Typical Exceptions |
| --- | ---: | --- | --- | --- |
| [`Bounded`](patterns/bounded.md) | 4 | `lo ≤ measure s ∧ measure s ≤ hi` | Capacity headroom (`allocated + req ≤ cap`) | Soft limits or administrative overrides |
| [`Conserved`](patterns/conserved.md) | 3 | `measure s' = measure s` across every step | Sum decomposition over `Finsupp`/`Finset`; clearing/fee account conservation | Explicit mint/burn operations; rounding dust |
| [`DisjointAlloc`](patterns/disjointalloc.md) | 1 | `o₁ ≠ o₂ → Disjoint (alloc s o₁) (alloc s o₂)` | Interval/slot non-overlap checks before allocation | Read-only shared fixtures |
| [`Exclusive`](patterns/exclusive.md) | 2 | At most one principal holds resource `r` | Lock-owner token or linear ownership check | Shared read locks vs. exclusive write locks |
| [`Frame`](patterns/frame.md) | 2 | Untouched keys satisfy `proj s' k = proj s k` | Explicit `touched : Act → Set Key` footprint | Global sweeps, epoch rollovers, migrations |
| [`Idempotent`](patterns/idempotent.md) | 1 | Repeating `a` from `s₁` keeps `s₂ = s₁` | Deduplication key / idempotency token set | Side-effecting audit logs or timestamps |
| [`Monotonic`](patterns/monotonic.md) | 2 | `measure s ≤ measure s'` across every step | Non-decreasing sequence numbers / timestamps | Explicit resets in new epochs or admin rollbacks |
| [`NonNegative`](patterns/nonnegative.md) | 1 | `∀ k ∉ exempt, 0 ≤ val s k` | Precondition guards on debits (`amount ≤ balance`) | System/treasury/overdraft accounts in `exempt` |
| [`Referential`](patterns/referential.md) | 3 | `refs s ⊆ valid s` | Foreign-key checks on insert; cascade/restrict on delete | Soft-deleted rows or asynchronous tombstones |
| [`RoundTrip`](patterns/roundtrip.md) | 1 | `decode (encode a) = some a` | Bijective field serialization + version tags | Lossy normalization or deprecated fields |

---

## Layer 2: Domain Bundles (`InvariantDB.Domains`)

| Domain | Lean Module | Canonical Entries | Empirical Support |
| --- | --- | ---: | ---: |
| [Resource Allocation, Inventory & Booking](domains/allocation.md) (`allocation`) | `InvariantDB.Domains.Allocation` | 5 | 1589 |
| [Auth, RBAC & Multi-Tenancy](domains/auth.md) (`auth`) | `InvariantDB.Domains.Auth` | 6 | 978 |
| [Distributed Protocols & Consensus](domains/consensus.md) (`consensus`) | `InvariantDB.Domains.Consensus` | 3 | 247 |
| [Bottom-Up Empirical Domain Templates](domains/discovered.md) (`discovered`) | `InvariantDB.Domains.Discovered` | 3 | 735 |
| [Financial Ledgers & Accounting](domains/ledger.md) (`ledger`) | `InvariantDB.Domains.Ledger` | 7 | 1486 |
| [Caches, Storage & Serialization](domains/storage.md) (`storage`) | `InvariantDB.Domains.Storage` | 3 | 538 |
| [Workflows & State Machines](domains/workflow.md) (`workflow`) | `InvariantDB.Domains.Workflow` | 2 | 116 |
| [Accounting](domains/accounting.md) (`accounting`) | `InvariantDB.Domains` | 1 | 70 |
| [Pricing Slippage](domains/pricing_slippage.md) (`pricing_slippage`) | `InvariantDB.Domains` | 1 | 360 |
| [Rate Limiting](domains/rate_limiting.md) (`rate_limiting`) | `InvariantDB.Domains` | 1 | 232 |
| [Replay Security](domains/replay_security.md) (`replay_security`) | `InvariantDB.Domains` | 1 | 143 |

---

## Top Open Empirical Clusters (`v_agent_unmapped_clusters`)

| Cluster ID | Label | Structural Hint | Domains | Members |
| --- | --- | --- | --- | ---: |
| `cluster:df1cbeb7fe32` | Bounded guard on await, fc, prop | `Bounded` | `general` | 294 |
| `cluster:1a21671aca74` | Bounded guard on fc, property, arb | `Bounded` | `replay_security` | 197 |
| `cluster:0d301bf53af8` | Bounded guard on minimal, v1, runner | `Bounded` | `storage` | 61 |
| `cluster:5ccd4221fa02` | Bounded guard on ok | `Bounded` | `general` | 60 |
| `cluster:0d07b159df83` | Bounded guard on decreases | `Bounded` | `general` | 59 |
| `cluster:c83987006511` | Bounded guard on requires | `Bounded` | `general` | 57 |
| `cluster:6037e32d1fca` | NonNegative guard on is, isinstance, coro | `NonNegative` | `workflow` | 55 |
| `cluster:c1d461a1faa6` | Bounded guard on given, st, min | `Bounded` | `general` | 50 |
| `cluster:9050e05b915a` | Bounded guard on fc, property, nat | `Bounded` | `general` | 48 |
| `cluster:9928db354eec` | Bounded guard on in, out, all | `Bounded` | `workflow`, `consensus`, `storage` | 47 |
| `cluster:9d1200f593ee` | Bounded guard on num, minimal, lambda | `Bounded` | `storage` | 47 |
| `cluster:c6db3258b6e1` | Bounded guard on ensures | `Bounded` | `general` | 47 |
| `cluster:25ea6d49a1c5` | Conserved guard on requires, valid, ensures | `Conserved` | `storage` | 46 |
| `cluster:f4086e739642` | Bounded guard on given, st, integers | `Bounded` | `general` | 45 |
| `cluster:29e78786e709` | Referential guard on accounts, length, erc3643 | `Referential` | `ledger` | 42 |
| `cluster:51920344d112` | NonNegative guard on counts, f32, vec | `NonNegative` | `workflow` | 42 |
| `cluster:61511fdda005` | Bounded guard on check, subject, id | `Bounded` | `general` | 42 |
| `cluster:a7044a166637` | NonNegative guard on theorem, inverse, left | `NonNegative` | `workflow` | 42 |
| `cluster:ca9a696bc23a` | Bounded guard on requires, length0, length1 | `Bounded` | `general` | 40 |
| `cluster:eeccb53671f0` | Bounded guard on result, is, err | `Bounded` | `general` | 39 |
