# Pattern: `Conserved`

- **Formal Intuition**: `measure s' = measure s` across every step
- **Common Inductive Helpers**: Sum decomposition over `Finsupp`/`Finset`; clearing/fee account conservation
- **Typical Exceptions**: Explicit mint/burn operations; rounding dust

## Canonical Invariants Using This Pattern

| Invariant ID | Name | Domains | Empirical Support | Lean Symbols |
| --- | --- | --- | ---: | --- |
| `allocation.reservation_conservation` | Inventory Reservation Conservation | `allocation` | 0 | `InvariantDB.Domains.Allocation.Example.inventory_conservation`, `InvariantDB.Domains.Allocation.Example.inventory_nonvacuous`, `InvariantDB.Domains.Allocation.ReservationConservation` |
| `ledger.conserved_total_supply` | Conserved Total Supply | `ledger`, `accounting` | 0 | `InvariantDB.Domains.Ledger.ClosedLedgerSpec`, `InvariantDB.Domains.Ledger.ClosedLedgerSpec.zero_net_supply`, `InvariantDB.Domains.Ledger.Example.doubleEntrySpec`, `InvariantDB.Domains.Ledger.Example.double_entry_conserved`, `InvariantDB.Domains.Ledger.Example.double_entry_nonvacuous`, `InvariantDB.Domains.Ledger.Example.double_entry_supply_conserved`, `InvariantDB.Domains.Ledger.Example.double_entry_total_supply`, `InvariantDB.Domains.Ledger.Example.signedLedgerSpec`, `InvariantDB.Domains.Ledger.Example.signed_ledger_conserved`, `InvariantDB.Domains.Ledger.Example.signed_ledger_zero_supply`, `InvariantDB.Domains.Ledger.totalSupply` |
| `ledger.fee_and_issuance_accounting` | Fee Pool & Net Issuance Accounting | `ledger` | 0 | `InvariantDB.Domains.Ledger.Example.feeLedgerSpec`, `InvariantDB.Domains.Ledger.Example.fee_ledger_conserved`, `InvariantDB.Domains.Ledger.Example.fee_ledger_nonvacuous`, `InvariantDB.Domains.Ledger.Example.mintLedgerSpec`, `InvariantDB.Domains.Ledger.Example.mint_ledger_nonvacuous`, `InvariantDB.Domains.Ledger.Example.mint_ledger_rejects_overburn`, `InvariantDB.Domains.Ledger.Example.mint_ledger_supply_matches`, `InvariantDB.Domains.Ledger.FeeLedgerSpec`, `InvariantDB.Domains.Ledger.OpenLedgerSpec` |
