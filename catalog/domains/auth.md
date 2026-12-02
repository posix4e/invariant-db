# Domain: Auth, RBAC & Multi-Tenancy (`auth`)

- **Primary Lean 4 Module**: `InvariantDB.Domains.Auth`
- **Canonical Invariants**: 6

## Revoked Capability Exclusion (`auth.capability_revocation`)

- **Structural Pattern**: [`Referential`](../patterns/referential.md)
- **Empirical Predicate Support**: 13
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

- **Certora** (`formal_spec`, `MIT`): `rule revokeRoleEffect(env e, bytes32 role) {` — [source](https://github.com/OpenZeppelin/openzeppelin-contracts/blob/c00c43cc5acdfaff1c65428f7bf63e0e0c6315cf/fv/specs/AccessControlDefaultAdminRules.spec#L84)
- **Certora** (`formal_spec`, `MIT`): `rule revokeRoleEffect(env e, bytes32 role) {` — [source](https://github.com/OpenZeppelin/openzeppelin-contracts/blob/c00c43cc5acdfaff1c65428f7bf63e0e0c6315cf/fv/specs/AccessControl.spec#L67)
- **Certora** (`formal_spec`, `MIT`): `rule grantRoleEffect(env e, bytes32 role) {` — [source](https://github.com/OpenZeppelin/openzeppelin-contracts/blob/c00c43cc5acdfaff1c65428f7bf63e0e0c6315cf/fv/specs/AccessControl.spec#L37)

## No Privilege Escalation (`auth.no_privilege_escalation`)

- **Structural Pattern**: [`Bounded`](../patterns/bounded.md)
- **Empirical Predicate Support**: 209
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
- **Certora** (`formal_spec`, `MIT`): `rule acceptOwnership(env e) {` — [source](https://github.com/OpenZeppelin/openzeppelin-contracts/blob/c00c43cc5acdfaff1c65428f7bf63e0e0c6315cf/fv/specs/Ownable2Step.spec#L50)
- **Certora** (`formal_spec`, `MIT`): `rule transferOwnership(env e) {` — [source](https://github.com/OpenZeppelin/openzeppelin-contracts/blob/c00c43cc5acdfaff1c65428f7bf63e0e0c6315cf/fv/specs/Ownable2Step.spec#L13)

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
- **Empirical Predicate Support**: 29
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

- **Rust** (`runtime_guard`, `Apache-2.0`): `!x.is_locked()` — [source](https://github.com/FuelLabs/sway/blob/2ce2b31118efa701fb21c1c2e2a4ad9f32ba5e9c/forc-util/src/fs_locking.rs#L242)
- **Rust** (`runtime_guard`, `Apache-2.0`): `!x.is_locked()` — [source](https://github.com/FuelLabs/sway/blob/2ce2b31118efa701fb21c1c2e2a4ad9f32ba5e9c/forc-util/src/fs_locking.rs#L199)
- **Rust** (`runtime_guard`, `Apache-2.0`): `!x.is_locked()` — [source](https://github.com/FuelLabs/sway/blob/2ce2b31118efa701fb21c1c2e2a4ad9f32ba5e9c/forc-util/src/fs_locking.rs#L215)

## Footprint Frame Isolation (`core.frame_isolation`)

- **Structural Pattern**: [`Frame`](../patterns/frame.md)
- **Empirical Predicate Support**: 137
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

### Empirical GitHub Evidence

- **Dafny** (`formal_spec`, `UNKNOWN`): `requires goodPreAndLegalChanges(running) ensures inv2() && inv() {` — [source](https://github.com/dafny-lang/dafny/blob/79e2ec8658bd340c742f434d93af1a19de58317b/Source/IntegrationTests/TestFiles/LitTests/LitTest/concurrency/12-MutexLifetime-short.dfy#L702)
- **Dafny** (`formal_spec`, `UNKNOWN`): `requires goodPreAndLegalChanges(running) ensures inv2() && inv() {}` — [source](https://github.com/dafny-lang/dafny/blob/79e2ec8658bd340c742f434d93af1a19de58317b/Source/IntegrationTests/TestFiles/LitTests/LitTest/concurrency/08-CounterNoTermination.dfy#L471)
- **Dafny** (`formal_spec`, `UNKNOWN`): `requires goodPreAndLegalChanges(running) ensures inv2() && inv() {}` — [source](https://github.com/dafny-lang/dafny/blob/79e2ec8658bd340c742f434d93af1a19de58317b/Source/IntegrationTests/TestFiles/LitTests/LitTest/concurrency/07-CounterThreadOwnership.dfy#L693)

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

