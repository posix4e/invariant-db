# Domain: Auth, RBAC & Multi-Tenancy (`auth`)

- **Primary Lean 4 Module**: `InvariantDB.Domains.Auth`
- **Canonical Invariants**: 6

## Revoked Capability Exclusion (`auth.capability_revocation`)

- **Structural Pattern**: [`Referential`](../patterns/referential.md)
- **Empirical Predicate Support**: 0
- **Summary**: Revoked capabilities, sessions, or tokens never remain in the active authorization set.
- **Formal Sketch**: `IsInvariant (Example.tokenSystem).toTransitionSystem (CapabilityRevocation (fun s => {c | s.active c = true}) (fun s => {c | s.revoked c = true}))`
- **Verified Lean 4 Symbols**: `InvariantDB.Domains.Auth.CapabilityRevocation`, `InvariantDB.Domains.Auth.Example.token_nonvacuous`, `InvariantDB.Domains.Auth.Example.token_rejects_reissue`, `InvariantDB.Domains.Auth.Example.token_revocation`, `InvariantDB.Domains.Auth.Example.token_revocation_permanent`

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
- reject issuing a token id that is in the revoked set
- remove from active set upon revocation

## No Privilege Escalation (`auth.no_privilege_escalation`)

- **Structural Pattern**: [`Bounded`](../patterns/bounded.md)
- **Empirical Predicate Support**: 14
- **Summary**: Effective privileges of every principal stay within their declared role or tenant ceiling.
- **Formal Sketch**: `IsInvariant (Example.rbacSystem).toTransitionSystem (NoPrivilegeEscalation Example.rbacEffective Example.rbacCeiling)`
- **Verified Lean 4 Symbols**: `InvariantDB.Domains.Auth.Example.rbacSpec`, `InvariantDB.Domains.Auth.Example.rbac_no_escalation`, `InvariantDB.Domains.Auth.Example.rbac_no_privilege_escalation`, `InvariantDB.Domains.Auth.Example.rbac_nonvacuous`, `InvariantDB.Domains.Auth.Example.rbac_rejects_above_ceiling`, `InvariantDB.Domains.Auth.NoPrivilegeEscalation`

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
- only an existing admin of the tenant may grant or revoke

### Empirical GitHub Evidence

- **Certora** (`formal_spec`, `MIT`): `rule beginDefaultAdminTransfer: assert success <=> e.msg.sender == defaultAdmin()` — [source](https://github.com/OpenZeppelin/openzeppelin-contracts/blob/c00c43cc5acdfaff1c65428f7bf63e0e0c6315cf/fv/specs/AccessControlDefaultAdminRules.spec#L282)
- **Certora** (`formal_spec`, `MIT`): `rule rollbackDefaultAdminDelay: assert success <=> e.msg.sender == defaultAdmin()` — [source](https://github.com/OpenZeppelin/openzeppelin-contracts/blob/c00c43cc5acdfaff1c65428f7bf63e0e0c6315cf/fv/specs/AccessControlDefaultAdminRules.spec#L459)
- **Certora** (`formal_spec`, `MIT`): `rule cancelDefaultAdminTransfer: assert success <=> e.msg.sender == defaultAdmin()` — [source](https://github.com/OpenZeppelin/openzeppelin-contracts/blob/c00c43cc5acdfaff1c65428f7bf63e0e0c6315cf/fv/specs/AccessControlDefaultAdminRules.spec#L363)

## Multi-Tenant State Isolation (`auth.tenant_isolation`)

- **Structural Pattern**: [`Frame`](../patterns/frame.md)
- **Empirical Predicate Support**: 0
- **Summary**: Tenant-scoped actions leave every other tenant's permissions and state untouched.
- **Formal Sketch**: `TenantIsolation (Example.rbacSystem).toTransitionSystem Example.rbacTouched (fun s t => s.isAdmin t)`
- **Verified Lean 4 Symbols**: `InvariantDB.Domains.Auth.Example.rbac_ceiling_unchanged`, `InvariantDB.Domains.Auth.Example.rbac_tenant_isolation`, `InvariantDB.Domains.Auth.Example.rbac_tenant_state_isolated`, `InvariantDB.Domains.Auth.TenantIsolation`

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
- **Empirical Predicate Support**: 0
- **Summary**: At most one principal holds or owns a resource at any reachable state.
- **Formal Sketch**: `IsInvariant (Example.leaseSystem).toTransitionSystem (Exclusive Example.leaseHolds)`
- **Verified Lean 4 Symbols**: `InvariantDB.Core.Patterns.Example.lease_exclusive`, `InvariantDB.Core.Patterns.Example.lease_nonvacuous`, `InvariantDB.Core.Patterns.Example.lease_rejects_second_holder`, `InvariantDB.Core.Patterns.Exclusive`

### When to Use (Trigger Signals)
- [ ] `owner`
- [ ] `holder`
- [ ] `lease`
- [ ] `lock`
- [ ] `exclusive`

### Common Exceptions
- shared read locks vs exclusive write locks

### Inductive Helpers
- acquire checks unheld precondition
- release only by the current holder

## Footprint Frame Isolation (`core.frame_isolation`)

- **Structural Pattern**: [`Frame`](../patterns/frame.md)
- **Empirical Predicate Support**: 70
- **Summary**: Transitions only mutate keys inside the action's declared touched footprint.
- **Formal Sketch**: `Frame (Example.leaseSystem).toTransitionSystem Example.leaseTouched Example.leaseHolders`
- **Verified Lean 4 Symbols**: `InvariantDB.Core.Patterns.Example.lease_frame`, `InvariantDB.Core.Patterns.Frame`, `InvariantDB.Core.Patterns.NonNegative.isInductive_of_frame`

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

- **Certora** (`formal_spec`, `MIT`): `rule burn: assert balanceOf(other) != otherBalanceBefore => other == from` — [source](https://github.com/OpenZeppelin/openzeppelin-contracts/blob/c00c43cc5acdfaff1c65428f7bf63e0e0c6315cf/fv/specs/ERC20.spec#L192)
- **Certora** (`formal_spec`, `MIT`): `rule depositFor: assert balanceOf(other) != otherBalanceBefore => other == receiver` — [source](https://github.com/OpenZeppelin/openzeppelin-contracts/blob/c00c43cc5acdfaff1c65428f7bf63e0e0c6315cf/fv/specs/ERC20Wrapper.spec#L140)
- **Certora** (`formal_spec`, `MIT`): `rule recover: assert balanceOf(other) != otherBalanceBefore => other == receiver` — [source](https://github.com/OpenZeppelin/openzeppelin-contracts/blob/c00c43cc5acdfaff1c65428f7bf63e0e0c6315cf/fv/specs/ERC20Wrapper.spec#L235)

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

