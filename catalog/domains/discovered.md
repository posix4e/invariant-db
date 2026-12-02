# Domain: Bottom-Up Empirical Domain Templates (`discovered`)

- **Primary Lean 4 Module**: `InvariantDB.Domains.Discovered`
- **Canonical Invariants**: 3

## Bounded Token-Bucket Rate Limiting (`discovered.rate_limit_token_bucket`)

- **Structural Pattern**: [`Bounded`](../patterns/bounded.md)
- **Empirical Predicate Support**: 232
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

### Empirical GitHub Evidence

- **Python** (`property_test`, `UNKNOWN`): `@given(Strategies)` — [source](https://github.com/HypothesisWorks/hypothesis/blob/b1841830afc2504199a6f7d2519f6b9db03742d7/hypothesis/tests/nocover/test_pretty_repr.py#L99)
- **Python** (`property_test`, `MIT`): `@given(strategies.timedeltas())` — [source](https://github.com/pydantic/pydantic/blob/fe726a9923f361e52b389a91a506868b0bb21d33/pydantic-core/tests/test_hypothesis.py#L129)
- **Python** (`property_test`, `UNKNOWN`): `@given(from_form(UsernameForm))` — [source](https://github.com/HypothesisWorks/hypothesis/blob/b1841830afc2504199a6f7d2519f6b9db03742d7/hypothesis/tests/django/toystore/test_given_forms.py#L155)

## Monotonic Nonce Replay Protection (`discovered.replay_protection`)

- **Structural Pattern**: [`Monotonic`](../patterns/monotonic.md)
- **Empirical Predicate Support**: 143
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

- **Rust** (`runtime_guard`, `Apache-2.0`): `wake_count.load(Ordering::SeqCst), 0` — [source](https://github.com/tigerbeetle/tigerbeetle/blob/95e8ea13890517c59d61bac3d621cc304bc8582d/src/clients/rust/src/oneshot.rs#L161)
- **Rust** (`runtime_guard`, `Apache-2.0`): `wake_count.load(Ordering::SeqCst), 0` — [source](https://github.com/tigerbeetle/tigerbeetle/blob/95e8ea13890517c59d61bac3d621cc304bc8582d/src/clients/rust/src/oneshot.rs#L172)
- **Rust** (`runtime_guard`, `Apache-2.0`): `wake_count.load(Ordering::SeqCst), 1` — [source](https://github.com/tigerbeetle/tigerbeetle/blob/95e8ea13890517c59d61bac3d621cc304bc8582d/src/clients/rust/src/oneshot.rs#L176)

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

