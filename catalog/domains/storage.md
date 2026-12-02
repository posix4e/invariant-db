# Domain: Caches, Storage & Serialization (`storage`)

- **Primary Lean 4 Module**: `InvariantDB.Domains.Storage`
- **Canonical Invariants**: 3

## Idempotent Retry Handling (`core.idempotent_action`)

- **Structural Pattern**: [`Idempotent`](../patterns/idempotent.md)
- **Empirical Predicate Support**: 76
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

### Empirical GitHub Evidence

- **TypeScript** (`runtime_guard`, `Apache-2.0`): `results[1].status, CreateAccountStatus.created` — [source](https://github.com/tigerbeetle/tigerbeetle/blob/95e8ea13890517c59d61bac3d621cc304bc8582d/src/clients/node/src/conformance_test.ts#L6134)
- **TypeScript** (`runtime_guard`, `Apache-2.0`): `results[2].status, CreateAccountStatus.created` — [source](https://github.com/tigerbeetle/tigerbeetle/blob/95e8ea13890517c59d61bac3d621cc304bc8582d/src/clients/node/src/conformance_test.ts#L265)
- **TypeScript** (`runtime_guard`, `Apache-2.0`): `results[0].status, CreateAccountStatus.created` — [source](https://github.com/tigerbeetle/tigerbeetle/blob/95e8ea13890517c59d61bac3d621cc304bc8582d/src/clients/node/src/conformance_test.ts#L232)

## Codec Round-Trip & Append-Only Log Monotonicity (`storage.codec_roundtrip_and_wal`)

- **Structural Pattern**: [`RoundTrip`](../patterns/roundtrip.md)
- **Empirical Predicate Support**: 115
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

- **Lean** (`formal_spec`, `Apache-2.0`): `theorem liftOfRightInverse_comp (hf : Function.RightInverse f_inv f)` — [source](https://github.com/leanprover-community/mathlib4/blob/4f828cb8651766eb161501a0d13f82583e344d3e/Mathlib/Algebra/Group/Subgroup/Basic.lean#L972)
- **Lean** (`formal_spec`, `Apache-2.0`): `theorem eq_liftOfRightInverse (hf : Function.RightInverse f_inv f) (g : G₁ →* G₃)` — [source](https://github.com/leanprover-community/mathlib4/blob/4f828cb8651766eb161501a0d13f82583e344d3e/Mathlib/Algebra/Group/Subgroup/Basic.lean#L977)
- **Lean** (`formal_spec`, `Apache-2.0`): `theorem leftInverse_mul_right_inv_mul (c : G) :` — [source](https://github.com/leanprover-community/mathlib4/blob/4f828cb8651766eb161501a0d13f82583e344d3e/Mathlib/Algebra/Group/Basic.lean#L788)

## Secondary-Index Referential Integrity (`storage.secondary_index_referential`)

- **Structural Pattern**: [`Referential`](../patterns/referential.md)
- **Empirical Predicate Support**: 246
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

