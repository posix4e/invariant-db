# Domain: Financial Ledgers & Accounting (`ledger`)

- **Primary Lean 4 Module**: `InvariantDB.Domains.Ledger`
- **Canonical Invariants**: 7

## Footprint Frame Isolation (`core.frame_isolation`)

- **Structural Pattern**: [`Frame`](../patterns/frame.md)
- **Empirical Predicate Support**: 0
- **Summary**: Transitions only mutate keys inside the action's declared touched footprint.
- **Formal Sketch**: `Frame ts touched proj`
- **Verified Lean 4 Symbols**: `InvariantDB.Core.Patterns.Frame`

### When to Use (Trigger Signals)
- [ ] `touched`
- [ ] `frame`
- [ ] `partition`
- [ ] `isolated`
- [ ] `update`

### Common Exceptions
- global epoch sweeps or administrative bulk updates explicitly in touched a

### Inductive Helpers
- explicit touched footprint per action
- case split on k in touched a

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

## Slippage Min-Output & Feature Rollout Bounds (`discovered.slippage_and_rollout_bounds`)

- **Structural Pattern**: [`Bounded`](../patterns/bounded.md)
- **Empirical Predicate Support**: 360
- **Summary**: Pricing swaps enforce caller min-output slippage bounds and feature flags clamp rollout percentages within [0, 100].
- **Formal Sketch**: `SlippageGuard ts minRequired actualOut ∧ RolloutPercentBounded rolloutPct`
- **Verified Lean 4 Symbols**: `InvariantDB.Domains.Discovered.RolloutPercentBounded`, `InvariantDB.Domains.Discovered.SlippageGuard`

### When to Use (Trigger Signals)
- [ ] `slippage`
- [ ] `min_out`
- [ ] `actual_out`
- [ ] `price`
- [ ] `oracle`
- [ ] `rollout`
- [ ] `feature`
- [ ] `flag`

### Common Exceptions
- zero-slippage internal rebalancing pools

### Inductive Helpers
- require minOut <= actualOut before swap commit
- bound rolloutPct <= 100

### Empirical GitHub Evidence

