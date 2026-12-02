# Pattern: `Conserved`

- **Formal Intuition**: `measure s' = measure s` across every step
- **Common Inductive Helpers**: Sum decomposition over `Finsupp`/`Finset`; clearing/fee account conservation
- **Typical Exceptions**: Explicit mint/burn operations; rounding dust

## Canonical Invariants Using This Pattern

| Invariant ID | Name | Domains | Empirical Support | Lean Symbols |
| --- | --- | --- | ---: | --- |
| `allocation.reservation_conservation` | Inventory Reservation Conservation | `allocation` | 0 | `InvariantDB.Domains.Allocation.Example.inventory_conservation`, `InvariantDB.Domains.Allocation.ReservationConservation` |
| `ledger.conserved_total_supply` | Conserved Total Supply | `ledger`, `accounting` | 209 | `InvariantDB.Domains.Ledger.ClosedLedgerSpec`, `InvariantDB.Domains.Ledger.ClosedLedgerSpec.zero_net_supply`, `InvariantDB.Domains.Ledger.Example.double_entry_conserved` |
| `ledger.fee_and_issuance_accounting` | Fee Pool & Net Issuance Accounting | `ledger` | 213 | `InvariantDB.Domains.Ledger.FeeLedgerSpec`, `InvariantDB.Domains.Ledger.OpenLedgerSpec` |
