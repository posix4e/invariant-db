# Pattern: `Referential`

- **Formal Intuition**: `refs s ⊆ valid s`
- **Common Inductive Helpers**: Foreign-key checks on insert; cascade/restrict on delete
- **Typical Exceptions**: Soft-deleted rows or asynchronous tombstones

## Canonical Invariants Using This Pattern

| Invariant ID | Name | Domains | Empirical Support | Lean Symbols |
| --- | --- | --- | ---: | --- |
| `auth.capability_revocation` | Revoked Capability Exclusion | `auth` | 13 | `InvariantDB.Domains.Auth.CapabilityRevocation` |
| `consensus.kondo_regular_invariants` | Kondo Regular Invariants (Message / Monotonicity / Ownership) | `consensus` | 233 | `InvariantDB.Domains.Consensus.MessageInvariant` |
| `storage.secondary_index_referential` | Secondary-Index Referential Integrity | `storage` | 246 | `InvariantDB.Domains.Storage.Example.indexed_store_referential`, `InvariantDB.Domains.Storage.SecondaryIndexSpec` |
