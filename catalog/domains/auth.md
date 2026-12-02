# Domain: Auth, RBAC & Multi-Tenancy (`auth`)

- **Primary Lean 4 Module**: `InvariantDB.Domains.Auth`
- **Canonical Invariants**: 6

## Revoked Capability Exclusion (`auth.capability_revocation`)

- **Structural Pattern**: [`Referential`](../patterns/referential.md)
- **Empirical Predicate Support**: 33
- **Summary**: Revoked capabilities, sessions, or tokens never remain in the active authorization set.
- **Formal Sketch**: `IsInvariant ts (CapabilityRevocation active revoked)`
- **Verified Lean 4 Symbols**: `InvariantDB.Domains.Auth.CapabilityRevocation`

### When to Use (Trigger Signals)
- [ ] `revoke`
- [ ] `revoked`
- [ ] `session`
- [ ] `capability`
- [ ] `token`
- [ ] `blacklist`

### Common Exceptions
- soft-revocation grace windows for short-lived JWTs

### Inductive Helpers
- check token not in revoked set on auth
- remove from active set upon revocation

### Empirical GitHub Evidence

- **Rust** (`runtime_guard`, `Apache-2.0`): `error.endpoint, endpoint` — [source](https://github.com/paradigmxyz/reth/blob/be1e82868e541e41e1ad7f296ad244559c7744dc/crates/rpc/ipc/src/server/mod.rs#L718)
- **Rust** (`runtime_guard`, `Apache-2.0`): `!error.is_null()` — [source](https://github.com/microsoft/CCF/blob/471067df97ef722bff00eceb8363ff3992d545ac/3rdparty/internal/tee-attestation-verification/ffi/src/lib.rs#L374)
- **Rust** (`runtime_guard`, `Apache-2.0`): `error, "{\"error\":\"Internal Server Error\"}"` — [source](https://github.com/FuelLabs/sway/blob/2ce2b31118efa701fb21c1c2e2a4ad9f32ba5e9c/forc-plugins/forc-publish/src/forc_pub_client.rs#L209)

## No Privilege Escalation (`auth.no_privilege_escalation`)

- **Structural Pattern**: [`Bounded`](../patterns/bounded.md)
- **Empirical Predicate Support**: 639
- **Summary**: Effective privileges of every principal stay within their declared role or tenant ceiling.
- **Formal Sketch**: `IsInvariant ts (NoPrivilegeEscalation effective ceiling)`
- **Verified Lean 4 Symbols**: `InvariantDB.Domains.Auth.Example.rbac_no_escalation`, `InvariantDB.Domains.Auth.NoPrivilegeEscalation`

### When to Use (Trigger Signals)
- [ ] `role`
- [ ] `admin`
- [ ] `grant`
- [ ] `permission`
- [ ] `privilege`
- [ ] `ceiling`
- [ ] `rbac`
- [ ] `policy`

### Common Exceptions
- break-glass emergency elevation with explicit audit trail

### Inductive Helpers
- check ceiling[target] before grant
- enforce role hierarchy bounds

### Empirical GitHub Evidence

- **Certora** (`formal_spec`, `MIT`): `rule transferFrom(env e) {` — [source](https://github.com/OpenZeppelin/openzeppelin-contracts/blob/c00c43cc5acdfaff1c65428f7bf63e0e0c6315cf/fv/specs/ERC20.spec#L236)
- **Certora** (`formal_spec`, `MIT`): `rule transferOwnership(env e) {` — [source](https://github.com/OpenZeppelin/openzeppelin-contracts/blob/c00c43cc5acdfaff1c65428f7bf63e0e0c6315cf/fv/specs/Ownable2Step.spec#L13)
- **Certora** (`formal_spec`, `MIT`): `rule transferOwnership(env e) {` — [source](https://github.com/OpenZeppelin/openzeppelin-contracts/blob/c00c43cc5acdfaff1c65428f7bf63e0e0c6315cf/fv/specs/Ownable.spec#L13)

## Multi-Tenant State Isolation (`auth.tenant_isolation`)

- **Structural Pattern**: [`Frame`](../patterns/frame.md)
- **Empirical Predicate Support**: 0
- **Summary**: Tenant-scoped actions leave every other tenant's permissions and state untouched.
- **Formal Sketch**: `TenantIsolation ts actTenant tenantState`
- **Verified Lean 4 Symbols**: `InvariantDB.Domains.Auth.Example.rbac_tenant_isolation`, `InvariantDB.Domains.Auth.TenantIsolation`

### When to Use (Trigger Signals)
- [ ] `tenant`
- [ ] `tenant_id`
- [ ] `org_id`
- [ ] `workspace`
- [ ] `isolation`
- [ ] `rbac`
- [ ] `acl`

### Common Exceptions
- cross-tenant platform admin queries explicitly scoped in actTenant

### Inductive Helpers
- Frame footprint over actTenant
- tenant_id equality check in mutations

## Exclusive Resource Ownership (`core.exclusive_ownership`)

- **Structural Pattern**: [`Exclusive`](../patterns/exclusive.md)
- **Empirical Predicate Support**: 163
- **Summary**: At most one principal holds or owns a resource at any reachable state.
- **Formal Sketch**: `IsInvariant ts (Exclusive holds)`
- **Verified Lean 4 Symbols**: `InvariantDB.Core.Patterns.Exclusive`

### When to Use (Trigger Signals)
- [ ] `owner`
- [ ] `holder`
- [ ] `lease`
- [ ] `lock`
- [ ] `exclusive`

### Common Exceptions
- shared read locks vs exclusive write locks

### Inductive Helpers
- ownership token uniqueness
- acquire checks unheld precondition

### Empirical GitHub Evidence

- **TLA+** (`formal_spec`, `UNKNOWN`): `Inv == /\ TypeOK` — [source](https://github.com/tlaplus/Examples/blob/984af672f76467c5d43b699b3f0e3290c300e7a0/specifications/TeachingConcurrency/Simple.tla#L114)
- **TLA+** (`formal_spec`, `UNKNOWN`): `Inv == /\ TypeOK` — [source](https://github.com/tlaplus/Examples/blob/984af672f76467c5d43b699b3f0e3290c300e7a0/specifications/Paxos/Paxos.tla#L203)
- **TLA+** (`formal_spec`, `UNKNOWN`): `Inv == /\ TypeOK` — [source](https://github.com/tlaplus/Examples/blob/984af672f76467c5d43b699b3f0e3290c300e7a0/specifications/LoopInvariance/SumSequence.tla#L126)

## Footprint Frame Isolation (`core.frame_isolation`)

- **Structural Pattern**: [`Frame`](../patterns/frame.md)
- **Empirical Predicate Support**: 0
- **Summary**: Transitions only mutate keys inside the action's declared touched footprint.
- **Formal Sketch**: `Frame ts touched proj`
- **Verified Lean 4 Symbols**: `InvariantDB.Core.Patterns.Frame`

### When to Use (Trigger Signals)
- [ ] `touched`
- [ ] `frame`
- [ ] `partition`
- [ ] `isolated`
- [ ] `update`

### Common Exceptions
- global epoch sweeps or administrative bulk updates explicitly in touched a

### Inductive Helpers
- explicit touched footprint per action
- case split on k in touched a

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

