/-
Copyright (c) 2026 Alex Newman. All rights reserved.
Released under MIT license as described in the file LICENSE.
-/

module

public import Mathlib.Data.Set.Basic
public import Mathlib.Data.Set.BooleanAlgebra
public import Mathlib.Order.Disjoint
public import InvariantDB.Core.TransitionSystem

@[expose] public section

namespace InvariantDB.Core.Patterns

universe u v w z

/-- Every transition preserves `measure`. -/
def Conserved {State : Type u} {Act : Type v} {M : Type w}
    (ts : TransitionSystem State Act) (measure : State → M) : Prop :=
  ∀ a s s', ts.step a s s' → measure s' = measure s

/-- If `measure` is conserved across steps and equals `c` initially, it equals `c` on all reachable states. -/
theorem Conserved.const_on_reachable {State : Type u} {Act : Type v} {M : Type w}
    {ts : TransitionSystem State Act} {measure : State → M}
    (hcons : Conserved ts measure) (c : M) (hinit : ∀ s, ts.init s → measure s = c) :
    IsInvariant ts (fun s => measure s = c) := by
  apply IsInductive.isInvariant
  exact
    { init_holds := hinit
      step_preserves := fun a s s' hs hstep => (hcons a s s' hstep).trans hs }

/-- Values for all non-exempt keys remain non-negative in state `s`. -/
def NonNegative {State : Type u} {Key : Type v} {V : Type w} [Zero V] [LE V]
    (exempt : Set Key) (val : State → Key → V) (s : State) : Prop :=
  ∀ k, k ∉ exempt → 0 ≤ val s k

/-- A state measure stays within closed bounds `[lo, hi]`. -/
def Bounded {State : Type u} {V : Type v} [LE V] (lo hi : V) (measure : State → V)
    (s : State) : Prop :=
  lo ≤ measure s ∧ measure s ≤ hi

/-- Frame condition: transitions leave every key outside `touched a` unchanged. -/
def Frame {State : Type u} {Act : Type v} {Key : Type w} {V : Type z}
    (ts : TransitionSystem State Act) (touched : Act → Set Key) (proj : State → Key → V) : Prop :=
  ∀ a s s', ts.step a s s' → ∀ k, k ∉ touched a → proj s' k = proj s k

/-- Transitions never decrease `measure`. -/
def Monotonic {State : Type u} {Act : Type v} {V : Type w} [LE V]
    (ts : TransitionSystem State Act) (measure : State → V) : Prop :=
  ∀ a s s', ts.step a s s' → measure s ≤ measure s'

/-- Mutual exclusion: each resource `r` is held by at most one principal in state `s`. -/
def Exclusive {State : Type u} {Principal : Type v} {Res : Type w}
    (holds : State → Principal → Res → Prop) (s : State) : Prop :=
  ∀ r p₁ p₂, holds s p₁ r → holds s p₂ r → p₁ = p₂

/-- Repeating action `a` immediately after executing `a` produces no further state change. -/
def Idempotent {State : Type u} {Act : Type v} (ts : TransitionSystem State Act) (a : Act) :
    Prop :=
  ∀ s s₁ s₂, ts.step a s s₁ → ts.step a s₁ s₂ → s₂ = s₁

/-- Referential integrity: all referenced keys belong to the valid set in state `s`. -/
def Referential {State : Type u} {Ref : Type v} (refs valid : State → Set Ref) (s : State) :
    Prop :=
  refs s ⊆ valid s

/-- Disjoint allocation: distinct owners hold disjoint resource sets in state `s`. -/
def DisjointAlloc {State : Type u} {Owner : Type v} {Res : Type w}
    (alloc : State → Owner → Set Res) (s : State) : Prop :=
  ∀ o₁ o₂, o₁ ≠ o₂ → Disjoint (alloc s o₁) (alloc s o₂)

/-- Codec round-trip: decoding an encoded value recovers the original value. -/
def RoundTrip {A : Type u} {B : Type v} (encode : A → B) (decode : B → Option A) : Prop :=
  ∀ a, decode (encode a) = some a

end InvariantDB.Core.Patterns
