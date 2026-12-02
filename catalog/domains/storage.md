# Domain: Caches, Storage & Serialization (`storage`)

- **Primary Lean 4 Module**: `InvariantDB.Domains.Storage`
- **Canonical Invariants**: 3

## Idempotent Retry Handling (`core.idempotent_action`)

- **Structural Pattern**: [`Idempotent`](../patterns/idempotent.md)
- **Empirical Predicate Support**: 0
- **Summary**: Repeating an action or webhook retry produces no further state change.
- **Formal Sketch**: `Idempotent ts action`
- **Verified Lean 4 Symbols**: `InvariantDB.Domains.Workflow.Example.order_pay_idempotent`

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
- **Empirical Predicate Support**: 221
- **Summary**: Serialization round-trips losslessly while append-only WAL logs never shrink.
- **Formal Sketch**: `CodecSpec encode decode`
- **Verified Lean 4 Symbols**: `InvariantDB.Domains.Storage.CodecSpec`, `InvariantDB.Domains.Storage.Example.frame_codec_roundtrip`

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
- bijective field tags
- versioned framing header
- append-only log length monotonicity

### Empirical GitHub Evidence

- **Rust** (`runtime_guard`, `Apache-2.0`): `fields.len(), resolved_fields.len()` — [source](https://github.com/FuelLabs/sway/blob/2ce2b31118efa701fb21c1c2e2a4ad9f32ba5e9c/sway-core/src/abi_generation/abi_str.rs#L44)
- **Rust** (`runtime_guard`, `Apache-2.0`): `fields.len(), resolved_fields.len()` — [source](https://github.com/FuelLabs/sway/blob/2ce2b31118efa701fb21c1c2e2a4ad9f32ba5e9c/sway-core/src/abi_generation/evm_abi.rs#L42)
- **Rust** (`runtime_guard`, `Apache-2.0`): `element_types.len() == contents.len()` — [source](https://github.com/FuelLabs/sway/blob/2ce2b31118efa701fb21c1c2e2a4ad9f32ba5e9c/sway-core/src/ir_generation/const_eval.rs#L744)

## Secondary-Index Referential Integrity (`storage.secondary_index_referential`)

- **Structural Pattern**: [`Referential`](../patterns/referential.md)
- **Empirical Predicate Support**: 317
- **Summary**: Every secondary-index entry references an existing primary record and clean caches match backing storage.
- **Formal Sketch**: `IsInvariant ts (SecondaryIndexSpec indexedKeys primaryKeys)`
- **Verified Lean 4 Symbols**: `InvariantDB.Domains.Storage.Example.indexed_store_referential`, `InvariantDB.Domains.Storage.SecondaryIndexSpec`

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

### Empirical GitHub Evidence

- **SQL** (`sql_constraint`, `Apache-2.0`): `FOREIGN KEY (client_id, nid) REFERENCES hydra_client (id` — [source](https://github.com/ory/hydra/blob/4174065ffb052799890f7480f5360a877a67ffc1/internal/testhelpers/sql_schemas/sqlite3_dump.sql#L142)
- **SQL** (`sql_constraint`, `Apache-2.0`): `FOREIGN KEY (client_id, nid) REFERENCES hydra_client (id` — [source](https://github.com/ory/hydra/blob/4174065ffb052799890f7480f5360a877a67ffc1/internal/testhelpers/sql_schemas/sqlite3_dump.sql#L246)
- **SQL** (`sql_constraint`, `Apache-2.0`): `FOREIGN KEY (client_id, nid) REFERENCES public.hydra_client(id` — [source](https://github.com/ory/hydra/blob/4174065ffb052799890f7480f5360a877a67ffc1/internal/testhelpers/sql_schemas/cockroach_dump.sql#L348)

