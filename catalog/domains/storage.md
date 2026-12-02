# Domain: Caches, Storage & Serialization (`storage`)

- **Primary Lean 4 Module**: `InvariantDB.Domains.Storage`
- **Canonical Invariants**: 3

## Idempotent Retry Handling (`core.idempotent_action`)

- **Structural Pattern**: [`Idempotent`](../patterns/idempotent.md)
- **Empirical Predicate Support**: 0
- **Summary**: Repeating an action or webhook retry produces no further state change.
- **Formal Sketch**: `∀ a, Idempotent (Example.orderSystem).toTransitionSystem a`
- **Verified Lean 4 Symbols**: `InvariantDB.Core.Patterns.Idempotent`, `InvariantDB.Domains.Ledger.Example.double_entry_idempotent_tx`, `InvariantDB.Domains.Ledger.Example.double_entry_transfer_idempotent`, `InvariantDB.Domains.Ledger.IdempotentTxSpec`, `InvariantDB.Domains.Workflow.Example.order_all_idempotent`, `InvariantDB.Domains.Workflow.Example.order_pay_idempotent`

### When to Use (Trigger Signals)
- [ ] `idempotency`
- [ ] `retry`
- [ ] `webhook`
- [ ] `dedup`
- [ ] `tx_id`
- [ ] `request_id`

### Common Exceptions
- non-idempotent external side effects without deduplication key

### Inductive Helpers
- deduplication set of processed keys
- no-op on already-applied key

## Codec Round-Trip & Append-Only Log Monotonicity (`storage.codec_roundtrip_and_wal`)

- **Structural Pattern**: [`RoundTrip`](../patterns/roundtrip.md)
- **Empirical Predicate Support**: 0
- **Summary**: Serialization round-trips losslessly through a decoder that rejects malformed input, and an append-only WAL only grows: each step keeps the old log as a prefix.
- **Formal Sketch**: `CodecSpec Example.encodeFrame Example.decodeFrame ∧ AppendOnlyLogSpec (Example.walSystem).toTransitionSystem (fun s => s.entries)`
- **Verified Lean 4 Symbols**: `InvariantDB.Domains.Storage.AppendOnlyLogSpec`, `InvariantDB.Domains.Storage.AppendOnlyLogSpec.length_monotonic`, `InvariantDB.Domains.Storage.CodecSpec`, `InvariantDB.Domains.Storage.Example.frame_codec_roundtrip`, `InvariantDB.Domains.Storage.Example.frame_decode_canonical`, `InvariantDB.Domains.Storage.Example.frame_decode_rejects_malformed`, `InvariantDB.Domains.Storage.Example.frame_encode_injective`, `InvariantDB.Domains.Storage.Example.wal_append_only`, `InvariantDB.Domains.Storage.Example.wal_length_monotonic`, `InvariantDB.Domains.Storage.Example.wal_nonvacuous`

### When to Use (Trigger Signals)
- [ ] `encode`
- [ ] `decode`
- [ ] `serialize`
- [ ] `deserialize`
- [ ] `codec`
- [ ] `wal`
- [ ] `append`
- [ ] `roundtrip`

### Common Exceptions
- lossy canonicalization or deprecated wire versions

### Inductive Helpers
- magic-number and length-prefix checks in the decoder
- versioned framing header
- old log is a prefix of the new log, hence log length monotonicity

## Secondary-Index Referential Integrity (`storage.secondary_index_referential`)

- **Structural Pattern**: [`Referential`](../patterns/referential.md)
- **Empirical Predicate Support**: 46
- **Summary**: Every secondary-index entry references an existing primary record and clean caches match backing storage.
- **Formal Sketch**: `IsInvariant (Example.storeSystem).toTransitionSystem (SecondaryIndexSpec Example.storeIndexedKeys Example.storePrimaryKeys) ∧ IsInvariant (Example.cacheSystem).toTransitionSystem (CacheCoherenceSpec (fun s => s.cache) (fun s => s.backing) (fun s => {k | s.dirty k = true}))`
- **Verified Lean 4 Symbols**: `InvariantDB.Domains.Storage.CacheCoherenceSpec`, `InvariantDB.Domains.Storage.Example.cache_coherent`, `InvariantDB.Domains.Storage.Example.cache_nonvacuous`, `InvariantDB.Domains.Storage.Example.cache_rejects_dirty_evict`, `InvariantDB.Domains.Storage.Example.cache_write_flush_reachable`, `InvariantDB.Domains.Storage.Example.indexed_store_referential`, `InvariantDB.Domains.Storage.Example.indexed_store_secondary_index`, `InvariantDB.Domains.Storage.Example.store_nonvacuous`, `InvariantDB.Domains.Storage.SecondaryIndexSpec`

### When to Use (Trigger Signals)
- [ ] `index`
- [ ] `secondary`
- [ ] `primary`
- [ ] `foreign`
- [ ] `cache`
- [ ] `dirty`
- [ ] `backing`
- [ ] `delete`

### Common Exceptions
- asynchronous eventual-consistency index rebuilds

### Inductive Helpers
- delete removes secondary index entries pointing to k
- put updates primary and secondary atomically
- flush writes the cached value back before clearing the dirty flag
- evict is rejected for dirty keys

### Empirical GitHub Evidence

- **SQL** (`sql_constraint`, `Apache-2.0`): `FOREIGN KEY (challenge_id) REFERENCES hydra_oauth2_flow(consent_challenge_id) ON DELETE CASCADE` — [source](https://github.com/ory/hydra/blob/4174065ffb052799890f7480f5360a877a67ffc1/persistence/sql/migrations/20211019000001000002_merge_authentication_request_tables.postgres.up.sql#L17)
- **SQL** (`sql_constraint`, `Apache-2.0`): `FOREIGN KEY (challenge_id) REFERENCES hydra_oauth2_flow (consent_challenge_id) ON DELETE CASCADE` — [source](https://github.com/ory/hydra/blob/4174065ffb052799890f7480f5360a877a67ffc1/persistence/sql/migrations/20241609000001000000_device_flow.autocommit.up.sql#L23)
- **SQL** (`sql_constraint`, `Apache-2.0`): `FOREIGN KEY ('login_session_id') REFERENCES 'hydra_oauth2_authentication_session' ('id') ON DELETE CASCADE` — [source](https://github.com/ory/hydra/blob/4174065ffb052799890f7480f5360a877a67ffc1/persistence/sql/migrations/20211019000001000000_merge_authentication_request_tables.mysql.up.sql#L52)

