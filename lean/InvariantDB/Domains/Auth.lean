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

/-- Least-privilege check: active permissions only include those granted by held roles. -/
def LeastPrivilege {State : Type u} {Principal : Type v} {Perm : Type w}
    (activePerm grantedPerm : State → Principal → Set Perm) (s : State) : Prop :=
  ∀ p, activePerm s p ⊆ grantedPerm s p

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

/-- Minimal multi-tenant RBAC state mapping `(tenant, user)` to an admin flag. -/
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

end Example

end InvariantDB.Domains.Auth
