# Domain: Pricing, Slippage & Rollouts (`pricing_slippage`)

- **Primary Lean 4 Module**: `InvariantDB.Domains.Discovered`
- **Canonical Invariants**: 1

## Slippage Min-Output & Feature Rollout Bounds (`discovered.slippage_and_rollout_bounds`)

- **Structural Pattern**: [`Bounded`](../patterns/bounded.md)
- **Empirical Predicate Support**: 0
- **Summary**: A swap is accepted only if the output actually paid to the trader, computed from pool state, meets the caller's minimum, and feature-flag rollout percentages stay within [0, 100].
- **Formal Sketch**: `(∀ x y, SlippageGuard (Example.poolSystem x y).toTransitionSystem Example.poolMinOut Example.poolRealisedOut) ∧ IsInvariant (Example.rolloutSystem).toTransitionSystem (RolloutPercentBounded (fun s => s.pct))`
- **Verified Lean 4 Symbols**: `InvariantDB.Domains.Discovered.Example.pool_nonvacuous`, `InvariantDB.Domains.Discovered.Example.pool_payout_backed`, `InvariantDB.Domains.Discovered.Example.pool_rejects_slippage`, `InvariantDB.Domains.Discovered.Example.pool_slippage_guard`, `InvariantDB.Domains.Discovered.Example.rollout_bounded`, `InvariantDB.Domains.Discovered.Example.rollout_nonvacuous`, `InvariantDB.Domains.Discovered.Example.zero_payout_violates_guard`, `InvariantDB.Domains.Discovered.RolloutPercentBounded`, `InvariantDB.Domains.Discovered.SlippageGuard`, `InvariantDB.Domains.Discovered.SlippageGuard.balance_increase`

### When to Use (Trigger Signals)
- [ ] `slippage`
- [ ] `min_out`
- [ ] `actual_out`
- [ ] `price`
- [ ] `oracle`
- [ ] `rollout`
- [ ] `feature`
- [ ] `flag`

### Common Exceptions
- zero-slippage internal rebalancing pools

### Inductive Helpers
- compute the output from pool state and require minOut <= quote before swap commit
- reject explicit rollout percentages above 100 and clamp ramps with min(100, pct + step)