- **TypeScript** (`runtime_guard`, `Apache-2.0`): `transfers[0].amount, 10n` — [source](https://github.com/tigerbeetle/tigerbeetle/blob/95e8ea13890517c59d61bac3d621cc304bc8582d/src/clients/node/src/conformance_test.ts#L5215)
- **TypeScript** (`runtime_guard`, `Apache-2.0`): `transfers[0].amount, 10n` — [source](https://github.com/tigerbeetle/tigerbeetle/blob/95e8ea13890517c59d61bac3d621cc304bc8582d/src/clients/node/src/conformance_test.ts#L5374)
- **TypeScript** (`runtime_guard`, `Apache-2.0`): `transfers[1].amount, 10n` — [source](https://github.com/tigerbeetle/tigerbeetle/blob/95e8ea13890517c59d61bac3d621cc304bc8582d/src/clients/node/src/conformance_test.ts#L2316)

## Conserved Total Supply (`ledger.conserved_total_supply`)

- **Structural Pattern**: [`Conserved`](../patterns/conserved.md)
- **Empirical Predicate Support**: 70
- **Summary**: Sum of all account balances remains invariant across closed-ledger transitions.
- **Formal Sketch**: `Conserved ts (fun s => totalSupply (balances s))`
- **Verified Lean 4 Symbols**: `InvariantDB.Domains.Ledger.ClosedLedgerSpec`, `InvariantDB.Domains.Ledger.ClosedLedgerSpec.zero_net_supply`, `InvariantDB.Domains.Ledger.Example.double_entry_conserved`

### When to Use (Trigger Signals)
- [ ] `transfers`
- [ ] `double-entry postings`
- [ ] `balance`
- [ ] `ledger`
- [ ] `amount`
- [ ] `supply`

### Common Exceptions
- mint/burn accounts in exempt set
- fee rounding dust in multi-currency splits

### Inductive Helpers
- Finsupp sum decomposition
- Frame isolation over untouched accounts
- NonNegative balance guards on debits

### Empirical GitHub Evidence

- **Certora** (`formal_spec`, `MIT`): `rule callOpcodeRule(env e, method f, calldataarg args)` — [source](https://github.com/OpenZeppelin/openzeppelin-contracts/blob/c00c43cc5acdfaff1c65428f7bf63e0e0c6315cf/fv/specs/Account.spec#L342)
- **Certora** (`formal_spec`, `MIT`): `rule noDefaultAdminChange(env e, method f, calldataarg args) {` — [source](https://github.com/OpenZeppelin/openzeppelin-contracts/blob/c00c43cc5acdfaff1c65428f7bf63e0e0c6315cf/fv/specs/AccessControlDefaultAdminRules.spec#L185)
- **Certora** (`formal_spec`, `MIT`): `rule noDefaultAdminDelayChange(env e, method f, calldataarg args) {` — [source](https://github.com/OpenZeppelin/openzeppelin-contracts/blob/c00c43cc5acdfaff1c65428f7bf63e0e0c6315cf/fv/specs/AccessControlDefaultAdminRules.spec#L227)

## Fee Pool & Net Issuance Accounting (`ledger.fee_and_issuance_accounting`)

- **Structural Pattern**: [`Conserved`](../patterns/conserved.md)
- **Empirical Predicate Support**: 0
- **Summary**: Open ledgers and fee-splitting ledgers conserve user balances plus fee pools or match tracked net issuance.
- **Formal Sketch**: `OpenLedgerSpec / FeeLedgerSpec`
- **Verified Lean 4 Symbols**: `InvariantDB.Domains.Ledger.FeeLedgerSpec`, `InvariantDB.Domains.Ledger.OpenLedgerSpec`

### When to Use (Trigger Signals)
- [ ] `mint`
- [ ] `burn`
- [ ] `fee`
- [ ] `clearing`
- [ ] `issuance`
- [ ] `total_supply`
- [ ] `pool`

### Common Exceptions
- minting or burning in OpenLedgerSpec with explicit netIssued tracking

### Inductive Helpers
- include feePool in conserved total
- track netIssued delta on mint/burn

## Non-Negative Account Balances (`ledger.non_negative_balances`)

- **Structural Pattern**: [`NonNegative`](../patterns/nonnegative.md)
- **Empirical Predicate Support**: 540
- **Summary**: All non-exempt accounts maintain non-negative balances across transitions.
- **Formal Sketch**: `IsInvariant ts (NonNegative exempt (fun s a => balances s a))`
- **Verified Lean 4 Symbols**: `InvariantDB.Core.Patterns.NonNegative`

### When to Use (Trigger Signals)
- [ ] `debit`
- [ ] `withdraw`
- [ ] `transfer`
- [ ] `balance`
- [ ] `available`
- [ ] `overdraft`

### Common Exceptions
- system treasury, mint, or overdraft accounts listed in exempt set

### Inductive Helpers
- precondition amount <= balance[from]
- Frame isolation on untouched accounts

### Empirical GitHub Evidence

- **TypeScript** (`runtime_guard`, `Apache-2.0`): `balances.length, 0` — [source](https://github.com/tigerbeetle/tigerbeetle/blob/95e8ea13890517c59d61bac3d621cc304bc8582d/src/clients/node/src/conformance_test.ts#L4173)
- **TypeScript** (`runtime_guard`, `Apache-2.0`): `balances.length, 0` — [source](https://github.com/tigerbeetle/tigerbeetle/blob/95e8ea13890517c59d61bac3d621cc304bc8582d/src/clients/node/src/conformance_test.ts#L4127)
- **TypeScript** (`runtime_guard`, `Apache-2.0`): `balances.length, 4` — [source](https://github.com/tigerbeetle/tigerbeetle/blob/95e8ea13890517c59d61bac3d621cc304bc8582d/src/clients/node/src/conformance_test.ts#L3655)

## Pending Holds Within Balance (`ledger.pending_holds_bounded`)

- **Structural Pattern**: [`Bounded`](../patterns/bounded.md)
- **Empirical Predicate Support**: 516
- **Summary**: Reserved pending holds never exceed the account's posted balance.
- **Formal Sketch**: `IsInvariant ts (HoldLedgerInvariant balance reserved)`
- **Verified Lean 4 Symbols**: `InvariantDB.Domains.Ledger.Example.double_entry_hold_bound`, `InvariantDB.Domains.Ledger.HoldLedgerInvariant`

### When to Use (Trigger Signals)
- [ ] `hold`
- [ ] `reserved`
- [ ] `escrow`
- [ ] `pending`
- [ ] `available_balance`
- [ ] `ledger`

### Common Exceptions
- explicit hold release or expiry paths

### Inductive Helpers
- guard amount + hold <= balance on transfer
- guard hold + amount <= balance on hold placement

### Empirical GitHub Evidence

- **Rust** (`runtime_guard`, `Apache-2.0`): `forks.len(), 3` — [source](https://github.com/paradigmxyz/reth/blob/be1e82868e541e41e1ad7f296ad244559c7744dc/crates/ethereum/hardforks/src/hardforks/mod.rs#L299)
- **Rust** (`runtime_guard`, `Apache-2.0`): `forks.len(), 4` — [source](https://github.com/paradigmxyz/reth/blob/be1e82868e541e41e1ad7f296ad244559c7744dc/crates/ethereum/hardforks/src/hardforks/mod.rs#L233)
- **Rust** (`runtime_guard`, `Apache-2.0`): `neighbors.len() <= 1` — [source](https://github.com/FuelLabs/sway/blob/2ce2b31118efa701fb21c1c2e2a4ad9f32ba5e9c/sway-core/src/control_flow_analysis/analyze_return_paths.rs#L99)

