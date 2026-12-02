/-
Copyright (c) 2026 Alex Newman. All rights reserved.
Released under MIT license as described in the file LICENSE.
-/

module

public import Mathlib.Data.Set.Basic
public import InvariantDB.Core.Patterns

@[expose] public section

namespace InvariantDB.Domains.Auth

open InvariantDB.Core

universe u v w z

/-- No privilege escalation: a principal's effective privileges stay within the role ceiling. -/
def NoPrivilegeEscalation {State : Type u} {Principal : Type v} {Perm : Type w}
    (effective ceiling : State → Principal → Set Perm) (s : State) : Prop :=
  ∀ p, effective s p ⊆ ceiling s p

/-- Tenant isolation modeled via `Patterns.Frame` over tenant-partitioned state. -/
def TenantIsolation {State : Type u} {Act : Type v} {Tenant : Type w} {Data : Type z}
    (ts : TransitionSystem State Act) (actTenant : Act → Set Tenant)
    (partition : State → Tenant → Data) : Prop :=
  Patterns.Frame ts actTenant partition

/-- Capability revocation: revoked tokens/capabilities are never active. -/
def CapabilityRevocation {State : Type u} {Cap : Type v}
    (active revoked : State → Set Cap) (s : State) : Prop :=
  ∀ c, c ∈ revoked s → c ∉ active s

/-- Least privilege. This is an abbreviation of `NoPrivilegeEscalation`, kept for the reading
"active permissions only include those granted by held roles": the two names denote the same
predicate, with `grantedPerm` playing the role of the ceiling. -/
abbrev LeastPrivilege {State : Type u} {Principal : Type v} {Perm : Type w}
    (activePerm grantedPerm : State → Principal → Set Perm) (s : State) : Prop :=
  NoPrivilegeEscalation activePerm grantedPerm s

/-- Composite specification bundle for multi-tenant RBAC systems. -/
structure RBACSpec {State : Type u} {Act : Type v}
    (Tenant : Type w) (Principal : Type z) (Perm : Type*)
    (ts : TransitionSystem State Act) where
  effective : State → Principal → Set Perm
  ceiling : State → Principal → Set Perm
  tenantState : State → Tenant → (Principal → Set Perm)
  actTenant : Act → Set Tenant
  noEscalation : IsInvariant ts (NoPrivilegeEscalation effective ceiling)
  tenantIsolated : TenantIsolation ts actTenant tenantState

/-! ### Worked Example: Multi-Tenant RBAC with Admin Ceiling -/

namespace Example

/-- Minimal multi-tenant RBAC state mapping `(tenant, user)` to an admin flag. `rbacSystem`
accepts any initial assignment within the ceiling; some admin must be seeded, because only an
existing admin of a tenant can grant or revoke within it. -/
structure RBACState where
  isAdmin : Nat → Nat → Bool
  ceiling : Nat → Nat → Bool

/-- RBAC actions scoped to a single tenant. -/
inductive RBACAct where
  | grantAdmin (tenant actor target : Nat)
  | revokeAdmin (tenant actor target : Nat)

