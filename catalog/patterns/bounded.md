# Pattern: `Bounded`

- **Formal Intuition**: `lo ≤ measure s ∧ measure s ≤ hi`
- **Common Inductive Helpers**: Capacity headroom (`allocated + req ≤ cap`)
- **Typical Exceptions**: Soft limits or administrative overrides

## Canonical Invariants Using This Pattern

| Invariant ID | Name | Domains | Empirical Support | Lean Symbols |
| --- | --- | --- | ---: | --- |
| `auth.no_privilege_escalation` | No Privilege Escalation | `auth` | 14 | `InvariantDB.Domains.Auth.Example.rbacSpec`, `InvariantDB.Domains.Auth.Example.rbac_no_escalation`, `InvariantDB.Domains.Auth.Example.rbac_no_privilege_escalation`, `InvariantDB.Domains.Auth.Example.rbac_nonvacuous`, `InvariantDB.Domains.Auth.Example.rbac_rejects_above_ceiling`, `InvariantDB.Domains.Auth.NoPrivilegeEscalation` |
| `discovered.rate_limit_token_bucket` | Bounded Token-Bucket Rate Limiting | `discovered`, `rate_limiting` | 0 | `InvariantDB.Domains.Discovered.Example.gateway_nonvacuous`, `InvariantDB.Domains.Discovered.Example.gateway_token_bucket`, `InvariantDB.Domains.Discovered.Example.gateway_tokens_bounded`, `InvariantDB.Domains.Discovered.TokenBucketBounded` |
| `discovered.slippage_and_rollout_bounds` | Slippage Min-Output & Feature Rollout Bounds | `discovered`, `pricing_slippage`, `ledger` | 0 | `InvariantDB.Domains.Discovered.Example.pool_nonvacuous`, `InvariantDB.Domains.Discovered.Example.pool_payout_backed`, `InvariantDB.Domains.Discovered.Example.pool_rejects_slippage`, `InvariantDB.Domains.Discovered.Example.pool_slippage_guard`, `InvariantDB.Domains.Discovered.Example.rollout_bounded`, `InvariantDB.Domains.Discovered.Example.rollout_nonvacuous`, `InvariantDB.Domains.Discovered.Example.zero_payout_violates_guard`, `InvariantDB.Domains.Discovered.RolloutPercentBounded`, `InvariantDB.Domains.Discovered.SlippageGuard`, `InvariantDB.Domains.Discovered.SlippageGuard.balance_increase` |
| `ledger.pending_holds_bounded` | Pending Holds Within Balance | `ledger`, `allocation` | 0 | `InvariantDB.Domains.Ledger.Example.double_entry_hold_bound`, `InvariantDB.Domains.Ledger.Example.double_entry_hold_invariant`, `InvariantDB.Domains.Ledger.Example.double_entry_rejects_overdraft`, `InvariantDB.Domains.Ledger.HoldLedgerInvariant` |
| `security.bounded_resource_allocation` | Bounded Resource Allocation | `security` | 0 | `InvariantDB.Domains.Security.AllocationGuardSpec`, `InvariantDB.Domains.Security.AllocationGuardSpec.rejects_oversized`, `InvariantDB.Domains.Security.Example.pool_alloc_bounded`, `InvariantDB.Domains.Security.Example.pool_alloc_guard_spec`, `InvariantDB.Domains.Security.Example.pool_alloc_inductive`, `InvariantDB.Domains.Security.Example.pool_alloc_nonvacuous`, `InvariantDB.Domains.Security.Example.pool_alloc_rejects_exhaustion`, `InvariantDB.Domains.Security.Example.pool_alloc_rejects_oversized`, `InvariantDB.Domains.Security.ResourceBounded`, `InvariantDB.Domains.Security.resourceBounded_iff` |
