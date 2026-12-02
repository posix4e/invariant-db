# Domain: Workflows & State Machines (`workflow`)

- **Primary Lean 4 Module**: `InvariantDB.Domains.Workflow`
- **Canonical Invariants**: 2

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

## Legal Transitions & Absorbing Terminal States (`workflow.terminal_and_legal_transitions`)

- **Structural Pattern**: [`Monotonic`](../patterns/monotonic.md)
- **Empirical Predicate Support**: 116
- **Summary**: Workflows advance monotonically along legal state edges and never exit terminal states.
- **Formal Sketch**: `TerminalAbsorbing ts stage terminal ∧ MonotonicProgress ts rank`
- **Verified Lean 4 Symbols**: `InvariantDB.Domains.Workflow.Example.order_monotonic_progress`, `InvariantDB.Domains.Workflow.Example.order_terminal_absorbing`, `InvariantDB.Domains.Workflow.WorkflowSpec`

### When to Use (Trigger Signals)
- [ ] `status`
- [ ] `stage`
- [ ] `workflow`
- [ ] `order`
- [ ] `shipped`
- [ ] `cancelled`
- [ ] `terminal`
- [ ] `transition`

### Common Exceptions
- explicit compensating rollback workflow

### Inductive Helpers
- reject transitions out of terminal stages
- rank function strictly non-decreasing on legal edges

### Empirical GitHub Evidence

- **Rust** (`runtime_guard`, `Apache-2.0`): `cose_sign1(&sign1).unwrap(), &sign1` — [source](https://github.com/microsoft/CCF/blob/471067df97ef722bff00eceb8363ff3992d545ac/3rdparty/internal/tee-attestation-verification/cose/src/cose.rs#L341)
- **Rust** (`runtime_guard`, `Apache-2.0`): `cose_sign1(&tagged).unwrap(), &sign1` — [source](https://github.com/microsoft/CCF/blob/471067df97ef722bff00eceb8363ff3992d545ac/3rdparty/internal/tee-attestation-verification/cose/src/cose.rs#L342)
- **Rust** (`runtime_guard`, `Apache-2.0`): `Generation::from_cpuid(cpuid).unwrap(), *model` — [source](https://github.com/microsoft/CCF/blob/471067df97ef722bff00eceb8363ff3992d545ac/3rdparty/internal/tee-attestation-verification/attestation/src/snp/model.rs#L180)

