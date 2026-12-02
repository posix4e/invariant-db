# Domain: Additional Hand-Written Templates (`discovered`)

- **Primary Lean 4 Module**: `InvariantDB.Domains.Discovered`
- **Canonical Invariants**: 3

## Bounded Token-Bucket Rate Limiting (`discovered.rate_limit_token_bucket`)

- **Structural Pattern**: [`Bounded`](../patterns/bounded.md)
- **Empirical Predicate Support**: 0
- **Summary**: Rate-limiter token counts stay bounded within [0, maxBurst] across consumption and refills.
- **Formal Sketch**: `∀ burst, IsInvariant (Example.gatewaySystem burst).toTransitionSystem (TokenBucketBounded (fun s => s.tokens) burst)`
- **Verified Lean 4 Symbols**: `InvariantDB.Domains.Discovered.Example.gateway_nonvacuous`, `InvariantDB.Domains.Discovered.Example.gateway_token_bucket`, `InvariantDB.Domains.Discovered.Example.gateway_tokens_bounded`, `InvariantDB.Domains.Discovered.TokenBucketBounded`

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
- **Empirical Predicate Support**: 0
- **Summary**: Per-sender nonces increase strictly on every accepted message, so a replayed (sender, nonce) is rejected and no message is accepted twice in any execution.
- **Formal Sketch**: `∀ burst, MonotonicNonce (Example.gatewaySystem burst).toTransitionSystem Example.gatewayMsg (fun s k => s.lastNonce k) ∧ ∀ s acts s', Execution (Example.gatewaySystem burst).toTransitionSystem s acts s' → (acts.filterMap Example.gatewayMsg).Nodup`
- **Verified Lean 4 Symbols**: `InvariantDB.Domains.Discovered.Example.gateway_no_double_accept`, `InvariantDB.Domains.Discovered.Example.gateway_nonce_monotonic`, `InvariantDB.Domains.Discovered.Example.gateway_nonvacuous`, `InvariantDB.Domains.Discovered.Example.gateway_rejects_replay`, `InvariantDB.Domains.Discovered.Example.gateway_replay_protected`, `InvariantDB.Domains.Discovered.Example.gateway_replay_rejected_later`, `InvariantDB.Domains.Discovered.Example.replayable_not_protected`, `InvariantDB.Domains.Discovered.MonotonicNonce`, `InvariantDB.Domains.Discovered.MonotonicNonce.no_double_accept`, `InvariantDB.Domains.Discovered.MonotonicNonce.rejects_replay`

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
- record incoming_nonce as lastNonce[sender] on accept
- stored nonces never decrease, so later accepted nonces stay above earlier ones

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

