# Domain: Financial Ledgers & Accounting (`ledger`)

- **Primary Lean 4 Module**: `InvariantDB.Domains.Ledger`
- **Canonical Invariants**: 7

## Footprint Frame Isolation (`core.frame_isolation`)

- **Structural Pattern**: [`Frame`](../patterns/frame.md)
- **Empirical Predicate Support**: 70
- **Summary**: Transitions only mutate keys inside the action's declared touched footprint.
- **Formal Sketch**: `Frame (Example.leaseSystem).toTransitionSystem Example.leaseTouched Example.leaseHolders`
- **Verified Lean 4 Symbols**: `InvariantDB.Core.Patterns.Example.lease_frame`, `InvariantDB.Core.Patterns.Frame`, `InvariantDB.Core.Patterns.NonNegative.isInductive_of_frame`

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

- **Certora** (`formal_spec`, `MIT`): `rule burn: assert balanceOf(other) != otherBalanceBefore => other == from` — [source](https://github.com/OpenZeppelin/openzeppelin-contracts/blob/c00c43cc5acdfaff1c65428f7bf63e0e0c6315cf/fv/specs/ERC20.spec#L192)
- **Certora** (`formal_spec`, `MIT`): `rule depositFor: assert balanceOf(other) != otherBalanceBefore => other == receiver` — [source](https://github.com/OpenZeppelin/openzeppelin-contracts/blob/c00c43cc5acdfaff1c65428f7bf63e0e0c6315cf/fv/specs/ERC20Wrapper.spec#L140)
- **Certora** (`formal_spec`, `MIT`): `rule recover: assert balanceOf(other) != otherBalanceBefore => other == receiver` — [source](https://github.com/OpenZeppelin/openzeppelin-contracts/blob/c00c43cc5acdfaff1c65428f7bf63e0e0c6315cf/fv/specs/ERC20Wrapper.spec#L235)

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

## Slippage Min-Output & Feature Rollout Bounds (`discovered.slippage_and_rollout_bounds`)

- **Structural Pattern**: [`Bounded`](../patterns/bounded.md)
- **Empirical Predicate Support**: 0
- **Summary**: A swap is accepted only if the output actually paid to the trader, computed from pool state, meets the caller's minimum, and feature-flag rollout percentages stay within [0, 100].
- **Formal Sketch**: `(∀ x y, SlippageGuard (Example.poolSystem x y).toTransitionSystem Example.poolMinOut Example.poolRealisedOut) ∧ IsInvariant (Example.rolloutSystem).toTransitionSystem (RolloutPercentBounded (fun s => s.pct))`
- **Verified Lean 4 Symbols**: `InvariantDB.Domains.Discovered.Example.pool_nonvacuous`, `InvariantDB.Domains.Discovered.Example.pool_payout_backed`, `InvariantDB.Domains.Discovered.Example.pool_rejects_slippage`, `InvariantDB.Domains.Discovered.Example.pool_slippage_guard`, `InvariantDB.Domains.Discovered.Example.rollout_bounded`, `InvariantDB.Domains.Discovered.Example.rollout_nonvacuous`, `InvariantDB.Domains.Discovered.Example.zero_payout_violates_guard`, `InvariantDB.Domains.Discovered.RolloutPercentBounded`, `InvariantDB.Domains.Discovered.SlippageGuard`, `InvariantDB.Domains.Discovered.SlippageGuard.balance_increase`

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
- compute the output from pool state and require minOut <= quote before swap commit
- reject explicit rollout percentages above 100 and clamp ramps with min(100, pct + step)

## Conserved Total Supply (`ledger.conserved_total_supply`)

- **Structural Pattern**: [`Conserved`](../patterns/conserved.md)
- **Empirical Predicate Support**: 0
- **Summary**: Sum of all account balances remains invariant across closed-ledger transitions.
- **Formal Sketch**: `(∀ a b, Conserved (Example.doubleEntrySystem a b).toTransitionSystem (fun s => totalSupply (Example.ledgerBalances s))) ∧ Conserved Example.signedLedger (fun s => totalSupply s)`
- **Verified Lean 4 Symbols**: `InvariantDB.Domains.Ledger.ClosedLedgerSpec`, `InvariantDB.Domains.Ledger.ClosedLedgerSpec.zero_net_supply`, `InvariantDB.Domains.Ledger.Example.doubleEntrySpec`, `InvariantDB.Domains.Ledger.Example.double_entry_conserved`, `InvariantDB.Domains.Ledger.Example.double_entry_nonvacuous`, `InvariantDB.Domains.Ledger.Example.double_entry_supply_conserved`, `InvariantDB.Domains.Ledger.Example.double_entry_total_supply`, `InvariantDB.Domains.Ledger.Example.signedLedgerSpec`, `InvariantDB.Domains.Ledger.Example.signed_ledger_conserved`, `InvariantDB.Domains.Ledger.Example.signed_ledger_zero_supply`, `InvariantDB.Domains.Ledger.totalSupply`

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
- Finsupp sum decomposition (totalSupply_add, totalSupply_sub, totalSupply_single)
- Frame isolation over untouched accounts
- NonNegative balance guards on debits

## Fee Pool & Net Issuance Accounting (`ledger.fee_and_issuance_accounting`)

- **Structural Pattern**: [`Conserved`](../patterns/conserved.md)
- **Empirical Predicate Support**: 0
- **Summary**: An open ledger's total supply always equals its tracked net issuance, and a fee-splitting ledger conserves user balances plus the fee pool.
- **Formal Sketch**: `IsInvariant Example.mintLedger (fun s => totalSupply s.bal = s.issued) ∧ Conserved Example.feeLedger (fun s => totalSupply s.bal + s.feePool)`
- **Verified Lean 4 Symbols**: `InvariantDB.Domains.Ledger.Example.feeLedgerSpec`, `InvariantDB.Domains.Ledger.Example.fee_ledger_conserved`, `InvariantDB.Domains.Ledger.Example.fee_ledger_nonvacuous`, `InvariantDB.Domains.Ledger.Example.mintLedgerSpec`, `InvariantDB.Domains.Ledger.Example.mint_ledger_nonvacuous`, `InvariantDB.Domains.Ledger.Example.mint_ledger_rejects_overburn`, `InvariantDB.Domains.Ledger.Example.mint_ledger_supply_matches`, `InvariantDB.Domains.Ledger.FeeLedgerSpec`, `InvariantDB.Domains.Ledger.OpenLedgerSpec`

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
- **Empirical Predicate Support**: 0
- **Summary**: All non-exempt accounts maintain non-negative balances across transitions.
- **Formal Sketch**: `IsInvariant Example.signedLedger (NonNegative {Example.treasury} (fun s k => s k))`
- **Verified Lean 4 Symbols**: `InvariantDB.Core.Patterns.NonNegative`, `InvariantDB.Core.Patterns.NonNegative.isInductive_of_frame`, `InvariantDB.Domains.Ledger.Example.fee_ledger_nonneg`, `InvariantDB.Domains.Ledger.Example.mint_ledger_nonneg`, `InvariantDB.Domains.Ledger.Example.signed_ledger_nonneg`, `InvariantDB.Domains.Ledger.Example.signed_ledger_nonvacuous`, `InvariantDB.Domains.Ledger.Example.signed_ledger_rejects_overdraft`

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

## Pending Holds Within Balance (`ledger.pending_holds_bounded`)

- **Structural Pattern**: [`Bounded`](../patterns/bounded.md)
- **Empirical Predicate Support**: 0
- **Summary**: Reserved pending holds never exceed the account's posted balance.
- **Formal Sketch**: `∀ a b, IsInvariant (Example.doubleEntrySystem a b).toTransitionSystem (HoldLedgerInvariant (fun s k => Example.ledgerBalances s k) Example.ledgerHeld)`
- **Verified Lean 4 Symbols**: `InvariantDB.Domains.Ledger.Example.double_entry_hold_bound`, `InvariantDB.Domains.Ledger.Example.double_entry_hold_invariant`, `InvariantDB.Domains.Ledger.Example.double_entry_rejects_overdraft`, `InvariantDB.Domains.Ledger.HoldLedgerInvariant`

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

