# Domain: Pricing Slippage (`pricing_slippage`)

- **Primary Lean 4 Module**: `InvariantDB.Domains`
- **Canonical Invariants**: 1

## Slippage Min-Output & Feature Rollout Bounds (`discovered.slippage_and_rollout_bounds`)

- **Structural Pattern**: [`Bounded`](../patterns/bounded.md)
- **Empirical Predicate Support**: 360
- **Summary**: Pricing swaps enforce caller min-output slippage bounds and feature flags clamp rollout percentages within [0, 100].
- **Formal Sketch**: `SlippageGuard ts minRequired actualOut ∧ RolloutPercentBounded rolloutPct`
- **Verified Lean 4 Symbols**: `InvariantDB.Domains.Discovered.RolloutPercentBounded`, `InvariantDB.Domains.Discovered.SlippageGuard`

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
- require minOut <= actualOut before swap commit
- bound rolloutPct <= 100

### Empirical GitHub Evidence

- **TypeScript** (`runtime_guard`, `Apache-2.0`): `transfers[0].amount, 10n` — [source](https://github.com/tigerbeetle/tigerbeetle/blob/95e8ea13890517c59d61bac3d621cc304bc8582d/src/clients/node/src/conformance_test.ts#L5215)
- **TypeScript** (`runtime_guard`, `Apache-2.0`): `transfers[0].amount, 10n` — [source](https://github.com/tigerbeetle/tigerbeetle/blob/95e8ea13890517c59d61bac3d621cc304bc8582d/src/clients/node/src/conformance_test.ts#L5374)
- **TypeScript** (`runtime_guard`, `Apache-2.0`): `transfers[1].amount, 10n` — [source](https://github.com/tigerbeetle/tigerbeetle/blob/95e8ea13890517c59d61bac3d621cc304bc8582d/src/clients/node/src/conformance_test.ts#L2316)

