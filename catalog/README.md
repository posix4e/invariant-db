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
| [Resource Allocation, Inventory & Booking](domains/allocation.md) (`allocation`) | `InvariantDB.Domains.Allocation` | 5 | 215 |
| [Auth, RBAC & Multi-Tenancy](domains/auth.md) (`auth`) | `InvariantDB.Domains.Auth` | 6 | 469 |
| [Distributed Protocols & Consensus](domains/consensus.md) (`consensus`) | `InvariantDB.Domains.Consensus` | 3 | 353 |
| [Bottom-Up Empirical Domain Templates](domains/discovered.md) (`discovered`) | `InvariantDB.Domains.Discovered` | 3 | 136 |
| [Financial Ledgers & Accounting](domains/ledger.md) (`ledger`) | `InvariantDB.Domains.Ledger` | 7 | 778 |
| [Caches, Storage & Serialization](domains/storage.md) (`storage`) | `InvariantDB.Domains.Storage` | 3 | 437 |
| [Workflows & State Machines](domains/workflow.md) (`workflow`) | `InvariantDB.Domains.Workflow` | 2 | 185 |
| [Accounting](domains/accounting.md) (`accounting`) | `InvariantDB.Domains` | 1 | 209 |
| [Pricing Slippage](domains/pricing_slippage.md) (`pricing_slippage`) | `InvariantDB.Domains` | 1 | 55 |
| [Rate Limiting](domains/rate_limiting.md) (`rate_limiting`) | `InvariantDB.Domains` | 1 | 0 |
| [Replay Security](domains/replay_security.md) (`replay_security`) | `InvariantDB.Domains` | 1 | 81 |

---

## Top Open Empirical Clusters (`v_agent_unmapped_clusters`)

| Cluster ID | Label | Structural Hint | Domains | Members |
| --- | --- | --- | --- | ---: |
| `cluster:726c2cdb031a` | Solidity low-level call success & reentrancy guards | `Exclusive` | `ledger`, `security` | 60 |
| `cluster:0d07b159df83` | Verus loop & recursion termination measures (decreases) | `Monotonic` | `formal` | 59 |
| `cluster:c83987006511` | Verus numeric function preconditions (requires) | `Bounded` | `formal` | 57 |
| `cluster:c33c5840e815` | Checked arithmetic overflow/underflow guards (SafeMath) | `Bounded` | `ledger`, `arithmetic` | 56 |
| `cluster:b8d45693443d` | Solidity non-zero owner & approver address guards | `Referential` | `auth`, `ledger` | 49 |
| `cluster:c6db3258b6e1` | Verus return-value equality postconditions (ensures) | `Conserved` | `formal` | 47 |
| `cluster:11683d0bcf58` | SEV-SNP attestation report ABI struct field-offset invariants | `Conserved` | `storage`, `security` | 42 |
| `cluster:61511fdda005` | SQL CHECK column inequality & numeric range constraints | `Bounded` | `storage`, `sql` | 42 |
| `cluster:01d2a7b31812` | Dafny division & index-bound postconditions | `Bounded` | `formal`, `arithmetic` | 40 |
| `cluster:3abf9b36d5c5` | Dafny algebraic & non-empty collection preconditions | `Referential` | `formal` | 40 |
| `cluster:ca9a696bc23a` | Dafny positive integer & array-length preconditions | `NonNegative` | `formal` | 40 |
| `cluster:ce301c8aa6d2` | Lean 4 string/UTF-8 fold validity preservation theorems | `Referential` | `formal`, `storage` | 36 |
| `cluster:fe18aa4fcfda` | Async future poll-pending readiness invariants | `Monotonic` | `concurrency` | 36 |
| `cluster:92a0568ee650` | Verus implication & predicate-preservation postconditions | `Referential` | `formal` | 35 |
| `cluster:fe8674687de3` | Secret & PII debug-formatting redaction invariants | `Frame` | `security`, `privacy` | 33 |
| `cluster:368dee6ea0d1` | Solidity non-zero initial admin & royalty receiver guards | `Referential` | `auth`, `ledger` | 32 |
| `cluster:6938c4cd3481` | Verus functional postcondition implications | `Conserved` | `formal` | 32 |
| `cluster:7af0f550847a` | Bit-shift width & integer range guards (bugfix diffs) | `Bounded` | `arithmetic` | 32 |
| `cluster:8b742133b025` | Dafny/Verus universally quantified arithmetic postconditions | `Conserved` | `formal` | 31 |
| `cluster:c14c95db8593` | Solidity bit-width upper-bound guards (x < 1 << N) | `Bounded` | `arithmetic` | 31 |
