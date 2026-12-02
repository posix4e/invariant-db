# Domain: Replay Security (`replay_security`)

- **Primary Lean 4 Module**: `InvariantDB.Domains`
- **Canonical Invariants**: 1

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