/-- Executable transition enforcing that only an admin within the ceiling may grant admin. -/
def rbacExec (s : RBACState) (a : RBACAct) : Except String RBACState :=
  match a with
  | .grantAdmin t actor target =>
      if s.isAdmin t actor && s.ceiling t target then
        Except.ok
          { s with
            isAdmin := fun t' u => if t' = t && u = target then true else s.isAdmin t' u }
      else
        Except.error "unauthorized or exceeds ceiling"
  | .revokeAdmin t actor target =>
      if s.isAdmin t actor then
        Except.ok
          { s with
            isAdmin := fun t' u => if t' = t && u = target then false else s.isAdmin t' u }
      else
        Except.error "unauthorized"

/-- Executable multi-tenant RBAC transition system. -/
def rbacSystem : ExceptSystem RBACState RBACAct String where
  init s := ∀ t u, s.isAdmin t u = true → s.ceiling t u = true
  exec := rbacExec

/-- Tenant footprint touched by each RBAC action. -/
def rbacTouched : RBACAct → Set Nat
  | .grantAdmin t _ _ => {t}
  | .revokeAdmin t _ _ => {t}

/-- Every reachable state preserves the ceiling (no privilege escalation). -/
theorem rbac_no_escalation :
    IsInvariant rbacSystem.toTransitionSystem
      (fun s => ∀ t u, s.isAdmin t u = true → s.ceiling t u = true) := by
  refine rbacSystem.isInvariant_of_exec ?_ ?_
  · intro s hs
    exact hs
  · intro s a s' hs hstep t u hadmin
    cases a with
    | grantAdmin t₀ actor target =>
        dsimp [rbacSystem, rbacExec] at hstep
        split at hstep
        · next hcond =>
            injection hstep with hEq
            subst hEq
            dsimp at hadmin ⊢
            split at hadmin
            · next hmatch =>
                simp only [Bool.and_eq_true, decide_eq_true_eq] at hcond hmatch
                rw [hmatch.1, hmatch.2]
                exact hcond.2
            · exact hs t u hadmin
        · cases hstep
    | revokeAdmin t₀ actor target =>
        dsimp [rbacSystem, rbacExec] at hstep
        split at hstep
        · injection hstep with hEq
          subst hEq
          dsimp at hadmin ⊢
          split at hadmin
          · cases hadmin
          · exact hs t u hadmin
        · cases hstep

/-- Every RBAC transition leaves all untouched tenants completely unmodified. -/
theorem rbac_tenant_isolation :
    TenantIsolation rbacSystem.toTransitionSystem rbacTouched (fun s t => s.isAdmin t) := by
  intro a s s' hstep t ht
  cases a with
  | grantAdmin t₀ actor target =>
      dsimp [ExceptSystem.toTransitionSystem, rbacSystem, rbacExec] at hstep
      dsimp [rbacTouched, Set.mem_singleton_iff] at ht
      split at hstep
      · injection hstep with hEq
        subst hEq
        funext u
        dsimp
        have hne : (t = t₀) = False := eq_false ht
        simp [hne]
      · cases hstep
  | revokeAdmin t₀ actor target =>
      dsimp [ExceptSystem.toTransitionSystem, rbacSystem, rbacExec] at hstep
      dsimp [rbacTouched, Set.mem_singleton_iff] at ht
      split at hstep
      · injection hstep with hEq
        subst hEq
        funext u
        dsimp
        have hne : (t = t₀) = False := eq_false ht
        simp [hne]
      · cases hstep

/-- Effective privileges of user `u`: the tenants on which `u` currently is admin. -/
def rbacEffective (s : RBACState) (u : Nat) : Set Nat :=
  {t | s.isAdmin t u = true}

/-- Privilege ceiling of user `u`: the tenants on which `u` may ever be admin. -/
def rbacCeiling (s : RBACState) (u : Nat) : Set Nat :=
  {t | s.ceiling t u = true}

/-- Per-tenant slice of the effective privileges, used to state tenant isolation. -/
def rbacTenantState (s : RBACState) (t : Nat) : Nat → Set Nat :=
  fun u => {t' | t' = t ∧ s.isAdmin t u = true}

/-- `NoPrivilegeEscalation` holds on every reachable RBAC state. -/
theorem rbac_no_privilege_escalation :
    IsInvariant rbacSystem.toTransitionSystem (NoPrivilegeEscalation rbacEffective rbacCeiling) :=
  fun s hreach u t ht => rbac_no_escalation s hreach t u ht

/-- Tenant isolation for the per-tenant privilege slices. -/
theorem rbac_tenant_state_isolated :
    TenantIsolation rbacSystem.toTransitionSystem rbacTouched rbacTenantState := by
  intro a s s' hstep t ht
  have h := rbac_tenant_isolation a s s' hstep t ht
  dsimp only at h
  funext u
  dsimp only [rbacTenantState]
  rw [h]

/-- No action changes any ceiling, so the bound that `rbac_no_escalation` enforces is fixed. -/
theorem rbac_ceiling_unchanged (a : RBACAct) (s s' : RBACState)
    (hstep : rbacSystem.toTransitionSystem.step a s s') : s'.ceiling = s.ceiling := by
  cases a with
  | grantAdmin t actor target =>
      dsimp [ExceptSystem.toTransitionSystem, rbacSystem, rbacExec] at hstep
      split at hstep
      · injection hstep with hEq
        subst hEq
        rfl
      · cases hstep
  | revokeAdmin t actor target =>
      dsimp [ExceptSystem.toTransitionSystem, rbacSystem, rbacExec] at hstep
      split at hstep
      · injection hstep with hEq
        subst hEq
        rfl
      · cases hstep

/-- The RBAC example satisfies the whole `RBACSpec` bundle. -/
def rbacSpec : RBACSpec Nat Nat Nat rbacSystem.toTransitionSystem where
  effective := rbacEffective
  ceiling := rbacCeiling
  tenantState := rbacTenantState
  actTenant := rbacTouched
  noEscalation := rbac_no_privilege_escalation
  tenantIsolated := rbac_tenant_state_isolated

/-- Non-vacuity: with user `0` seeded as admin of tenant `0`, granting admin to user `1` is
enabled and really changes the state. -/
theorem rbac_nonvacuous : NonVacuous rbacSystem.toTransitionSystem := by
  refine ⟨⟨fun t u => t == 0 && u == 0, fun _ _ => true⟩, .grantAdmin 0 0 1, _,
    Reachable.init (fun _ _ _ => rfl), rfl, ?_⟩
  intro h
  have h01 := congrFun (congrFun (congrArg RBACState.isAdmin h) 0) 1
  simp at h01

/-- A grant above the target's ceiling is rejected. -/
theorem rbac_rejects_above_ceiling :
    rbacExec ⟨fun t u => t == 0 && u == 0, fun _ u => u == 0⟩ (.grantAdmin 0 0 1) =
      Except.error "unauthorized or exceeds ceiling" :=
  rfl

/-! ### Worked Example: Token Issuance and Revocation -/

/-- Capability tokens: which token ids are active and which have been revoked. -/
structure TokenState where
  active : Nat → Bool
  revoked : Nat → Bool

/-- Token lifecycle actions. -/
inductive TokenAct where
  | issue (c : Nat)
  | revoke (c : Nat)

/-- Executable token step: a revoked token id can never be issued again, and revocation
deactivates the token in the same step. -/
def tokenExec (s : TokenState) (a : TokenAct) : Except String TokenState :=
  match a with
  | .issue c =>
      if s.revoked c then
        Except.error "capability was revoked"
      else
        Except.ok { s with active := fun c' => if c' = c then true else s.active c' }
  | .revoke c =>
      Except.ok
        { active := fun c' => if c' = c then false else s.active c'
          revoked := fun c' => if c' = c then true else s.revoked c' }

/-- Token system starting with no active and no revoked tokens. -/
def tokenSystem : ExceptSystem TokenState TokenAct String where
  init s := ∀ c, s.active c = false ∧ s.revoked c = false
  exec := tokenExec

/-- On every reachable state, no revoked token is active. -/
theorem token_revocation :
    IsInvariant tokenSystem.toTransitionSystem
      (CapabilityRevocation (fun s => {c | s.active c = true}) (fun s => {c | s.revoked c = true})) := by
  refine tokenSystem.isInvariant_of_exec ?_ ?_
  · intro s hs c hrev
    have hfalse := (hs c).2
    have htrue : s.revoked c = true := hrev
    rw [hfalse] at htrue
    cases htrue
  · intro s a s' hinv hstep c hrev hact
    have hrev' : s'.revoked c = true := hrev
    have hact' : s'.active c = true := hact
    cases a with
    | issue c₀ =>
        dsimp [tokenSystem, tokenExec] at hstep
        split at hstep
        · cases hstep
        · next hnot =>
            injection hstep with hEq
            subst hEq
            dsimp only at hrev' hact'
            split at hact'
            · next hc =>
                subst hc
                exact hnot hrev'
            · exact hinv c hrev' hact'
    | revoke c₀ =>
        dsimp [tokenSystem, tokenExec] at hstep
        injection hstep with hEq
        subst hEq
        dsimp only at hrev' hact'
        split at hact'
        · cases hact'
        · next hc =>
            simp only [hc, ↓reduceIte] at hrev'
            exact hinv c hrev' hact'

/-- Revocation is permanent: no step removes a token from the revoked set. -/
theorem token_revocation_permanent (a : TokenAct) (s s' : TokenState) (c : Nat)
    (hstep : tokenSystem.toTransitionSystem.step a s s') (hrev : s.revoked c = true) :
    s'.revoked c = true := by
  cases a with
  | issue c₀ =>
      dsimp [ExceptSystem.toTransitionSystem, tokenSystem, tokenExec] at hstep
      split at hstep
      · cases hstep
      · injection hstep with hEq
        subst hEq
        exact hrev
  | revoke c₀ =>
      dsimp [ExceptSystem.toTransitionSystem, tokenSystem, tokenExec] at hstep
      injection hstep with hEq
      subst hEq
      dsimp only
      split
      · rfl
      · exact hrev

/-- Re-issuing a revoked token is rejected. -/
theorem token_rejects_reissue (s : TokenState) (c : Nat) (hrev : s.revoked c = true) :
    tokenExec s (.issue c) = Except.error "capability was revoked" := by
  simp [tokenExec, hrev]

/-- Non-vacuity: issuing token `7` from the empty state really activates it. -/
theorem token_nonvacuous : NonVacuous tokenSystem.toTransitionSystem := by
  refine ⟨⟨fun _ => false, fun _ => false⟩, .issue 7, _,
    Reachable.init (fun _ => ⟨rfl, rfl⟩), rfl, ?_⟩
  intro h
  have h7 := congrFun (congrArg TokenState.active h) 7
  simp at h7

end Example

end InvariantDB.Domains.Auth
