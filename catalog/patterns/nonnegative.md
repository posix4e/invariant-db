# Pattern: `NonNegative`

- **Formal Intuition**: `∀ k ∉ exempt, 0 ≤ val s k`
- **Common Inductive Helpers**: Precondition guards on debits (`amount ≤ balance`)
- **Typical Exceptions**: System/treasury/overdraft accounts in `exempt`

## Canonical Invariants Using This Pattern

| Invariant ID | Name | Domains | Empirical Support | Lean Symbols |
| --- | --- | --- | ---: | --- |
| `ledger.non_negative_balances` | Non-Negative Account Balances | `ledger`, `allocation` | 0 | `InvariantDB.Core.Patterns.NonNegative`, `InvariantDB.Core.Patterns.NonNegative.isInductive_of_frame`, `InvariantDB.Domains.Ledger.Example.fee_ledger_nonneg`, `InvariantDB.Domains.Ledger.Example.mint_ledger_nonneg`, `InvariantDB.Domains.Ledger.Example.signed_ledger_nonneg`, `InvariantDB.Domains.Ledger.Example.signed_ledger_nonvacuous`, `InvariantDB.Domains.Ledger.Example.signed_ledger_rejects_overdraft` |
