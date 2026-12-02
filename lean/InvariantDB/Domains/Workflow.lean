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

/-- Numeric progress rank (`cancelled` is terminal at rank 3 alongside `shipped`). -/
def stageRank : OrderStage → Nat
  | .created => 0
  | .paid => 1
  | .shipped => 2
  | .cancelled => 3

/-- Order state including idempotency tracking for duplicate webhook retries. -/
structure OrderState where
  stage : OrderStage
  deriving DecidableEq

/-- Actions driven by payment/shipping/cancellation events. -/
inductive OrderAct where
  | payWebhook
  | ship
  | cancel
  deriving DecidableEq

/-- Executable order transition system with idempotent `payWebhook` retry. -/
def orderExec (s : OrderState) (a : OrderAct) : Option OrderState :=
  match a, s.stage with
  | .payWebhook, .created => some { stage := .paid }
  | .payWebhook, .paid => some s  -- idempotent retry
  | .ship, .paid => some { stage := .shipped }
  | .cancel, .created => some { stage := .cancelled }
  | _, _ => none

/-- Order fulfillment transition system. -/
def orderSystem : FuncSystem OrderState OrderAct where
  init s := s.stage = .created
  exec := orderExec

/-- Order rank never decreases across valid transitions. -/
theorem order_monotonic_progress :
    MonotonicProgress orderSystem.toTransitionSystem (fun s => stageRank s.stage) := by
  intro a s s' hstep
  dsimp [FuncSystem.toTransitionSystem, orderSystem, orderExec] at hstep
  cases a <;> cases hst : s.stage <;> simp [hst] at hstep <;> subst hstep <;>
    simp [stageRank, hst]

/-- Terminal stages (`shipped` and `cancelled`) never leave their stage. -/
theorem order_terminal_absorbing :
    TerminalAbsorbing orderSystem.toTransitionSystem (fun s => s.stage)
      {OrderStage.shipped, OrderStage.cancelled} := by
  intro a s s' hstep hterm
  dsimp [FuncSystem.toTransitionSystem, orderSystem, orderExec] at hstep
  cases a <;> cases hst : s.stage <;> simp [hst] at hterm hstep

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

end Example

end InvariantDB.Domains.Workflow
