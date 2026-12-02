/-
Copyright (c) 2026 Alex Newman. All rights reserved.
Released under MIT license as described in the file LICENSE.
-/

module

@[expose] public section

namespace InvariantDB.Core

universe u v w z

/-- A labeled state transition system over `State` and action type `Act`. -/
structure TransitionSystem (State : Type u) (Act : Type v) where
  /-- Predicate characterizing valid initial states. -/
  init : State → Prop
  /-- Transition relation `step a s s'` from `s` to `s'` under action `a`. -/
  step : Act → State → State → Prop

/-- States reachable from an initial state in zero or more steps. -/
inductive Reachable {State : Type u} {Act : Type v} (ts : TransitionSystem State Act) :
    State → Prop
  | init {s : State} : ts.init s → Reachable ts s
  | step {a : Act} {s s' : State} : Reachable ts s → ts.step a s s' → Reachable ts s'

/-- A state predicate `P` is an invariant if it holds on every reachable state. -/
def IsInvariant {State : Type u} {Act : Type v} (ts : TransitionSystem State Act)
    (P : State → Prop) : Prop :=
  ∀ s, Reachable ts s → P s

/-- A predicate `P` is inductive if it holds initially and is preserved by every step. -/
structure IsInductive {State : Type u} {Act : Type v} (ts : TransitionSystem State Act)
    (P : State → Prop) : Prop where
  init_holds : ∀ s, ts.init s → P s
  step_preserves : ∀ a s s', P s → ts.step a s s' → P s'

/-- Every inductive predicate is an invariant. -/
theorem IsInductive.isInvariant {State : Type u} {Act : Type v} {ts : TransitionSystem State Act}
    {P : State → Prop} (hind : IsInductive ts P) : IsInvariant ts P := by
  intro s hreach
  induction hreach with
  | init hs => exact hind.init_holds _ hs
  | step _ hstep ih => exact hind.step_preserves _ _ _ ih hstep

/-- Conjunction of two inductive predicates is inductive. -/
theorem IsInductive.and {State : Type u} {Act : Type v} {ts : TransitionSystem State Act}
    {P Q : State → Prop} (hP : IsInductive ts P) (hQ : IsInductive ts Q) :
    IsInductive ts (fun s => P s ∧ Q s) where
  init_holds s hs := ⟨hP.init_holds s hs, hQ.init_holds s hs⟩
  step_preserves a s s' hPQ hstep :=
    ⟨hP.step_preserves a s s' hPQ.1 hstep, hQ.step_preserves a s s' hPQ.2 hstep⟩

/-- Prove a non-inductive invariant `P` by finding a stronger inductive predicate `Q`. -/
theorem isInvariant_of_strengthening {State : Type u} {Act : Type v}
    {ts : TransitionSystem State Act} {P Q : State → Prop}
    (hind : IsInductive ts Q) (himpl : ∀ s, Q s → P s) :
    IsInvariant ts P :=
  fun s hreach => himpl s (hind.isInvariant s hreach)

/-- `Execution ts s acts s'`: starting in `s`, the actions `acts` are accepted one after another
and lead to `s'`. This is the trace-level view used to state properties of whole runs
(for example "no message is accepted twice"). -/
inductive Execution {State : Type u} {Act : Type v} (ts : TransitionSystem State Act) :
    State → List Act → State → Prop
  | nil (s : State) : Execution ts s [] s
  | cons {a : Act} {s s' s'' : State} {acts : List Act} :
      ts.step a s s' → Execution ts s' acts s'' → Execution ts s (a :: acts) s''

/-- An execution can be extended by one more accepted step at its end. -/
theorem Execution.snoc {State : Type u} {Act : Type v} {ts : TransitionSystem State Act}
    {s s' s'' : State} {acts : List Act} {a : Act}
    (h : Execution ts s acts s') (hstep : ts.step a s' s'') :
    Execution ts s (acts ++ [a]) s'' := by
  induction h with
  | nil s => exact Execution.cons hstep (Execution.nil _)
  | cons h₁ _ ih => exact Execution.cons h₁ (ih hstep)

/-- Every state visited by an execution that starts in a reachable state is reachable. -/
theorem Execution.reachable {State : Type u} {Act : Type v} {ts : TransitionSystem State Act}
    {s s' : State} {acts : List Act}
    (h : Execution ts s acts s') (hs : Reachable ts s) : Reachable ts s' := by
  induction h with
  | nil _ => exact hs
  | cons hstep _ ih => exact ih (Reachable.step hs hstep)

/-- A state is reachable exactly when some execution from an initial state ends in it. -/
theorem reachable_iff_exists_execution {State : Type u} {Act : Type v}
    {ts : TransitionSystem State Act} {s' : State} :
    Reachable ts s' ↔ ∃ s acts, ts.init s ∧ Execution ts s acts s' := by
  constructor
  · intro h
    induction h with
    | init hs => exact ⟨_, [], hs, Execution.nil _⟩
    | step _ hstep ih =>
        obtain ⟨s₀, acts, h0, hexec⟩ := ih
        exact ⟨s₀, acts ++ [_], h0, hexec.snoc hstep⟩
  · rintro ⟨s, acts, h0, hexec⟩
    exact hexec.reachable (Reachable.init h0)

/-- Non-vacuity witness for a transition system: some reachable state has an enabled step that
really changes the state. Worked examples prove this so that their invariants cannot hold merely
because nothing is reachable or nothing ever happens. -/
def NonVacuous {State : Type u} {Act : Type v} (ts : TransitionSystem State Act) : Prop :=
  ∃ s a s', Reachable ts s ∧ ts.step a s s' ∧ s' ≠ s

/-- Every reachable state descends from some initial state, so `init` is inhabited. -/
theorem Reachable.exists_init {State : Type u} {Act : Type v} {ts : TransitionSystem State Act}
    {s : State} (h : Reachable ts s) : ∃ s₀, ts.init s₀ := by
  induction h with
  | init hs => exact ⟨_, hs⟩
  | step _ _ ih => exact ih

/-- A non-vacuous system has at least one initial state. -/
theorem NonVacuous.exists_init {State : Type u} {Act : Type v} {ts : TransitionSystem State Act}
    (h : NonVacuous ts) : ∃ s₀, ts.init s₀ := by
  obtain ⟨_, _, _, hreach, _, _⟩ := h
  exact hreach.exists_init

/-- Deterministic partial transition system returning `Option State`. -/
structure FuncSystem (State : Type u) (Act : Type v) where
  /-- Predicate characterizing valid initial states. -/
  init : State → Prop
  /-- Deterministic step function; `none` represents a rejected/disabled action. -/
  exec : State → Act → Option State

/-- Embed a `FuncSystem` into a relational `TransitionSystem`. -/
def FuncSystem.toTransitionSystem {State : Type u} {Act : Type v}
    (fs : FuncSystem State Act) : TransitionSystem State Act where
  init := fs.init
  step a s s' := fs.exec s a = some s'

/-- Prove inductiveness of a `FuncSystem` directly from its executable `exec` function. -/
theorem FuncSystem.isInductive_of_exec {State : Type u} {Act : Type v}
    (fs : FuncSystem State Act) {P : State → Prop}
    (hinit : ∀ s, fs.init s → P s)
    (hstep : ∀ s a s', P s → fs.exec s a = some s' → P s') :
    IsInductive fs.toTransitionSystem P where
  init_holds := hinit
  step_preserves a s s' hs h := hstep s a s' hs h

/-- Prove invariance of a `FuncSystem` directly from its executable `exec` function. -/
theorem FuncSystem.isInvariant_of_exec {State : Type u} {Act : Type v}
    (fs : FuncSystem State Act) {P : State → Prop}
    (hinit : ∀ s, fs.init s → P s)
    (hstep : ∀ s a s', P s → fs.exec s a = some s' → P s') :
    IsInvariant fs.toTransitionSystem P :=
  (fs.isInductive_of_exec hinit hstep).isInvariant

/-- Deterministic transition system returning `Except Err State` for explicit failure reasons. -/
structure ExceptSystem (State : Type u) (Act : Type v) (Err : Type w) where
  /-- Predicate characterizing valid initial states. -/
  init : State → Prop
  /-- Executable step function returning either `Except.error e` or `Except.ok s'`. -/
  exec : State → Act → Except Err State

/-- Embed an `ExceptSystem` into a relational `TransitionSystem`. -/
def ExceptSystem.toTransitionSystem {State : Type u} {Act : Type v} {Err : Type w}
    (es : ExceptSystem State Act Err) : TransitionSystem State Act where
  init := es.init
  step a s s' := es.exec s a = Except.ok s'

/-- Prove inductiveness of an `ExceptSystem` directly from `Except.ok` transitions. -/
theorem ExceptSystem.isInductive_of_exec {State : Type u} {Act : Type v} {Err : Type w}
    (es : ExceptSystem State Act Err) {P : State → Prop}
    (hinit : ∀ s, es.init s → P s)
    (hstep : ∀ s a s', P s → es.exec s a = Except.ok s' → P s') :
    IsInductive es.toTransitionSystem P where
  init_holds := hinit
  step_preserves a s s' hs h := hstep s a s' hs h

/-- Prove invariance of an `ExceptSystem` directly from `Except.ok` transitions. -/
theorem ExceptSystem.isInvariant_of_exec {State : Type u} {Act : Type v} {Err : Type w}
    (es : ExceptSystem State Act Err) {P : State → Prop}
    (hinit : ∀ s, es.init s → P s)
    (hstep : ∀ s a s', P s → es.exec s a = Except.ok s' → P s') :
    IsInvariant es.toTransitionSystem P :=
  (es.isInductive_of_exec hinit hstep).isInvariant

/-- Interleaving product of two transition systems over disjoint action sums. -/
def TransitionSystem.prod {State₁ : Type u} {Act₁ : Type v} {State₂ : Type w} {Act₂ : Type z}
    (ts₁ : TransitionSystem State₁ Act₁) (ts₂ : TransitionSystem State₂ Act₂) :
    TransitionSystem (State₁ × State₂) (Act₁ ⊕ Act₂) where
  init s := ts₁.init s.1 ∧ ts₂.init s.2
  step a s s' :=
    match a with
    | Sum.inl a₁ => ts₁.step a₁ s.1 s'.1 ∧ s'.2 = s.2
    | Sum.inr a₂ => s'.1 = s.1 ∧ ts₂.step a₂ s.2 s'.2

/-- First projection of a reachable product state is reachable in the first component. -/
theorem Reachable.prod_fst {State₁ : Type u} {Act₁ : Type v} {State₂ : Type w} {Act₂ : Type z}
    {ts₁ : TransitionSystem State₁ Act₁} {ts₂ : TransitionSystem State₂ Act₂}
    {s : State₁ × State₂} (hreach : Reachable (ts₁.prod ts₂) s) : Reachable ts₁ s.1 := by
  induction hreach with
  | init hs => exact Reachable.init hs.1
  | @step a _ _ _ hstep ih =>
      cases a with
      | inl a₁ => exact Reachable.step ih hstep.1
      | inr a₂ => rw [hstep.1]; exact ih

/-- Second projection of a reachable product state is reachable in the second component. -/
theorem Reachable.prod_snd {State₁ : Type u} {Act₁ : Type v} {State₂ : Type w} {Act₂ : Type z}
    {ts₁ : TransitionSystem State₁ Act₁} {ts₂ : TransitionSystem State₂ Act₂}
    {s : State₁ × State₂} (hreach : Reachable (ts₁.prod ts₂) s) : Reachable ts₂ s.2 := by
  induction hreach with
  | init hs => exact Reachable.init hs.2
  | @step a _ _ _ hstep ih =>
      cases a with
      | inl a₁ => rw [hstep.2]; exact ih
      | inr a₂ => exact Reachable.step ih hstep.2

/-- Inductive predicates compose cleanly over the interleaving product of two systems. -/
theorem IsInductive.prod {State₁ : Type u} {Act₁ : Type v} {State₂ : Type w} {Act₂ : Type z}
    {ts₁ : TransitionSystem State₁ Act₁} {ts₂ : TransitionSystem State₂ Act₂}
    {P₁ : State₁ → Prop} {P₂ : State₂ → Prop}
    (h₁ : IsInductive ts₁ P₁) (h₂ : IsInductive ts₂ P₂) :
    IsInductive (ts₁.prod ts₂) (fun s => P₁ s.1 ∧ P₂ s.2) where
  init_holds s hs := ⟨h₁.init_holds s.1 hs.1, h₂.init_holds s.2 hs.2⟩
  step_preserves a s s' hs hstep := by
    cases a with
    | inl a₁ => exact ⟨h₁.step_preserves a₁ s.1 s'.1 hs.1 hstep.1, by rw [hstep.2]; exact hs.2⟩
    | inr a₂ => exact ⟨by rw [hstep.1]; exact hs.1, h₂.step_preserves a₂ s.2 s'.2 hs.2 hstep.2⟩

end InvariantDB.Core
