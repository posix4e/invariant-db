# Domain: Accounting (`accounting`)

- **Primary Lean 4 Module**: `InvariantDB.Domains`
- **Canonical Invariants**: 1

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

