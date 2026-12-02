# Domain: Bottom-Up Empirical Domain Templates (`discovered`)

- **Primary Lean 4 Module**: `InvariantDB.Domains.Discovered`
- **Canonical Invariants**: 3

## Bounded Token-Bucket Rate Limiting (`discovered.rate_limit_token_bucket`)

- **Structural Pattern**: [`Bounded`](../patterns/bounded.md)
- **Empirical Predicate Support**: 0
- **Summary**: Rate-limiter token counts stay bounded within [0, maxBurst] across consumption and refills.
- **Formal Sketch**: `IsInvariant ts (TokenBucketBounded tokens maxBurst)`
- **Verified Lean 4 Symbols**: `InvariantDB.Domains.Discovered.Example.gateway_tokens_bounded`, `InvariantDB.Domains.Discovered.TokenBucketBounded`

### When to Use (Trigger Signals)
- [ ] `rate`
- [ ] `bucket`
- [ ] `burst`
- [ ] `throttle`
- [ ] `tokens`
- [ ] `limit`
- [ ] `cooldown`
- [ ] `quota`

### Common Exceptions
- burst override for privileged health-check endpoints

### Inductive Helpers
- clamp refill with min(maxBurst, tokens + amt)
- guard 1 <= tokens before consume

## Monotonic Nonce Replay Protection (`discovered.replay_protection`)

- **Structural Pattern**: [`Monotonic`](../patterns/monotonic.md)
- **Empirical Predicate Support**: 81
- **Summary**: Per-sender nonces or sequence counters increase monotonically to reject replayed messages.
- **Formal Sketch**: `MonotonicNonce ts nonce`
- **Verified Lean 4 Symbols**: `InvariantDB.Domains.Discovered.Example.gateway_nonce_monotonic`, `InvariantDB.Domains.Discovered.MonotonicNonce`

### When to Use (Trigger Signals)
- [ ] `nonce`
- [ ] `replay`
- [ ] `signature`
- [ ] `signer`
- [ ] `sender`
- [ ] `deadline`
- [ ] `sequence`

### Common Exceptions
- explicit key rotation resetting per-key nonce epoch

### Inductive Helpers
- require lastNonce[sender] < incoming_nonce
- Frame isolation across other senders

### Empirical GitHub Evidence

- **Rust** (`runtime_guard`, `Apache-2.0`): `next > initial + 13` — [source](https://github.com/tigerbeetle/tigerbeetle/blob/95e8ea13890517c59d61bac3d621cc304bc8582d/src/clients/rust/src/time_based_id.rs#L133)
- **Solidity** (`runtime_guard`, `UNKNOWN`): `block.timestamp < deadline, <STR>` — [source](https://github.com/Certora/Examples/blob/6348aa1c33585bf08bdb3b49bdb781f165335095/CVLByExample/Ecrecover/ManualMutation/VerifyBug1.sol#L30)
- **Solidity** (`runtime_guard`, `UNKNOWN`): `block.timestamp < deadline, <STR>` — [source](https://github.com/Certora/Examples/blob/6348aa1c33585bf08bdb3b49bdb781f165335095/CVLByExample/Ecrecover/ManualMutation/VerifyBug2.sol#L30)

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

