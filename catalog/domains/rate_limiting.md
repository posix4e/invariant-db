# Domain: Rate Limiting (`rate_limiting`)

- **Primary Lean 4 Module**: `InvariantDB.Domains`
- **Canonical Invariants**: 1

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

