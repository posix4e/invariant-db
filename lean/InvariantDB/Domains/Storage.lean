/-
Copyright (c) 2026 Alex Newman. All rights reserved.
Released under MIT license as described in the file LICENSE.
-/

module

public import Mathlib.Data.Set.Basic
public import InvariantDB.Core.Patterns

@[expose] public section

namespace InvariantDB.Domains.Storage

open InvariantDB.Core

universe u v w

/-- Secondary-index consistency: every indexed key refers to a live primary record. -/
def SecondaryIndexSpec {State : Type u} {Key : Type v}
    (indexedKeys primaryKeys : State → Set Key) (s : State) : Prop :=
  Patterns.Referential indexedKeys primaryKeys s

/-- Cache coherence: any clean (non-dirty) cached key matches the backing store value. -/
def CacheCoherenceSpec {State : Type u} {Key : Type v} {Val : Type w}
    (cached : State → Key → Option Val) (backing : State → Key → Option Val)
    (dirty : State → Set Key) (s : State) : Prop :=
  ∀ k v, k ∉ dirty s → cached s k = some v → backing s k = some v

/-- Append-only log monotonicity: log length never shrinks across steps. -/
def AppendOnlyLogSpec {State : Type u} {Act : Type v} {Entry : Type w}
    (ts : TransitionSystem State Act) (entries : State → List Entry) : Prop :=
  Patterns.Monotonic ts (fun s => (entries s).length)

/-- Codec round-trip specification via `Patterns.RoundTrip`. -/
def CodecSpec {A : Type u} {B : Type v} (encode : A → B) (decode : B → Option A) : Prop :=
  Patterns.RoundTrip encode decode

/-! ### Worked Examples: Indexed Store & Tagged Frame Codec -/

namespace Example

/-- Store maintaining primary keys and secondary index keys. -/
structure StoreState where
  primary : Nat → Option String
  secondary : Nat → Option Nat

/-- Store operations keeping primary and secondary index consistent. -/
inductive StoreAct where
  | put (k : Nat) (val : String) (idx : Nat)
  | delete (k : Nat)

/-- Executable indexed store transitions. -/
def storeExec (s : StoreState) (a : StoreAct) : Option StoreState :=
  match a with
  | .put k val idx =>
      some
        { primary := fun k' => if k' = k then some val else s.primary k'
          secondary := fun idx' => if idx' = idx then some k else s.secondary idx' }
  | .delete k =>
      some
        { primary := fun k' => if k' = k then none else s.primary k'
          secondary := fun idx' => if s.secondary idx' = some k then none else s.secondary idx' }

/-- Indexed store transition system. -/
def storeSystem : FuncSystem StoreState StoreAct where
  init s := (∀ k, s.primary k = none) ∧ (∀ idx, s.secondary idx = none)
  exec := storeExec

/-- Every non-none secondary index points to an existing primary record. -/
theorem indexed_store_referential :
    IsInvariant storeSystem.toTransitionSystem
      (fun s => ∀ idx k, s.secondary idx = some k → (s.primary k).isSome = true) := by
  refine storeSystem.isInvariant_of_exec ?_ ?_
  · intro s ⟨_, hsec⟩ idx k hk
    rw [hsec idx] at hk
    cases hk
  · intro s a s' hinv hstep idx k hk
    cases a with
    | put k₀ val idx₀ =>
        dsimp [storeSystem, storeExec] at hstep
        injection hstep with hEq
        subst hEq
        dsimp at hk ⊢
        split at hk
        · injection hk with hkEq
          subst hkEq
          simp
        · split
          · simp
          · exact hinv idx k hk
    | delete k₀ =>
        dsimp [storeSystem, storeExec] at hstep
        injection hstep with hEq
        subst hEq
        dsimp at hk ⊢
        split at hk
        · cases hk
        · next hne =>
            have hk_ne : k ≠ k₀ := by
              intro hEq
              subst hEq
              exact hne hk
            simp [hk_ne]
            exact hinv idx k hk

/-- Tagged frame payload for codec round-trip example. -/
structure TaggedFrame where
  version : Nat
  payload : String
  deriving DecidableEq

/-- Encode a `TaggedFrame` as `(version, payload)`. -/
def encodeFrame (f : TaggedFrame) : Nat × String :=
  (f.version, f.payload)

/-- Decode a `(version, payload)` pair back into `TaggedFrame`. -/
def decodeFrame (raw : Nat × String) : Option TaggedFrame :=
  some { version := raw.1, payload := raw.2 }

/-- `encodeFrame` and `decodeFrame` satisfy `CodecSpec` (`RoundTrip`). -/
theorem frame_codec_roundtrip : CodecSpec encodeFrame decodeFrame := by
  intro f
  rfl

end Example

end InvariantDB.Domains.Storage
