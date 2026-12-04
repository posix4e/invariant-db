# Domain: Accounting & Bookkeeping (`accounting`)

- **Primary Lean 4 Module**: `InvariantDB.Domains.Ledger`
- **Canonical Invariants**: 1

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

