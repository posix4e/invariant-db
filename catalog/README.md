# Invariant Catalog

This directory holds **deterministically exported Markdown documentation** generated from the DuckDB database (`v_agent_invariant_catalog`, `canonical_invariants`, `invariant_clusters`, and `lean_bindings`).

> [!NOTE]
> The automated DuckDB-to-Markdown exporter will be implemented in Milestone 4 (`[M4] Build deterministic DuckDB -> Markdown catalog exporter`). This index summarizes the initial Layer 1 structural patterns and Layer 2 v1 domains.

---

## Layer 1: Structural Patterns (`InvariantDB.Core.Patterns`)

| Pattern | Formal Intuition | Common Inductive Helpers | Typical Exceptions |
| --- | --- | --- | --- |
| `Conserved` | `measure s' = measure s` across every step | Sum decomposition over `Finsupp`/`Finset`; clearing/fee account conservation | Explicit mint/burn operations; rounding dust |
| `NonNegative` | `∀ k ∉ exempt, 0 ≤ val s k` | Precondition guards on debits (`amount ≤ balance`) | System/treasury/overdraft accounts in `exempt` |
| `Bounded` | `lo ≤ measure s ∧ measure s ≤ hi` | Capacity headroom (`allocated + req ≤ cap`) | Soft limits or administrative overrides |
| `Frame` | Untouched keys satisfy `proj s' k = proj s k` | Explicit `touched : Act → Set Key` footprint | Global sweeps, epoch rollovers, migrations |
| `Monotonic` | `measure s ≤ measure s'` across every step | Non-decreasing sequence numbers / timestamps | Explicit resets in new epochs or admin rollbacks |
| `Exclusive` | At most one principal holds resource `r` | Lock-owner token or linear ownership check | Shared read locks vs. exclusive write locks |
| `Idempotent` | Repeating `a` from `s₁` keeps `s₂ = s₁` | Deduplication key / idempotency token set | Side-effecting audit logs or timestamps |
| `Referential` | `refs s ⊆ valid s` | Foreign-key checks on insert; cascade/restrict on delete | Soft-deleted rows or asynchronous tombstones |
| `DisjointAlloc` | `o₁ ≠ o₂ → Disjoint (alloc s o₁) (alloc s o₂)` | Interval/slot non-overlap checks before allocation | Read-only shared fixtures |
| `RoundTrip` | `decode (encode a) = some a` | Bijective field serialization + version tags | Lossy normalization or deprecated fields |

---

## Layer 2: v1 Domain Bundles (`InvariantDB.Domains`)

| # | Domain | Lean Module | Status | Key Invariants |
| --- | --- | --- | --- | --- |
| 1 | Financial Ledgers & Accounting | `InvariantDB.Domains.Ledger` | **Scaffolded** | `totalSupply` conservation, non-negative balances with exempt accounts, frame isolation, holds, idempotent keys |
| 2 | Auth, RBAC & Multi-Tenancy | `InvariantDB.Domains.Auth` | Planned (M3) | No privilege escalation, tenant frame isolation, capability revocation, least-privilege checks |
| 3 | Workflows & State Machines | `InvariantDB.Domains.Workflow` | Planned (M3) | Legal transition DAG, absorbing terminal states, monotonic lifecycle progress, idempotent retries |
| 4 | Resource Allocation, Inventory & Booking | `InvariantDB.Domains.Allocation` | Planned (M3) | Capacity bounds, disjoint interval bookings, `available + reserved + consumed = total` |
| 5 | Distributed Protocols & Consensus | `InvariantDB.Domains.Consensus` | Planned (M3) | Agreement, validity, quorum intersection (`Finset` cardinality), monotonic epochs, Kondo Regular Invariants |
| 6 | Caches, Storage & Serialization | `InvariantDB.Domains.Storage` | Planned (M3) | Secondary-index `Referential` consistency, cache coherence, append-only logs, `RoundTrip` codecs |

Additional domain bundles will be added from **bottom-up empirical clusters** surfaced during Milestone 2 mining.
