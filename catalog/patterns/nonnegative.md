# Pattern: `NonNegative`

- **Formal Intuition**: `∀ k ∉ exempt, 0 ≤ val s k`
- **Common Inductive Helpers**: Precondition guards on debits (`amount ≤ balance`)
- **Typical Exceptions**: System/treasury/overdraft accounts in `exempt`

## Canonical Invariants Using This Pattern

| Invariant ID | Name | Domains | Empirical Support | Lean Symbols |
| --- | --- | --- | ---: | --- |
| `ledger.non_negative_balances` | Non-Negative Account Balances | `ledger`, `allocation` | 540 | `InvariantDB.Core.Patterns.NonNegative` |
