# Domain: Rate Limiting (`rate_limiting`)

- **Primary Lean 4 Module**: `InvariantDB.Domains`
- **Canonical Invariants**: 1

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

