# Pattern: `Frame`

- **Formal Intuition**: Untouched keys satisfy `proj s' k = proj s k`
- **Common Inductive Helpers**: Explicit `touched : Act → Set Key` footprint
- **Typical Exceptions**: Global sweeps, epoch rollovers, migrations

## Canonical Invariants Using This Pattern

| Invariant ID | Name | Domains | Empirical Support | Lean Symbols |
| --- | --- | --- | ---: | --- |
| `auth.tenant_isolation` | Multi-Tenant State Isolation | `auth` | 0 | `InvariantDB.Domains.Auth.Example.rbac_ceiling_unchanged`, `InvariantDB.Domains.Auth.Example.rbac_tenant_isolation`, `InvariantDB.Domains.Auth.Example.rbac_tenant_state_isolated`, `InvariantDB.Domains.Auth.TenantIsolation` |
| `core.frame_isolation` | Footprint Frame Isolation | `ledger`, `auth` | 70 | `InvariantDB.Core.Patterns.Example.lease_frame`, `InvariantDB.Core.Patterns.Frame`, `InvariantDB.Core.Patterns.NonNegative.isInductive_of_frame` |
| `security.info_exposure_non_leakage` | Information Exposure Redaction | `security` | 0 | `InvariantDB.Domains.Security.Example.leaky_observe_violates_non_leakage`, `InvariantDB.Domains.Security.Example.redacted_execution_non_leakage`, `InvariantDB.Domains.Security.Example.redacted_non_interference`, `InvariantDB.Domains.Security.Example.redacted_nonvacuous`, `InvariantDB.Domains.Security.Example.redacted_secret_frame`, `InvariantDB.Domains.Security.LowEquiv`, `InvariantDB.Domains.Security.NonInterferenceSpec`, `InvariantDB.Domains.Security.NonInterferenceSpec.execution_non_leakage`, `InvariantDB.Domains.Security.NonLeakage`, `InvariantDB.Domains.Security.frame_preserves_public_keys` |
