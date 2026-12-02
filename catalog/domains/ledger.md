# Domain: Financial Ledgers & Accounting (`ledger`)

- **Primary Lean 4 Module**: `InvariantDB.Domains.Ledger`
- **Canonical Invariants**: 7

## Footprint Frame Isolation (`core.frame_isolation`)

- **Structural Pattern**: [`Frame`](../patterns/frame.md)
- **Empirical Predicate Support**: 137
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

### Empirical GitHub Evidence

- **Dafny** (`formal_spec`, `UNKNOWN`): `requires goodPreAndLegalChanges(running) ensures inv2() && inv() {` — [source](https://github.com/dafny-lang/dafny/blob/79e2ec8658bd340c742f434d93af1a19de58317b/Source/IntegrationTests/TestFiles/LitTests/LitTest/concurrency/12-MutexLifetime-short.dfy#L702)
- **Dafny** (`formal_spec`, `UNKNOWN`): `requires goodPreAndLegalChanges(running) ensures inv2() && inv() {}` — [source](https://github.com/dafny-lang/dafny/blob/79e2ec8658bd340c742f434d93af1a19de58317b/Source/IntegrationTests/TestFiles/LitTests/LitTest/concurrency/08-CounterNoTermination.dfy#L471)
- **Dafny** (`formal_spec`, `UNKNOWN`): `requires goodPreAndLegalChanges(running) ensures inv2() && inv() {}` — [source](https://github.com/dafny-lang/dafny/blob/79e2ec8658bd340c742f434d93af1a19de58317b/Source/IntegrationTests/TestFiles/LitTests/LitTest/concurrency/07-CounterThreadOwnership.dfy#L693)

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

## Slippage Min-Output & Feature Rollout Bounds (`discovered.slippage_and_rollout_bounds`)

- **Structural Pattern**: [`Bounded`](../patterns/bounded.md)
- **Empirical Predicate Support**: 55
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

- **Solidity** (`runtime_guard`, `UNKNOWN`): `reserve0 * _amount1 == reserve1 * _amount0, <STR>` — [source](https://github.com/Certora/Examples/blob/6348aa1c33585bf08bdb3b49bdb781f165335095/CVLByExample/Summarization/GhostSummary/SqrRoot/contracts/SqrRoot.sol#L88)
- **Solidity** (`runtime_guard`, `MIT`): `!blocked[dst], "blocked"` — [source](https://github.com/Vectorized/solady/blob/ca783f241435e5c4662b0175a1fae58f8cf7e3c5/ext/wake/weird/BlockList.sol#L26)
- **Solidity** (`runtime_guard`, `UNKNOWN`): `c >= a, <STR>` — [source](https://github.com/Certora/Examples/blob/6348aa1c33585bf08bdb3b49bdb781f165335095/DEFI/LiquidityPool/certora/helpers/tokens/SushiToken.sol#L144)

## Conserved Total Supply (`ledger.conserved_total_supply`)

- **Structural Pattern**: [`Conserved`](../patterns/conserved.md)
- **Empirical Predicate Support**: 209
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

- **Solidity** (`property_test`, `MIT`): `function invariant_holderCustody() public view {` — [source](https://github.com/OpenZeppelin/openzeppelin-contracts/blob/c00c43cc5acdfaff1c65428f7bf63e0e0c6315cf/test/token/ERC20/extensions/ERC7540.t.sol#L536)
- **Solidity** (`property_test`, `MIT`): `function invariant_holderCustody() public view {` — [source](https://github.com/OpenZeppelin/openzeppelin-contracts/blob/c00c43cc5acdfaff1c65428f7bf63e0e0c6315cf/test/token/ERC20/extensions/ERC7540.t.sol#L678)
- **Solidity** (`property_test`, `MIT`): `function invariant_queueLimit() public view {` — [source](https://github.com/OpenZeppelin/openzeppelin-contracts/blob/c00c43cc5acdfaff1c65428f7bf63e0e0c6315cf/test/token/ERC20/extensions/ERC7540.t.sol#L613)

## Fee Pool & Net Issuance Accounting (`ledger.fee_and_issuance_accounting`)

- **Structural Pattern**: [`Conserved`](../patterns/conserved.md)
- **Empirical Predicate Support**: 213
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

### Empirical GitHub Evidence

- **Certora** (`formal_spec`, `UNKNOWN`): `rule setLtvIntegrity(uint256 ltv) {` — [source](https://github.com/aave/aave-v3-core/blob/782f51917056a53a2c228701058a6c3fb233684a/certora/specs/ReserveConfiguration.spec#L61)
- **Certora** (`formal_spec`, `UNKNOWN`): `rule setLiquidationBonusIntegrity(uint256 bonus) {` — [source](https://github.com/aave/aave-v3-core/blob/782f51917056a53a2c228701058a6c3fb233684a/certora/specs/ReserveConfiguration.spec#L73)
- **Certora** (`formal_spec`, `UNKNOWN`): `rule setDebtCeilingIntegrity(uint256 ceiling) {` — [source](https://github.com/aave/aave-v3-core/blob/782f51917056a53a2c228701058a6c3fb233684a/certora/specs/ReserveConfiguration.spec#L145)

## Non-Negative Account Balances (`ledger.non_negative_balances`)

- **Structural Pattern**: [`NonNegative`](../patterns/nonnegative.md)
- **Empirical Predicate Support**: 31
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

- **Certora** (`formal_spec`, `UNKNOWN`): `invariant alwaysPositive(address a)` — [source](https://github.com/Certora/Examples/blob/6348aa1c33585bf08bdb3b49bdb781f165335095/CVLByExample/Invariant/RequireInvariant/DataInvariant.spec#L12)
- **Certora** (`formal_spec`, `MIT`): `invariant zeroAddressHasNoApprovedOperator(address a)` — [source](https://github.com/OpenZeppelin/openzeppelin-contracts/blob/c00c43cc5acdfaff1c65428f7bf63e0e0c6315cf/fv/specs/ERC721.spec#L244)
- **Certora** (`formal_spec`, `UNKNOWN`): `invariant allowanceOfPoolAlwaysZero(address a)` — [source](https://github.com/Certora/Examples/blob/6348aa1c33585bf08bdb3b49bdb781f165335095/DEFI/ConstantProductPool/certora/spec/ConstantProductPool.spec#L144)

## Pending Holds Within Balance (`ledger.pending_holds_bounded`)

- **Structural Pattern**: [`Bounded`](../patterns/bounded.md)
- **Empirical Predicate Support**: 57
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

- **TypeScript** (`runtime_guard`, `Apache-2.0`): `accounts_2[1].credits_pending, 0n` — [source](https://github.com/tigerbeetle/tigerbeetle/blob/95e8ea13890517c59d61bac3d621cc304bc8582d/src/clients/node/src/conformance_test.ts#L5850)
- **TypeScript** (`runtime_guard`, `Apache-2.0`): `accounts_5[1].credits_pending, 0n` — [source](https://github.com/tigerbeetle/tigerbeetle/blob/95e8ea13890517c59d61bac3d621cc304bc8582d/src/clients/node/src/conformance_test.ts#L5961)
- **TypeScript** (`runtime_guard`, `Apache-2.0`): `accounts_3[0].credits_pending, 0n` — [source](https://github.com/tigerbeetle/tigerbeetle/blob/95e8ea13890517c59d61bac3d621cc304bc8582d/src/clients/node/src/conformance_test.ts#L5885)

