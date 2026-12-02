# Pattern: `Bounded`

- **Formal Intuition**: `lo ≤ measure s ∧ measure s ≤ hi`
- **Common Inductive Helpers**: Capacity headroom (`allocated + req ≤ cap`)
- **Typical Exceptions**: Soft limits or administrative overrides

## Canonical Invariants Using This Pattern

| Invariant ID | Name | Domains | Empirical Support | Lean Symbols |
| --- | --- | --- | ---: | --- |
| `auth.no_privilege_escalation` | No Privilege Escalation | `auth` | 639 | `InvariantDB.Domains.Auth.Example.rbac_no_escalation`, `InvariantDB.Domains.Auth.NoPrivilegeEscalation` |
| `discovered.rate_limit_token_bucket` | Bounded Token-Bucket Rate Limiting | `discovered`, `rate_limiting` | 232 | `InvariantDB.Domains.Discovered.Example.gateway_tokens_bounded`, `InvariantDB.Domains.Discovered.TokenBucketBounded` |
| `discovered.slippage_and_rollout_bounds` | Slippage Min-Output & Feature Rollout Bounds | `discovered`, `pricing_slippage`, `ledger` | 360 | `InvariantDB.Domains.Discovered.RolloutPercentBounded`, `InvariantDB.Domains.Discovered.SlippageGuard` |
| `ledger.pending_holds_bounded` | Pending Holds Within Balance | `ledger`, `allocation` | 516 | `InvariantDB.Domains.Ledger.Example.double_entry_hold_bound`, `InvariantDB.Domains.Ledger.HoldLedgerInvariant` |
