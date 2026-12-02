/-
Copyright (c) 2026 Alex Newman. All rights reserved.
Released under MIT license as described in the file LICENSE.
-/

module

public import Mathlib.Algebra.Group.Defs
public import Mathlib.Data.Set.Basic
public import Mathlib.Data.Set.BooleanAlgebra
public import Mathlib.Order.Disjoint
public import InvariantDB.Core.TransitionSystem

@[expose] public section

namespace InvariantDB.Core.Patterns

universe u v w z r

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

/-- Pointwise sum of two conserved measures is conserved. -/
theorem Conserved.add {State : Type u} {Act : Type v} {M : Type w} [Add M]
    {ts : TransitionSystem State Act} {m₁ m₂ : State → M}
    (h₁ : Conserved ts m₁) (h₂ : Conserved ts m₂) :
    Conserved ts (fun s => m₁ s + m₂ s) := by
  intro a s s' hstep
  dsimp only
  rw [h₁ a s s' hstep, h₂ a s s' hstep]

/-- Pointwise difference of two conserved measures is conserved. -/
theorem Conserved.sub {State : Type u} {Act : Type v} {M : Type w} [Sub M]
    {ts : TransitionSystem State Act} {m₁ m₂ : State → M}
    (h₁ : Conserved ts m₁) (h₂ : Conserved ts m₂) :
    Conserved ts (fun s => m₁ s - m₂ s) := by
  intro a s s' hstep
  dsimp only
  rw [h₁ a s s' hstep, h₂ a s s' hstep]

/-- Scalar multiple of a conserved measure is conserved. -/
theorem Conserved.smul {State : Type u} {Act : Type v} {R : Type r} {M : Type w} [SMul R M]
    {ts : TransitionSystem State Act} (c : R) {m : State → M} (h : Conserved ts m) :
    Conserved ts (fun s => c • m s) := by
  intro a s s' hstep
  dsimp only
  rw [h a s s' hstep]

/-- Any function applied to a conserved measure remains conserved. -/
theorem Conserved.comp {State : Type u} {Act : Type v} {M : Type w} {N : Type z}
    {ts : TransitionSystem State Act} (f : M → N) {m : State → M} (h : Conserved ts m) :
    Conserved ts (fun s => f (m s)) := by
  intro a s s' hstep
  dsimp only
  rw [h a s s' hstep]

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

/-- Inductive helper: `NonNegative` is preserved when `Frame` holds and touched non-exempt keys stay `≥ 0`. -/
theorem NonNegative.isInductive_of_frame {State : Type u} {Act : Type v} {Key : Type w} {V : Type z}
    [Zero V] [LE V] {ts : TransitionSystem State Act} {exempt : Set Key}
    {touched : Act → Set Key} {val : State → Key → V}
    (hframe : Frame ts touched val)
    (hinit : ∀ s, ts.init s → NonNegative exempt val s)
    (htouched : ∀ a s s', NonNegative exempt val s → ts.step a s s' →
      ∀ k, k ∈ touched a → k ∉ exempt → 0 ≤ val s' k) :
    IsInductive ts (NonNegative exempt val) where
  init_holds := hinit
  step_preserves a s s' hnn hstep k hk := by
    by_cases hmem : k ∈ touched a
    · exact htouched a s s' hnn hstep k hmem hk
    · rw [hframe a s s' hstep k hmem]
      exact hnn k hk

/-- Any conserved measure bounded initially remains bounded on all reachable states. -/
theorem Bounded.of_conserved {State : Type u} {Act : Type v} {V : Type w} [LE V]
    {ts : TransitionSystem State Act} {lo hi : V} {measure : State → V}
    (hcons : Conserved ts measure)
    (hinit : ∀ s, ts.init s → Bounded lo hi measure s) :
    IsInvariant ts (Bounded lo hi measure) := by
  apply IsInductive.isInvariant
  exact
    { init_holds := hinit
      step_preserves := fun a s s' hb hstep => by
        dsimp [Bounded] at hb ⊢
        rw [hcons a s s' hstep]
        exact hb }

/-- Transitions never decrease `measure`. -/
def Monotonic {State : Type u} {Act : Type v} {V : Type w} [LE V]
    (ts : TransitionSystem State Act) (measure : State → V) : Prop :=
  ∀ a s s', ts.step a s s' → measure s ≤ measure s'

/-- A monotonic measure stays above an initial lower bound `c` on all reachable states. -/
theorem Monotonic.reachable_lower_bound {State : Type u} {Act : Type v} {V : Type w} [Preorder V]
    {ts : TransitionSystem State Act} {measure : State → V}
    (hmono : Monotonic ts measure) (c : V) (hinit : ∀ s, ts.init s → c ≤ measure s) :
    IsInvariant ts (fun s => c ≤ measure s) := by
  apply IsInductive.isInvariant
  exact
    { init_holds := hinit
      step_preserves := fun a s s' hs hstep => le_trans hs (hmono a s s' hstep) }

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
