/-
Copyright (c) 2026 Alex Newman. All rights reserved.
Released under MIT license as described in the file LICENSE.
-/

module

public import Mathlib.Data.Set.Basic
public import InvariantDB.Core.Patterns

@[expose] public section

namespace InvariantDB.Domains.Workflow

open InvariantDB.Core

universe u v w

/-- Every executed transition follows an edge of the permitted transition relation `legal`. -/
def LegalTransitions {State : Type u} {Act : Type v} {Stage : Type w}
    (ts : TransitionSystem State Act) (stage : State → Stage) (legal : Stage → Stage → Prop) :
    Prop :=
  ∀ a s s', ts.step a s s' → stage s' = stage s ∨ legal (stage s) (stage s')

/-- Terminal states are absorbing: once in `terminal`, no step changes the stage. -/
def TerminalAbsorbing {State : Type u} {Act : Type v} {Stage : Type w}
    (ts : TransitionSystem State Act) (stage : State → Stage) (terminal : Set Stage) : Prop :=
  ∀ a s s', ts.step a s s' → stage s ∈ terminal → stage s' = stage s

/-- Trace-level absorption: once an execution is in a terminal stage, it stays in that stage. -/
theorem TerminalAbsorbing.execution {State : Type u} {Act : Type v} {Stage : Type w}
    {ts : TransitionSystem State Act} {stage : State → Stage} {terminal : Set Stage}
    (habs : TerminalAbsorbing ts stage terminal) {s s' : State} {acts : List Act}
    (h : Execution ts s acts s') (hterm : stage s ∈ terminal) : stage s' = stage s := by
  induction h with
  | nil _ => rfl
  | cons hstep _ ih =>
      have h₁ := habs _ _ _ hstep hterm
      rw [← h₁]
      exact ih (h₁ ▸ hterm)

/-- Workflow progress is monotonic with respect to a stage rank function. -/
def MonotonicProgress {State : Type u} {Act : Type v} {V : Type w} [LE V]
    (ts : TransitionSystem State Act) (rank : State → V) : Prop :=
  Patterns.Monotonic ts rank

/-- Retrying action `a` immediately after `a` does not alter state. -/
def IdempotentRetry {State : Type u} {Act : Type v}
    (ts : TransitionSystem State Act) (a : Act) : Prop :=
  Patterns.Idempotent ts a

/-- Composite specification bundle for finite-stage workflows and state machines. -/
structure WorkflowSpec {State : Type u} {Act : Type v} (Stage : Type w)
    (ts : TransitionSystem State Act) where
  stage : State → Stage
  rank : State → Nat
  legal : Stage → Stage → Prop
  terminal : Set Stage
  legalOnly : LegalTransitions ts stage legal
  absorbing : TerminalAbsorbing ts stage terminal
  monotonic : MonotonicProgress ts rank

/-! ### Worked Example: Order Fulfillment Workflow -/

namespace Example

/-- Lifecycle stages of an order. -/
inductive OrderStage where
  | created
  | paid
  | shipped
  | cancelled
  deriving DecidableEq

/-- Numeric progress rank. The terminal stages are `shipped` (rank 2) and `cancelled` (rank 3).
No edge connects the two; ranks only need to be non-decreasing along legal edges. -/
def stageRank : OrderStage → Nat
  | .created => 0
  | .paid => 1
  | .shipped => 2
  | .cancelled => 3

/-- Order state: the current lifecycle stage. -/
structure OrderState where
  stage : OrderStage
  deriving DecidableEq

/-- Actions driven by payment/shipping/cancellation events. -/
inductive OrderAct where
  | payWebhook
  | ship
  | cancel
  deriving DecidableEq

/-- Executable order transition system. Duplicate deliveries of `payWebhook`, `ship` and
`cancel` are accepted as no-ops in the stage they lead to, so steps remain enabled in the
terminal stages `shipped` and `cancelled`; every other action is rejected there. -/
def orderExec (s : OrderState) (a : OrderAct) : Option OrderState :=
  match a, s.stage with
  | .payWebhook, .created => some { stage := .paid }
  | .payWebhook, .paid => some s  -- idempotent retry
  | .ship, .paid => some { stage := .shipped }
  | .ship, .shipped => some s  -- idempotent retry in a terminal stage
  | .cancel, .created => some { stage := .cancelled }
  | .cancel, .cancelled => some s  -- idempotent retry in a terminal stage
  | _, _ => none

/-- Order fulfillment transition system. -/
def orderSystem : FuncSystem OrderState OrderAct where
  init s := s.stage = .created
  exec := orderExec

/-- The permitted stage edges of the order workflow. -/
inductive OrderLegal : OrderStage → OrderStage → Prop where
  | pay : OrderLegal .created .paid
  | ship : OrderLegal .paid .shipped
  | cancel : OrderLegal .created .cancelled

/-- The terminal stages of the order workflow. -/
def orderTerminal : Set OrderStage :=
  {OrderStage.shipped, OrderStage.cancelled}

/-- Every step either keeps the stage or follows one of the three legal edges. -/
theorem order_legal_transitions :
    LegalTransitions orderSystem.toTransitionSystem (fun s => s.stage) OrderLegal := by
  intro a s s' hstep
  dsimp [FuncSystem.toTransitionSystem, orderSystem, orderExec] at hstep
  cases a <;> cases hst : s.stage <;> simp [hst] at hstep <;> subst hstep
  · refine Or.inr ?_
    dsimp only
    rw [hst]
    exact OrderLegal.pay
  · exact Or.inl rfl
  · refine Or.inr ?_
    dsimp only
    rw [hst]
    exact OrderLegal.ship
  · exact Or.inl rfl
  · refine Or.inr ?_
    dsimp only
    rw [hst]
    exact OrderLegal.cancel
  · exact Or.inl rfl

/-- Order rank never decreases across valid transitions. -/
theorem order_monotonic_progress :
    MonotonicProgress orderSystem.toTransitionSystem (fun s => stageRank s.stage) := by
  intro a s s' hstep
  dsimp [FuncSystem.toTransitionSystem, orderSystem, orderExec] at hstep
  cases a <;> cases hst : s.stage <;> simp [hst] at hstep <;> subst hstep <;>
    simp [stageRank, hst]

/-- Terminal stages (`shipped` and `cancelled`) never leave their stage. Steps are enabled in
both terminal stages (see `order_terminal_retry_enabled`), so this is not vacuous. -/
theorem order_terminal_absorbing :
    TerminalAbsorbing orderSystem.toTransitionSystem (fun s => s.stage) orderTerminal := by
  intro a s s' hstep hterm
  dsimp [FuncSystem.toTransitionSystem, orderSystem, orderExec] at hstep
  cases a <;> cases hst : s.stage <;> simp [orderTerminal, hst] at hterm hstep <;> subst hstep <;>
    rfl

/-- Both terminal stages are reachable and still accept a step there (the duplicate-delivery
retry), so the hypotheses of `order_terminal_absorbing` are jointly satisfiable. -/
theorem order_terminal_retry_enabled :
    (Reachable orderSystem.toTransitionSystem ⟨.shipped⟩ ∧
      orderSystem.toTransitionSystem.step .ship ⟨.shipped⟩ ⟨.shipped⟩) ∧
    (Reachable orderSystem.toTransitionSystem ⟨.cancelled⟩ ∧
      orderSystem.toTransitionSystem.step .cancel ⟨.cancelled⟩ ⟨.cancelled⟩) := by
  have h0 : Reachable orderSystem.toTransitionSystem ⟨.created⟩ := Reachable.init rfl
  have h1 : Reachable orderSystem.toTransitionSystem ⟨.paid⟩ :=
    Reachable.step (a := OrderAct.payWebhook) h0 rfl
  have h2 : Reachable orderSystem.toTransitionSystem ⟨.shipped⟩ :=
    Reachable.step (a := OrderAct.ship) h1 rfl
  have h3 : Reachable orderSystem.toTransitionSystem ⟨.cancelled⟩ :=
    Reachable.step (a := OrderAct.cancel) h0 rfl
  exact ⟨⟨h2, rfl⟩, ⟨h3, rfl⟩⟩

/-- Actions that would move an order out of a terminal stage are rejected. -/
theorem order_terminal_rejects_exit :
    orderExec ⟨.shipped⟩ .cancel = none ∧ orderExec ⟨.shipped⟩ .payWebhook = none ∧
    orderExec ⟨.cancelled⟩ .ship = none ∧ orderExec ⟨.cancelled⟩ .payWebhook = none :=
  ⟨rfl, rfl, rfl, rfl⟩

/-- The order example satisfies the whole `WorkflowSpec` bundle. -/
def orderWorkflowSpec : WorkflowSpec OrderStage orderSystem.toTransitionSystem where
  stage := fun s => s.stage
  rank := fun s => stageRank s.stage
  legal := OrderLegal
  terminal := orderTerminal
  legalOnly := order_legal_transitions
  absorbing := order_terminal_absorbing
  monotonic := order_monotonic_progress

/-- Non-vacuity: paying a freshly created order really advances its stage. -/
theorem order_nonvacuous : NonVacuous orderSystem.toTransitionSystem :=
  ⟨⟨.created⟩, .payWebhook, ⟨.paid⟩, Reachable.init rfl, rfl, by decide⟩

/-- Retrying `payWebhook` is idempotent. -/
theorem order_pay_idempotent :
    IdempotentRetry orderSystem.toTransitionSystem .payWebhook := by
  intro s s₁ s₂ h₁ h₂
  dsimp [FuncSystem.toTransitionSystem, orderSystem, orderExec] at h₁ h₂
  cases hst : s.stage <;> simp [hst] at h₁
  · subst h₁
    simp at h₂
    exact h₂.symm
  · subst h₁
    simp [hst] at h₂
    exact h₂.symm

/-- Every order action is idempotent: an immediate retry of any accepted action is a no-op. -/
theorem order_all_idempotent (a : OrderAct) :
    IdempotentRetry orderSystem.toTransitionSystem a := by
  intro s s₁ s₂ h₁ h₂
  dsimp [FuncSystem.toTransitionSystem, orderSystem, orderExec] at h₁ h₂
  cases a <;> cases hst : s.stage <;> simp [hst] at h₁ <;> subst h₁ <;> simp [hst] at h₂ <;>
    exact h₂.symm

end Example

end InvariantDB.Domains.Workflow
