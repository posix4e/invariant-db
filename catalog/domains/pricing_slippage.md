# Domain: Pricing Slippage (`pricing_slippage`)

- **Primary Lean 4 Module**: `InvariantDB.Domains`
- **Canonical Invariants**: 1

## Slippage Min-Output & Feature Rollout Bounds (`discovered.slippage_and_rollout_bounds`)

- **Structural Pattern**: [`Bounded`](../patterns/bounded.md)
- **Empirical Predicate Support**: 55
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

- **Solidity** (`runtime_guard`, `UNKNOWN`): `reserve0 * _amount1 == reserve1 * _amount0, <STR>` — [source](https://github.com/Certora/Examples/blob/6348aa1c33585bf08bdb3b49bdb781f165335095/CVLByExample/Summarization/GhostSummary/SqrRoot/contracts/SqrRoot.sol#L88)
- **Solidity** (`runtime_guard`, `MIT`): `!blocked[dst], "blocked"` — [source](https://github.com/Vectorized/solady/blob/ca783f241435e5c4662b0175a1fae58f8cf7e3c5/ext/wake/weird/BlockList.sol#L26)
- **Solidity** (`runtime_guard`, `UNKNOWN`): `c >= a, <STR>` — [source](https://github.com/Certora/Examples/blob/6348aa1c33585bf08bdb3b49bdb781f165335095/DEFI/LiquidityPool/certora/helpers/tokens/SushiToken.sol#L144)

