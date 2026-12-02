/-
Copyright (c) 2026 Alex Newman. All rights reserved.
Released under MIT license as described in the file LICENSE.
-/

namespace InvariantDB.Core

/-- A labeled state transition system over `State` and action type `Act`. -/
structure TransitionSystem (State : Type*) (Act : Type*) where
  /-- Predicate characterizing valid initial states. -/
  init : State → Prop
  /-- Transition relation `step a s s'` from `s` to `s'` under action `a`. -/
  step : Act → State → State → Prop

/-- States reachable from an initial state in zero or more steps. -/
inductive Reachable {State Act : Type*} (ts : TransitionSystem State Act) : State → Prop
  | init {s : State} : ts.init s → Reachable ts s
  | step {a : Act} {s s' : State} : Reachable ts s → ts.step a s s' → Reachable ts s'

/-- A state predicate `P` is an invariant if it holds on every reachable state. -/
def IsInvariant {State Act : Type*} (ts : TransitionSystem State Act) (P : State → Prop) : Prop :=
  ∀ s, ts.Reachable s → P s

/-- A predicate `P` is inductive if it holds initially and is preserved by every step. -/
structure IsInductive {State Act : Type*} (ts : TransitionSystem State Act) (P : State → Prop) :
    Prop where
  init_holds : ∀ s, ts.init s → P s
  step_preserves : ∀ a s s', P s → ts.step a s s' → P s'

/-- Every inductive predicate is an invariant. -/
theorem IsInductive.isInvariant {State Act : Type*} {ts : TransitionSystem State Act}
    {P : State → Prop} (hind : ts.IsInductive P) : ts.IsInvariant P := by
  intro s hreach
  induction hreach with
  | init hs => exact hind.init_holds _ hs
  | step _ hstep ih => exact hind.step_preserves _ _ _ ih hstep

/-- Conjunction of two inductive predicates is inductive. -/
theorem IsInductive.and {State Act : Type*} {ts : TransitionSystem State Act}
    {P Q : State → Prop} (hP : ts.IsInductive P) (hQ : ts.IsInductive Q) :
    ts.IsInductive (fun s => P s ∧ Q s) where
  init_holds s hs := ⟨hP.init_holds s hs, hQ.init_holds s hs⟩
  step_preserves a s s' hPQ hstep :=
    ⟨hP.step_preserves a s s' hPQ.1 hstep, hQ.step_preserves a s s' hPQ.2 hstep⟩

/-- Prove a non-inductive invariant `P` by finding a stronger inductive predicate `Q`. -/
theorem isInvariant_of_strengthening {State Act : Type*} {ts : TransitionSystem State Act}
    {P Q : State → Prop} (hind : ts.IsInductive Q) (himpl : ∀ s, Q s → P s) :
    ts.IsInvariant P :=
  fun s hreach => himpl s (hind.isInvariant s hreach)

end InvariantDB.Core
