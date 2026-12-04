# Domain: Replay Protection & Nonces (`replay_security`)

- **Primary Lean 4 Module**: `InvariantDB.Domains.Discovered`
- **Canonical Invariants**: 1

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

