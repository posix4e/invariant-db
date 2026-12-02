# Pattern: `DisjointAlloc`

- **Formal Intuition**: `o₁ ≠ o₂ → Disjoint (alloc s o₁) (alloc s o₂)`
- **Common Inductive Helpers**: Interval/slot non-overlap checks before allocation
- **Typical Exceptions**: Read-only shared fixtures

## Canonical Invariants Using This Pattern

| Invariant ID | Name | Domains | Empirical Support | Lean Symbols |
| --- | --- | --- | ---: | --- |
| `allocation.capacity_and_disjoint_bookings` | Capacity Bound & Disjoint Interval Bookings | `allocation` | 26 | `InvariantDB.Domains.Allocation.CapacityBound`, `InvariantDB.Domains.Allocation.DisjointBookings` |
