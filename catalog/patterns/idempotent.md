# Pattern: `Idempotent`

- **Formal Intuition**: Repeating `a` from `s₁` keeps `s₂ = s₁`
- **Common Inductive Helpers**: Deduplication key / idempotency token set
- **Typical Exceptions**: Side-effecting audit logs or timestamps

## Canonical Invariants Using This Pattern

| Invariant ID | Name | Domains | Empirical Support | Lean Symbols |
| --- | --- | --- | ---: | --- |
| `core.idempotent_action` | Idempotent Retry Handling | `workflow`, `ledger`, `storage` | 0 | `InvariantDB.Core.Patterns.Idempotent`, `InvariantDB.Domains.Ledger.Example.double_entry_idempotent_tx`, `InvariantDB.Domains.Ledger.Example.double_entry_transfer_idempotent`, `InvariantDB.Domains.Ledger.IdempotentTxSpec`, `InvariantDB.Domains.Workflow.Example.order_all_idempotent`, `InvariantDB.Domains.Workflow.Example.order_pay_idempotent` |
