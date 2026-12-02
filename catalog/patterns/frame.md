# Pattern: `Frame`

- **Formal Intuition**: Untouched keys satisfy `proj s' k = proj s k`
- **Common Inductive Helpers**: Explicit `touched : Act → Set Key` footprint
- **Typical Exceptions**: Global sweeps, epoch rollovers, migrations

## Canonical Invariants Using This Pattern

| Invariant ID | Name | Domains | Empirical Support | Lean Symbols |
| --- | --- | --- | ---: | --- |
| `auth.tenant_isolation` | Multi-Tenant State Isolation | `auth` | 0 | `InvariantDB.Domains.Auth.Example.rbac_tenant_isolation`, `InvariantDB.Domains.Auth.TenantIsolation` |
| `core.frame_isolation` | Footprint Frame Isolation | `ledger`, `auth` | 137 | `InvariantDB.Core.Patterns.Frame` |
