# Domain: Workflows & State Machines (`workflow`)

- **Primary Lean 4 Module**: `InvariantDB.Domains.Workflow`
- **Canonical Invariants**: 2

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

## Legal Transitions & Absorbing Terminal States (`workflow.terminal_and_legal_transitions`)

- **Structural Pattern**: [`Monotonic`](../patterns/monotonic.md)
- **Empirical Predicate Support**: 109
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

- **Certora** (`formal_spec`, `MIT`): `rule initializeEffects() {` — [source](https://github.com/OpenZeppelin/openzeppelin-contracts/blob/c00c43cc5acdfaff1c65428f7bf63e0e0c6315cf/fv/specs/Initializable.spec#L133)
- **Certora** (`formal_spec`, `MIT`): `rule reinitializeEffects() {` — [source](https://github.com/OpenZeppelin/openzeppelin-contracts/blob/c00c43cc5acdfaff1c65428f7bf63e0e0c6315cf/fv/specs/Initializable.spec#L150)
- **Certora** (`formal_spec`, `UNKNOWN`): `rule satisfyWithManyOps(){` — [source](https://github.com/Certora/Examples/blob/6348aa1c33585bf08bdb3b49bdb781f165335095/DEFI/ERC20/certora/specs/ERC20Fixed.spec#L138)

