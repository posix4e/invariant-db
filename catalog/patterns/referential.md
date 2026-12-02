# Pattern: `Referential`

- **Formal Intuition**: `refs s ⊆ valid s`
- **Common Inductive Helpers**: Foreign-key checks on insert; cascade/restrict on delete
- **Typical Exceptions**: Soft-deleted rows or asynchronous tombstones

## Canonical Invariants Using This Pattern

| Invariant ID | Name | Domains | Empirical Support | Lean Symbols |
| --- | --- | --- | ---: | --- |
| `auth.capability_revocation` | Revoked Capability Exclusion | `auth` | 0 | `InvariantDB.Domains.Auth.CapabilityRevocation`, `InvariantDB.Domains.Auth.Example.token_nonvacuous`, `InvariantDB.Domains.Auth.Example.token_rejects_reissue`, `InvariantDB.Domains.Auth.Example.token_revocation`, `InvariantDB.Domains.Auth.Example.token_revocation_permanent` |
| `consensus.kondo_regular_invariants` | Kondo Regular Invariants (Message / Monotonicity / Ownership) | `consensus` | 0 | `InvariantDB.Domains.Consensus.Example.lock_epoch_monotonic`, `InvariantDB.Domains.Consensus.Example.lock_message_invariant`, `InvariantDB.Domains.Consensus.Example.lock_nonvacuous`, `InvariantDB.Domains.Consensus.Example.lock_ownership`, `InvariantDB.Domains.Consensus.MessageInvariant`, `InvariantDB.Domains.Consensus.MonotonicityInvariant`, `InvariantDB.Domains.Consensus.OwnershipInvariant` |
| `storage.secondary_index_referential` | Secondary-Index Referential Integrity | `storage` | 46 | `InvariantDB.Domains.Storage.CacheCoherenceSpec`, `InvariantDB.Domains.Storage.Example.cache_coherent`, `InvariantDB.Domains.Storage.Example.cache_nonvacuous`, `InvariantDB.Domains.Storage.Example.cache_rejects_dirty_evict`, `InvariantDB.Domains.Storage.Example.cache_write_flush_reachable`, `InvariantDB.Domains.Storage.Example.indexed_store_referential`, `InvariantDB.Domains.Storage.Example.indexed_store_secondary_index`, `InvariantDB.Domains.Storage.Example.store_nonvacuous`, `InvariantDB.Domains.Storage.SecondaryIndexSpec` |
