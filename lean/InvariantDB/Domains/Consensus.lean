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

/-- Validity: every decided value must come from the set of proposed values. Like
`MessageInvariant`, this is the `Patterns.Referential` pattern under a protocol-specific name. -/
def Validity {State : Type u} {Val : Type v} (decided proposed : State → Set Val) (s : State) :
    Prop :=
  Patterns.Referential decided proposed s

/-- Kondo (OSDI '24) Message Regular Invariant: received messages were previously sent. Like
`Validity`, this is the `Patterns.Referential` pattern under a protocol-specific name. -/
def MessageInvariant {State : Type u} {Msg : Type v}
    (received sent : State → Set Msg) (s : State) : Prop :=
  Patterns.Referential received sent s

/-- Kondo (OSDI '24) Monotonicity Regular Invariant: local monotonic counter/epoch. -/
def MonotonicityInvariant {State : Type u} {Act : Type v} {V : Type w} [LE V]
    (ts : TransitionSystem State Act) (counter : State → V) : Prop :=
  Patterns.Monotonic ts counter

/-- Monotonic epochs or terms across every protocol step. This is an abbreviation of
`MonotonicityInvariant` specialised in name to epochs/terms; the two denote the same property. -/
abbrev MonotonicEpoch {State : Type u} {Act : Type v} {Epoch : Type w} [LE Epoch]
    (ts : TransitionSystem State Act) (epoch : State → Epoch) : Prop :=
  MonotonicityInvariant ts epoch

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

/-- Inductive strengthening for validity: every vote and every decision is for a proposed
value. -/
def VotesProposed (Node Val : Type) (s : QuorumState Node Val) : Prop :=
  (∀ n v, s.votes n = some v → v ∈ s.proposed) ∧ s.decided ⊆ s.proposed

/-- Validity holds on all reachable states: every decided value was proposed. -/
theorem quorum_validity (Node Val : Type) [Fintype Node] [DecidableEq Node] :
    IsInvariant (quorumSystem Node Val)
      (Validity (fun s => s.decided) (fun s => s.proposed)) := by
  refine isInvariant_of_strengthening (Q := VotesProposed Node Val) ?_ (fun _ h => h.2)
  refine { init_holds := ?_, step_preserves := ?_ }
  · intro s ⟨_, hvotes, hdec⟩
    refine ⟨fun n v hv => ?_, fun v hv => ?_⟩
    · rw [hvotes n] at hv
      cases hv
    · rw [hdec] at hv
      cases hv
  · intro a s s' ⟨hvotes, hdec⟩ hstep
    cases a with
    | propose v₀ =>
        subst hstep
        exact ⟨fun n v hv => Set.mem_insert_of_mem _ (hvotes n v hv),
          fun v hv => Set.mem_insert_of_mem _ (hdec hv)⟩
    | castVote n₀ v₀ =>
        rcases hstep with ⟨hprop, _, hEq⟩
        subst hEq
        refine ⟨fun n v hv => ?_, hdec⟩
        dsimp only at hv ⊢
        split at hv
        · injection hv with hv
          rw [← hv]
          exact hprop
        · exact hvotes n v hv
    | decide v₀ q₀ =>
        rcases hstep with ⟨hmaj, hq, hEq⟩
        subst hEq
        refine ⟨hvotes, fun v hv => ?_⟩
        rcases Set.mem_insert_iff.mp hv with rfl | hmem
        · have hpos : 0 < q₀.card := by omega
          obtain ⟨n, hn⟩ := Finset.card_pos.mp hpos
          exact hvotes n v (hq n hn)
        · exact hdec hmem

/-- Non-vacuity: over three nodes, proposing a value is enabled from the initial state and
really changes it. -/
theorem quorum_nonvacuous : NonVacuous (quorumSystem (Fin 3) Bool) := by
  refine ⟨⟨∅, fun _ => none, ∅⟩, .propose true, _, Reachable.init ⟨rfl, fun _ => rfl, rfl⟩,
    rfl, ?_⟩
  intro h
  have hprop : insert true (∅ : Set Bool) = ∅ := congrArg QuorumState.proposed h
  have hmem : true ∈ insert true (∅ : Set Bool) := Set.mem_insert _ _
  rw [hprop] at hmem
  exact hmem

/-- A decision is actually reachable: with three nodes, two votes for `true` decide `true`. -/
theorem quorum_decision_reachable :
    ∃ s, Reachable (quorumSystem (Fin 3) Bool) s ∧ true ∈ s.decided := by
  let s0 : QuorumState (Fin 3) Bool := ⟨∅, fun _ => none, ∅⟩
  have h0 : Reachable (quorumSystem (Fin 3) Bool) s0 :=
    Reachable.init ⟨rfl, fun _ => rfl, rfl⟩
  let s1 : QuorumState (Fin 3) Bool := { s0 with proposed := insert true s0.proposed }
  have h1 : Reachable (quorumSystem (Fin 3) Bool) s1 :=
    Reachable.step (a := QuorumAct.propose true) h0 rfl
  let s2 : QuorumState (Fin 3) Bool :=
    { s1 with votes := fun m => if m = 0 then some true else s1.votes m }
  have h2 : Reachable (quorumSystem (Fin 3) Bool) s2 :=
    Reachable.step (a := QuorumAct.castVote (0 : Fin 3) true) h1
      ⟨Set.mem_insert _ _, rfl, rfl⟩
  let s3 : QuorumState (Fin 3) Bool :=
    { s2 with votes := fun m => if m = 1 then some true else s2.votes m }
  have h3 : Reachable (quorumSystem (Fin 3) Bool) s3 :=
    Reachable.step (a := QuorumAct.castVote (1 : Fin 3) true) h2
      ⟨Set.mem_insert _ _, rfl, rfl⟩
  let s4 : QuorumState (Fin 3) Bool := { s3 with decided := insert true s3.decided }
  have h4 : Reachable (quorumSystem (Fin 3) Bool) s4 :=
    Reachable.step (a := QuorumAct.decide true ({0, 1} : Finset (Fin 3))) h3
      ⟨by decide, by decide, rfl⟩
  exact ⟨s4, h4, Set.mem_insert _ _⟩

/-! ### Worked Example: Term-Based Leader Election (Monotonic Epochs, One Vote per Term) -/

/-- Election state: each node's current term, its recorded vote in every term, and the leaders
elected per term. -/
structure ElectionState (Node : Type) where
  term : Node → Nat
  voted : Node → Nat → Option Node
  leader : Nat → Set Node

/-- Election actions: move to a higher term, vote in the current term, or elect a candidate
that holds a strict majority of the votes of a term. -/
inductive ElectionAct (Node : Type) where
  | advanceTerm (n : Node) (t : Nat)
  | castVote (n cand : Node)
  | elect (t : Nat) (cand : Node) (q : Finset Node)

/-- Term-based election: terms only move forward, each node votes at most once per term, and a
leader needs a strict-majority quorum of votes cast in its term. -/
def electionSystem (Node : Type) [Fintype Node] [DecidableEq Node] :
    TransitionSystem (ElectionState Node) (ElectionAct Node) where
  init s := (∀ n, s.term n = 0) ∧ (∀ n t, s.voted n t = none) ∧ (∀ t, s.leader t = ∅)
  step a s s' :=
    match a with
    | .advanceTerm n t =>
        s.term n < t ∧ s' = { s with term := fun m => if m = n then t else s.term m }
    | .castVote n cand =>
        s.voted n (s.term n) = none ∧
        s' = { s with
          voted := fun m t => if m = n ∧ t = s.term n then some cand else s.voted m t }
    | .elect t cand q =>
        Fintype.card Node < 2 * q.card ∧ (∀ n ∈ q, s.voted n t = some cand) ∧
        s' = { s with
          leader := fun t' => if t' = t then insert cand (s.leader t') else s.leader t' }

/-- Every node's term is monotonic across every step. -/
theorem election_term_monotonic (Node : Type) [Fintype Node] [DecidableEq Node] (n : Node) :
    MonotonicEpoch (electionSystem Node) (fun s => s.term n) := by
  intro a s s' hstep
  cases a with
  | advanceTerm n₀ t =>
      rcases hstep with ⟨hlt, hEq⟩
      subst hEq
      dsimp only
      split
      · next h =>
          subst h
          exact Nat.le_of_lt hlt
      · exact Nat.le_refl _
  | castVote n₀ cand =>
      rcases hstep with ⟨_, hEq⟩
      subst hEq
      exact Nat.le_refl _
  | elect t cand q =>
      rcases hstep with ⟨_, _, hEq⟩
      subst hEq
      exact Nat.le_refl _

/-- One vote per node per term: a recorded vote is never changed by any step. -/
theorem election_vote_stable (Node : Type) [Fintype Node] [DecidableEq Node]
    (a : ElectionAct Node) (s s' : ElectionState Node) (n : Node) (t : Nat) (cand : Node)
    (hstep : (electionSystem Node).step a s s') (hvote : s.voted n t = some cand) :
    s'.voted n t = some cand := by
  cases a with
  | advanceTerm n₀ t₀ =>
      rcases hstep with ⟨_, hEq⟩
      subst hEq
      exact hvote
  | castVote n₀ cand₀ =>
      rcases hstep with ⟨hnone, hEq⟩
      subst hEq
      dsimp only
      split
      · next h =>
          obtain ⟨hn, ht⟩ := h
          subst hn ht
          rw [hnone] at hvote
          cases hvote
      · exact hvote
  | elect t₀ cand₀ q =>
      rcases hstep with ⟨_, _, hEq⟩
      subst hEq
      exact hvote

/-- Inductive strengthening for election safety: every leader of a term is backed by a
strict-majority quorum of votes recorded in that term. -/
def LeaderHasQuorum (Node : Type) [Fintype Node] (s : ElectionState Node) : Prop :=
  ∀ t, ∀ l ∈ s.leader t,
    ∃ q : Finset Node, Fintype.card Node < 2 * q.card ∧ ∀ n ∈ q, s.voted n t = some l

/-- Election safety: on all reachable states, each term has at most one leader. -/
theorem election_safety (Node : Type) [Fintype Node] [DecidableEq Node] (t : Nat) :
    IsInvariant (electionSystem Node) (Agreement (fun s => s.leader t)) := by
  refine isInvariant_of_strengthening (Q := LeaderHasQuorum Node) ?_ ?_
  · refine { init_holds := ?_, step_preserves := ?_ }
    · intro s ⟨_, _, hlead⟩ t l hl
      rw [hlead t] at hl
      cases hl
    · intro a s s' hinv hstep t l hl
      have hstable := election_vote_stable Node a s s'
      cases a with
      | advanceTerm n₀ t₀ =>
          have hl' : l ∈ s.leader t := by
            rcases hstep with ⟨_, hEq⟩
            subst hEq
            exact hl
          obtain ⟨q, hmaj, hvotes⟩ := hinv t l hl'
          exact ⟨q, hmaj, fun n hn => hstable n t l hstep (hvotes n hn)⟩
      | castVote n₀ cand₀ =>
          have hl' : l ∈ s.leader t := by
            rcases hstep with ⟨_, hEq⟩
            subst hEq
            exact hl
          obtain ⟨q, hmaj, hvotes⟩ := hinv t l hl'
          exact ⟨q, hmaj, fun n hn => hstable n t l hstep (hvotes n hn)⟩
      | elect t₀ cand₀ q₀ =>
          have hstep' := hstep
          rcases hstep with ⟨hmaj₀, hvotes₀, hEq⟩
          have hcases : l ∈ s.leader t ∨ (t = t₀ ∧ l = cand₀) := by
            subst hEq
            dsimp only at hl
            split at hl
            · next ht =>
                rcases Set.mem_insert_iff.mp hl with hl | hl
                · exact Or.inr ⟨ht, hl⟩
                · exact Or.inl hl
            · exact Or.inl hl
          rcases hcases with hl' | ⟨ht, hlc⟩
          · obtain ⟨q, hmaj, hvotes⟩ := hinv t l hl'
            exact ⟨q, hmaj, fun n hn => hstable n t l hstep' (hvotes n hn)⟩
          · subst ht hlc
            exact ⟨q₀, hmaj₀, fun n hn => hstable n t l hstep' (hvotes₀ n hn)⟩
  · intro s hq l₁ l₂ hl₁ hl₂
    rcases hq t l₁ hl₁ with ⟨q₁, hmaj₁, hv₁⟩
    rcases hq t l₂ hl₂ with ⟨q₂, hmaj₂, hv₂⟩
    rcases quorum_intersection hmaj₁ hmaj₂ with ⟨n, hn⟩
    rcases Finset.mem_inter.mp hn with ⟨hn₁, hn₂⟩
    have e₁ := hv₁ n hn₁
    have e₂ := hv₂ n hn₂
    rw [e₁] at e₂
    injection e₂

/-- Non-vacuity: over three nodes, node `0` moves to term `1`, votes for itself together with
node `1`, and is elected leader of term `1`. -/
theorem election_nonvacuous :
    NonVacuous (electionSystem (Fin 3)) ∧
    ∃ s, Reachable (electionSystem (Fin 3)) s ∧ s.term 0 = 1 ∧ (0 : Fin 3) ∈ s.leader 1 := by
  let s0 : ElectionState (Fin 3) := ⟨fun _ => 0, fun _ _ => none, fun _ => ∅⟩
  have h0 : Reachable (electionSystem (Fin 3)) s0 :=
    Reachable.init ⟨fun _ => rfl, fun _ _ => rfl, fun _ => rfl⟩
  let s1 : ElectionState (Fin 3) := { s0 with term := fun m => if m = 0 then 1 else s0.term m }
  have hstep01 : (electionSystem (Fin 3)).step (.advanceTerm 0 1) s0 s1 := ⟨by decide, rfl⟩
  have h1 : Reachable (electionSystem (Fin 3)) s1 := Reachable.step h0 hstep01
  let s2 : ElectionState (Fin 3) := { s1 with term := fun m => if m = 1 then 1 else s1.term m }
  have h2 : Reachable (electionSystem (Fin 3)) s2 :=
    Reachable.step (a := ElectionAct.advanceTerm 1 1) h1 ⟨by decide, rfl⟩
  let s3 : ElectionState (Fin 3) :=
    { s2 with voted := fun m t => if m = 0 ∧ t = s2.term 0 then some 0 else s2.voted m t }
  have h3 : Reachable (electionSystem (Fin 3)) s3 :=
    Reachable.step (a := ElectionAct.castVote 0 0) h2 ⟨rfl, rfl⟩
  let s4 : ElectionState (Fin 3) :=
    { s3 with voted := fun m t => if m = 1 ∧ t = s3.term 1 then some 0 else s3.voted m t }
  have h4 : Reachable (electionSystem (Fin 3)) s4 :=
    Reachable.step (a := ElectionAct.castVote 1 0) h3 ⟨rfl, rfl⟩
  let s5 : ElectionState (Fin 3) :=
    { s4 with leader := fun t' => if t' = 1 then insert 0 (s4.leader t') else s4.leader t' }
  have h5 : Reachable (electionSystem (Fin 3)) s5 :=
    Reachable.step (a := ElectionAct.elect 1 0 ({0, 1} : Finset (Fin 3))) h4
      ⟨by decide, by decide, rfl⟩
  refine ⟨⟨s0, _, s1, h0, hstep01, ?_⟩, s5, h5, rfl, ?_⟩
  · intro h
    have hterm := congrFun (congrArg ElectionState.term h) 0
    simp [s0, s1] at hterm
  · show (0 : Fin 3) ∈ (if (1 : Nat) = 1 then insert 0 (s4.leader 1) else s4.leader 1)
    simp only [↓reduceIte]
    exact Set.mem_insert _ _

/-! ### Worked Example: Lock Handoff by Message Passing (Kondo Regular Invariants) -/

/-- A lock-transfer message: sequence number and destination node. -/
structure Grant (Node : Type) where
  seq : Nat
  dst : Node

/-- Lock-service state: the network history (`sent`), delivered messages (`received`), the set
of nodes that currently believe they hold the lock, each node's last accepted sequence number,
and the next sequence number to use. -/
structure LockState (Node : Type) where
  sent : Set (Grant Node)
  received : Set (Grant Node)
  holds : Set Node
  epoch : Node → Nat
  next : Nat

/-- Lock-service actions: the holder sends the lock to another node, or a node receives a
grant addressed to it. -/
inductive LockAct (Node : Type) where
  | send (src dst : Node)
  | recv (m : Grant Node)

/-- Lock handoff protocol starting with `first` holding the lock. Sending gives the lock up and
puts a fresh grant on the network; a grant is delivered at most once and only if it is newer
than anything its destination has accepted. -/
def lockSystem {Node : Type} [DecidableEq Node] (first : Node) :
    TransitionSystem (LockState Node) (LockAct Node) where
  init s :=
    s.sent = ∅ ∧ s.received = ∅ ∧ s.holds = {first} ∧ (∀ n, s.epoch n = 0) ∧ s.next = 1
  step a s s' :=
    match a with
    | .send src dst =>
        src ∈ s.holds ∧
        s' = { s with
          sent := insert { seq := s.next, dst := dst } s.sent
          holds := s.holds \ {src}
          next := s.next + 1 }
    | .recv m =>
        m ∈ s.sent ∧ m ∉ s.received ∧ s.epoch m.dst < m.seq ∧
        s' = { s with
          received := insert m s.received
          holds := insert m.dst s.holds
          epoch := fun n => if n = m.dst then m.seq else s.epoch n }

/-- Inductive strengthening for the lock protocol: received grants were sent, sequence numbers
are fresh, at most one node holds the lock, a holder implies no grant is in flight, and at most
one grant is in flight. -/
structure LockConsistent {Node : Type} (s : LockState Node) : Prop where
  received_sent : s.received ⊆ s.sent
  seq_fresh : ∀ m ∈ s.sent, m.seq < s.next
  one_holder : ∀ n₁ ∈ s.holds, ∀ n₂ ∈ s.holds, n₁ = n₂
  holder_no_flight : ∀ n ∈ s.holds, ∀ m ∈ s.sent, m ∈ s.received
  one_in_flight : ∀ m₁ ∈ s.sent, m₁ ∉ s.received → ∀ m₂ ∈ s.sent, m₂ ∉ s.received → m₁ = m₂

/-- `LockConsistent` is inductive. -/
theorem lock_consistent_inductive {Node : Type} [DecidableEq Node] (first : Node) :
    IsInductive (lockSystem first) LockConsistent := by
  refine { init_holds := ?_, step_preserves := ?_ }
  · intro s ⟨hsent, hrecv, hholds, _, _⟩
    refine ⟨?_, ?_, ?_, ?_, ?_⟩
    · rw [hrecv]
      exact Set.empty_subset _
    · intro m hm
      rw [hsent] at hm
      cases hm
    · intro n₁ h₁ n₂ h₂
      rw [hholds] at h₁ h₂
      exact (Set.mem_singleton_iff.mp h₁).trans (Set.mem_singleton_iff.mp h₂).symm
    · intro n _ m hm
      rw [hsent] at hm
      cases hm
    · intro m₁ hm₁
      rw [hsent] at hm₁
      cases hm₁
  · intro a s s' hc hstep
    cases a with
    | send src dst =>
        rcases hstep with ⟨hsrc, hEq⟩
        subst hEq
        have hnone : ∀ n, n ∈ s.holds \ {src} → False := fun n hn =>
          hn.2 (Set.mem_singleton_iff.mpr (hc.one_holder n hn.1 src hsrc))
        refine ⟨?_, ?_, ?_, ?_, ?_⟩
        · exact fun m hm => Set.mem_insert_of_mem _ (hc.received_sent hm)
        · intro m hm
          rcases Set.mem_insert_iff.mp hm with rfl | hm
          · exact Nat.lt_succ_self _
          · exact Nat.lt_succ_of_lt (hc.seq_fresh m hm)
        · exact fun n₁ h₁ => (hnone n₁ h₁).elim
        · exact fun n hn => (hnone n hn).elim
        · intro m₁ hm₁ hr₁ m₂ hm₂ hr₂
          rcases Set.mem_insert_iff.mp hm₁ with e₁ | hm₁
          · rcases Set.mem_insert_iff.mp hm₂ with e₂ | hm₂
            · exact e₁.trans e₂.symm
            · exact absurd (hc.holder_no_flight src hsrc m₂ hm₂) hr₂
          · exact absurd (hc.holder_no_flight src hsrc m₁ hm₁) hr₁
    | recv m =>
        rcases hstep with ⟨hsent, hnrecv, _, hEq⟩
        subst hEq
        have hnone : ∀ n, n ∈ s.holds → False := fun n hn =>
          hnrecv (hc.holder_no_flight n hn m hsent)
        refine ⟨?_, ?_, ?_, ?_, ?_⟩
        · intro m' hm'
          rcases Set.mem_insert_iff.mp hm' with rfl | hm'
          · exact hsent
          · exact hc.received_sent hm'
        · exact hc.seq_fresh
        · intro n₁ h₁ n₂ h₂
          rcases Set.mem_insert_iff.mp h₁ with e₁ | h₁
          · rcases Set.mem_insert_iff.mp h₂ with e₂ | h₂
            · exact e₁.trans e₂.symm
            · exact (hnone n₂ h₂).elim
          · exact (hnone n₁ h₁).elim
        · intro n _ m' hm'
          by_cases hr : m' ∈ s.received
          · exact Set.mem_insert_of_mem _ hr
          · rw [hc.one_in_flight m' hm' hr m hsent hnrecv]
            exact Set.mem_insert _ _
        · intro m₁ hm₁ hr₁ m₂ _ _
          have hr₁' : m₁ ∉ s.received := fun h => hr₁ (Set.mem_insert_of_mem _ h)
          have hEq : m₁ = m := hc.one_in_flight m₁ hm₁ hr₁' m hsent hnrecv
          exact absurd (hEq ▸ Set.mem_insert _ _) hr₁

/-- Message invariant: on all reachable states, every received grant was sent. -/
theorem lock_message_invariant {Node : Type} [DecidableEq Node] (first : Node) :
    IsInvariant (lockSystem first)
      (MessageInvariant (fun s => s.received) (fun s => s.sent)) :=
  isInvariant_of_strengthening (lock_consistent_inductive first) (fun _ h => h.received_sent)

/-- Monotonicity invariant: each node's last accepted sequence number never decreases. -/
theorem lock_epoch_monotonic {Node : Type} [DecidableEq Node] (first : Node) (n : Node) :
    MonotonicityInvariant (lockSystem first) (fun s => s.epoch n) := by
  intro a s s' hstep
  cases a with
  | send src dst =>
      rcases hstep with ⟨_, hEq⟩
      subst hEq
      exact Nat.le_refl _
  | recv m =>
      rcases hstep with ⟨_, _, hlt, hEq⟩
      subst hEq
      dsimp only
      split
      · next h =>
          subst h
          exact Nat.le_of_lt hlt
      · exact Nat.le_refl _

/-- Ownership invariant: on all reachable states, at most one node holds the lock. -/
theorem lock_ownership {Node : Type} [DecidableEq Node] (first : Node) :
    IsInvariant (lockSystem first)
      (OwnershipInvariant (fun s n (_ : Unit) => n ∈ s.holds)) :=
  isInvariant_of_strengthening (lock_consistent_inductive first)
    (fun _ h _ n₁ n₂ h₁ h₂ => h.one_holder n₁ h₁ n₂ h₂)

/-- Non-vacuity: over two nodes, node `0` sends the lock to node `1`, which receives it and
becomes the holder with epoch `1`. -/
theorem lock_nonvacuous :
    NonVacuous (lockSystem (0 : Fin 2)) ∧
    ∃ s, Reachable (lockSystem (0 : Fin 2)) s ∧ (1 : Fin 2) ∈ s.holds ∧ s.epoch 1 = 1 ∧
      (⟨1, 1⟩ : Grant (Fin 2)) ∈ s.received := by
  let s0 : LockState (Fin 2) := ⟨∅, ∅, {0}, fun _ => 0, 1⟩
  have h0 : Reachable (lockSystem (0 : Fin 2)) s0 :=
    Reachable.init ⟨rfl, rfl, rfl, fun _ => rfl, rfl⟩
  let s1 : LockState (Fin 2) :=
    { s0 with sent := insert ⟨s0.next, 1⟩ s0.sent, holds := s0.holds \ {0}, next := s0.next + 1 }
  have hstep01 : (lockSystem (0 : Fin 2)).step (.send 0 1) s0 s1 :=
    ⟨Set.mem_singleton _, rfl⟩
  have h1 : Reachable (lockSystem (0 : Fin 2)) s1 := Reachable.step h0 hstep01
  let m : Grant (Fin 2) := ⟨1, 1⟩
  let s2 : LockState (Fin 2) :=
    { s1 with
      received := insert m s1.received
      holds := insert m.dst s1.holds
      epoch := fun n => if n = m.dst then m.seq else s1.epoch n }
  have h2 : Reachable (lockSystem (0 : Fin 2)) s2 :=
    Reachable.step (a := LockAct.recv m) h1
      ⟨Set.mem_insert _ _, fun h => h, by decide, rfl⟩
  refine ⟨⟨s0, _, s1, h0, hstep01, ?_⟩, s2, h2, Set.mem_insert _ _, rfl, Set.mem_insert _ _⟩
  intro h
  have hnext := congrArg LockState.next h
  simp [s0, s1] at hnext

end Example

end InvariantDB.Domains.Consensus
