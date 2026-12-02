# Domain: Accounting (`accounting`)

- **Primary Lean 4 Module**: `InvariantDB.Domains`
- **Canonical Invariants**: 1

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

