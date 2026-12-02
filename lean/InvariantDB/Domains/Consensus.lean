/-
Copyright (c) 2026 Alex Newman. All rights reserved.
Released under MIT license as described in the file LICENSE.
-/

module

public import Mathlib.Data.Finset.Card
public import Mathlib.Data.Fintype.Card
public import InvariantDB.Core.Patterns

@[expose] public section

namespace InvariantDB.Domains.Consensus

open InvariantDB.Core

universe u v w

/-- Strict-majority quorum intersection over a finite node universe using `Finset` cardinality. -/
theorem quorum_intersection {Node : Type u} [Fintype Node] [DecidableEq Node]
    {q₁ q₂ : Finset Node}
    (hq₁ : Fintype.card Node < 2 * q₁.card)
    (hq₂ : Fintype.card Node < 2 * q₂.card) :
    (q₁ ∩ q₂).Nonempty := by
  by_contra h_empty
  rw [Finset.not_nonempty_iff_eq_empty] at h_empty
  have hdisj : Disjoint q₁ q₂ := Finset.disjoint_iff_inter_eq_empty.mpr h_empty
  have hunion : (q₁ ∪ q₂).card = q₁.card + q₂.card := Finset.card_union_of_disjoint hdisj
  have hle : (q₁ ∪ q₂).card ≤ Fintype.card Node := Finset.card_le_univ _
  omega

/-- Agreement: no two distinct values are simultaneously decided in state `s`. -/
def Agreement {State : Type u} {Val : Type v} (decided : State → Set Val) (s : State) : Prop :=
  ∀ v₁ v₂, v₁ ∈ decided s → v₂ ∈ decided s → v₁ = v₂

/-- Validity: every decided value must come from the set of proposed values. -/
def Validity {State : Type u} {Val : Type v} (decided proposed : State → Set Val) (s : State) :
    Prop :=
  Patterns.Referential decided proposed s

/-- Monotonic epochs or terms across every protocol step. -/
def MonotonicEpoch {State : Type u} {Act : Type v} {Epoch : Type w} [LE Epoch]
    (ts : TransitionSystem State Act) (epoch : State → Epoch) : Prop :=
  Patterns.Monotonic ts epoch

/-- Kondo (OSDI '24) Message Regular Invariant: received messages were previously sent. -/
def MessageInvariant {State : Type u} {Msg : Type v}
    (received sent : State → Set Msg) (s : State) : Prop :=
  Patterns.Referential received sent s

/-- Kondo (OSDI '24) Monotonicity Regular Invariant: local monotonic counter/epoch. -/
def MonotonicityInvariant {State : Type u} {Act : Type v} {V : Type w} [LE V]
    (ts : TransitionSystem State Act) (counter : State → V) : Prop :=
  Patterns.Monotonic ts counter

/-- Kondo (OSDI '24) Ownership Regular Invariant: each resource has at most one owner. -/
def OwnershipInvariant {State : Type u} {Owner : Type v} {Res : Type w}
    (owns : State → Owner → Res → Prop) (s : State) : Prop :=
  Patterns.Exclusive owns s

/-! ### Worked Example: Majority-Quorum Single-Decree Decision -/

namespace Example

/-- Quorum-backed decision state where each decided value carries a witness majority quorum. -/
structure QuorumState (Node Val : Type) where
  proposed : Set Val
  votes : Node → Option Val
  decided : Set Val

/-- Actions for proposing, voting once, and deciding via a strict majority quorum. -/
inductive QuorumAct (Node Val : Type) where
  | propose (v : Val)
  | castVote (n : Node) (v : Val)
  | decide (v : Val) (q : Finset Node)

/-- Transition relation ensuring each node votes at most once and decisions require a majority quorum. -/
def quorumSystem (Node Val : Type) [Fintype Node] [DecidableEq Node] :
    TransitionSystem (QuorumState Node Val) (QuorumAct Node Val) where
  init s := s.proposed = ∅ ∧ (∀ n, s.votes n = none) ∧ s.decided = ∅
  step a s s' :=
    match a with
    | .propose v =>
        s' = { s with proposed := insert v s.proposed }
    | .castVote n v =>
        v ∈ s.proposed ∧ s.votes n = none ∧
        s' = { s with votes := fun m => if m = n then some v else s.votes m }
    | .decide v q =>
        Fintype.card Node < 2 * q.card ∧ (∀ n ∈ q, s.votes n = some v) ∧
        s' = { s with decided := insert v s.decided }

/-- Inductive strengthening: every decided value has a majority quorum voting for it. -/
def QuorumVotesFor (Node Val : Type) [Fintype Node] (s : QuorumState Node Val) : Prop :=
  ∀ v ∈ s.decided, ∃ q : Finset Node, Fintype.card Node < 2 * q.card ∧ ∀ n ∈ q, s.votes n = some v

/-- Agreement holds on all reachable states via `quorum_intersection` and `isInvariant_of_strengthening`. -/
theorem quorum_agreement (Node Val : Type) [Fintype Node] [DecidableEq Node] :
    IsInvariant (quorumSystem Node Val) (Agreement (fun s => s.decided)) := by
  refine isInvariant_of_strengthening (Q := QuorumVotesFor Node Val) ?_ ?_
  · refine { init_holds := ?_, step_preserves := ?_ }
    · intro s ⟨_, _, hdec⟩ v hv
      rw [hdec] at hv
      cases hv
    · intro a s s' hinv hstep v hv
      cases a with
      | propose v₀ =>
          subst hstep
          exact hinv v hv
      | castVote n v₀ =>
          rcases hstep with ⟨_, hnone, hEq⟩
          subst hEq
          rcases hinv v hv with ⟨q, hmaj, hvotes⟩
          refine ⟨q, hmaj, fun m hm => ?_⟩
          dsimp
          split
          · next hmn =>
              subst hmn
              have hsome := hvotes m hm
              rw [hnone] at hsome
              cases hsome
          · exact hvotes m hm
      | decide v₀ q₀ =>
          rcases hstep with ⟨hmaj, hvotes, hEq⟩
          subst hEq
          dsimp at hv
          rcases Set.mem_insert_iff.mp hv with rfl | hmem
          · exact ⟨q₀, hmaj, hvotes⟩
          · exact hinv v hmem
  · intro s hq v₁ v₂ hv₁ hv₂
    rcases hq v₁ hv₁ with ⟨q₁, hmaj₁, hv₁'⟩
    rcases hq v₂ hv₂ with ⟨q₂, hmaj₂, hv₂'⟩
    rcases quorum_intersection hmaj₁ hmaj₂ with ⟨n, hn⟩
    rcases Finset.mem_inter.mp hn with ⟨hn₁, hn₂⟩
    have e₁ := hv₁' n hn₁
    have e₂ := hv₂' n hn₂
    rw [e₁] at e₂
    injection e₂

end Example

end InvariantDB.Domains.Consensus
