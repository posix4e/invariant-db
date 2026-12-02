# Pattern: `Idempotent`

- **Formal Intuition**: Repeating `a` from `s₁` keeps `s₂ = s₁`
- **Common Inductive Helpers**: Deduplication key / idempotency token set
- **Typical Exceptions**: Side-effecting audit logs or timestamps

## Canonical Invariants Using This Pattern

| Invariant ID | Name | Domains | Empirical Support | Lean Symbols |
| --- | --- | --- | ---: | --- |
| `core.idempotent_action` | Idempotent Retry Handling | `workflow`, `ledger`, `storage` | 76 | `InvariantDB.Domains.Workflow.Example.order_pay_idempotent` |
