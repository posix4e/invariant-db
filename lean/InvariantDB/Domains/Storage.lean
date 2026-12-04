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

/-- Append-only log: every step keeps the existing log as a prefix of the new log, so entries
are only ever added at the end and never rewritten or dropped. -/
def AppendOnlyLogSpec {State : Type u} {Act : Type v} {Entry : Type w}
    (ts : TransitionSystem State Act) (entries : State → List Entry) : Prop :=
  ∀ a s s', ts.step a s s' → entries s <+: entries s'

/-- An append-only log never shrinks: its length is monotonic across steps. -/
theorem AppendOnlyLogSpec.length_monotonic {State : Type u} {Act : Type v} {Entry : Type w}
    {ts : TransitionSystem State Act} {entries : State → List Entry}
    (h : AppendOnlyLogSpec ts entries) :
    Patterns.Monotonic ts (fun s => (entries s).length) :=
  fun a s s' hstep => (h a s s' hstep).length_le

/-- Trace-level append-only property: the log at the start of an execution is a prefix of the
log at its end. -/
theorem AppendOnlyLogSpec.execution {State : Type u} {Act : Type v} {Entry : Type w}
    {ts : TransitionSystem State Act} {entries : State → List Entry}
    (h : AppendOnlyLogSpec ts entries) {s s' : State} {acts : List Act}
    (hexec : Execution ts s acts s') : entries s <+: entries s' := by
  induction hexec with
  | nil _ => exact List.prefix_refl _
  | cons hstep _ ih => exact (h _ _ _ hstep).trans ih

/-- Codec round-trip specification via `Patterns.RoundTrip`. -/
def CodecSpec {A : Type u} {B : Type v} (encode : A → B) (decode : B → Option A) : Prop :=
  Patterns.RoundTrip encode decode

/-! ### Worked Examples: Indexed Store, Write-Back Cache, Write-Ahead Log & Framed Codec -/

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

/-- Keys referenced by the secondary index. -/
def storeIndexedKeys (s : StoreState) : Set Nat :=
  {k | ∃ idx, s.secondary idx = some k}

/-- Keys with a live primary record. -/
def storePrimaryKeys (s : StoreState) : Set Nat :=
  {k | (s.primary k).isSome = true}

/-- `SecondaryIndexSpec` holds on every reachable state of the indexed store. -/
theorem indexed_store_secondary_index :
    IsInvariant storeSystem.toTransitionSystem
      (SecondaryIndexSpec storeIndexedKeys storePrimaryKeys) := by
  intro s hreach k hk
  obtain ⟨idx, hidx⟩ := hk
  exact indexed_store_referential s hreach idx k hidx

/-- Non-vacuity: a `put` into the empty store really creates a primary record. -/
theorem store_nonvacuous : NonVacuous storeSystem.toTransitionSystem := by
  refine ⟨⟨fun _ => none, fun _ => none⟩, .put 1 "a" 7, _,
    Reachable.init ⟨fun _ => rfl, fun _ => rfl⟩, rfl, ?_⟩
  intro h
  have h1 := congrFun (congrArg StoreState.primary h) 1
  simp at h1

/-! #### Write-back cache -/

/-- A write-back cache in front of a backing store, with a per-key dirty flag. -/
structure CacheState where
  backing : Nat → Option Nat
  cache : Nat → Option Nat
  dirty : Nat → Bool

/-- Cache operations. -/
inductive CacheAct where
  | load (k : Nat)
  | write (k v : Nat)
  | flush (k : Nat)
  | evict (k : Nat)

/-- Executable cache step: `load` reads through on clean keys and rejects dirty ones, `write`
updates the cache only and marks the key dirty, `flush` writes a cached value back and marks the
key clean, and `evict` is rejected for dirty keys. -/
def cacheExec (s : CacheState) (a : CacheAct) : Except String CacheState :=
  match a with
  | .load k =>
      if s.dirty k then
        Except.error "dirty entry must be flushed before load"
      else
        Except.ok
          { s with
            cache := fun k' => if k' = k then s.backing k else s.cache k'
            dirty := fun k' => if k' = k then false else s.dirty k' }
  | .write k v =>
      Except.ok
        { s with
          cache := fun k' => if k' = k then some v else s.cache k'
          dirty := fun k' => if k' = k then true else s.dirty k' }
  | .flush k =>
      match s.cache k with
      | some v =>
          Except.ok
            { s with
              backing := fun k' => if k' = k then some v else s.backing k'
              dirty := fun k' => if k' = k then false else s.dirty k' }
      | none => Except.error "nothing cached to flush"
  | .evict k =>
      if s.dirty k then
        Except.error "dirty entry must be flushed before eviction"
      else
        Except.ok { s with cache := fun k' => if k' = k then none else s.cache k' }

/-- Cache system starting with an empty cache over an arbitrary backing store. -/
def cacheSystem : ExceptSystem CacheState CacheAct String where
  init s := (∀ k, s.cache k = none) ∧ (∀ k, s.dirty k = false)
  exec := cacheExec

/-- On every reachable state, each clean cached value equals the backing-store value. -/
theorem cache_coherent :
    IsInvariant cacheSystem.toTransitionSystem
      (CacheCoherenceSpec (fun s => s.cache) (fun s => s.backing)
        (fun s => {k | s.dirty k = true})) := by
  refine cacheSystem.isInvariant_of_exec ?_ ?_
  · intro s ⟨hcache, _⟩ k v _ hc
    dsimp only at hc
    rw [hcache k] at hc
    cases hc
  · intro s a s' hinv hstep k v hclean hc
    have hclean' : ¬ s'.dirty k = true := hclean
    cases a with
    | load k₀ =>
        dsimp [cacheSystem, cacheExec] at hstep
        split at hstep
        · cases hstep
        · injection hstep with hEq
          subst hEq
          dsimp only at hclean' hc ⊢
          split at hc
          · next heq =>
              rw [heq]
              exact hc
          · next hne =>
              simp only [hne, ↓reduceIte] at hclean'
              exact hinv k v hclean' hc
    | write k₀ v₀ =>
        dsimp [cacheSystem, cacheExec] at hstep
        injection hstep with hEq
        subst hEq
        dsimp only at hclean' hc ⊢
        split at hc
        · next heq => simp [heq] at hclean'
        · next hne =>
            simp only [hne, ↓reduceIte] at hclean'
            exact hinv k v hclean' hc
    | flush k₀ =>
        dsimp [cacheSystem, cacheExec] at hstep
        split at hstep
        · next v₀ hv₀ =>
            injection hstep with hEq
            subst hEq
            dsimp only at hclean' hc ⊢
            split
            · next heq =>
                rw [heq, hv₀] at hc
                exact hc
            · next hne =>
                simp only [hne, ↓reduceIte] at hclean'
                exact hinv k v hclean' hc
        · cases hstep
    | evict k₀ =>
        dsimp [cacheSystem, cacheExec] at hstep
        split at hstep
        · cases hstep
        · injection hstep with hEq
          subst hEq
          dsimp only at hclean' hc ⊢
          split at hc
          · cases hc
          · exact hinv k v hclean' hc

/-- Evicting a dirty entry is rejected, so unflushed writes are never silently dropped. -/
theorem cache_rejects_dirty_evict (s : CacheState) (k : Nat) (hdirty : s.dirty k = true) :
    cacheExec s (.evict k) = Except.error "dirty entry must be flushed before eviction" := by
  simp [cacheExec, hdirty]

/-- Non-vacuity: a `write` into the empty cache really caches the value. -/
theorem cache_nonvacuous : NonVacuous cacheSystem.toTransitionSystem := by
  refine ⟨⟨fun _ => none, fun _ => none, fun _ => false⟩, .write 1 5, _,
    Reachable.init ⟨fun _ => rfl, fun _ => rfl⟩, rfl, ?_⟩
  intro h
  have h1 := congrFun (congrArg CacheState.cache h) 1
  simp at h1

/-- After `write 1 5` and `flush 1` from the empty state, the value is in the backing store and
the entry is clean, so the coherence statement applies to a real cached entry. -/
theorem cache_write_flush_reachable :
    ∃ s, Reachable cacheSystem.toTransitionSystem s ∧
      s.cache 1 = some 5 ∧ s.backing 1 = some 5 ∧ s.dirty 1 = false := by
  have h0 : Reachable cacheSystem.toTransitionSystem ⟨fun _ => none, fun _ => none, fun _ => false⟩ :=
    Reachable.init ⟨fun _ => rfl, fun _ => rfl⟩
  have h1 := Reachable.step (a := CacheAct.write 1 5) h0 rfl
  have h2 := Reachable.step (a := CacheAct.flush 1) h1 rfl
  exact ⟨_, h2, rfl, rfl, rfl⟩

/-! #### Write-ahead log -/

/-- Write-ahead log with a durable-prefix watermark. -/
structure WalState where
  entries : List String
  flushed : Nat

/-- WAL operations: append a record, or flush everything appended so far. -/
inductive WalAct where
  | append (entry : String)
  | flush

/-- Executable WAL step. -/
def walExec (s : WalState) (a : WalAct) : Option WalState :=
  match a with
  | .append entry => some { s with entries := s.entries ++ [entry] }
  | .flush => some { s with flushed := s.entries.length }

/-- WAL system starting with an empty log. -/
def walSystem : FuncSystem WalState WalAct where
  init s := s.entries = [] ∧ s.flushed = 0
  exec := walExec

/-- The WAL is append-only: every step keeps the old log as a prefix of the new one. -/
theorem wal_append_only :
    AppendOnlyLogSpec walSystem.toTransitionSystem (fun s => s.entries) := by
  intro a s s' hstep
  dsimp [FuncSystem.toTransitionSystem, walSystem, walExec] at hstep
  cases a with
  | append entry =>
      injection hstep with hEq
      subst hEq
      exact List.prefix_append _ _
  | flush =>
      injection hstep with hEq
      subst hEq
      exact List.prefix_refl _

/-- The WAL never shrinks. -/
theorem wal_length_monotonic :
    Patterns.Monotonic walSystem.toTransitionSystem (fun s => s.entries.length) :=
  wal_append_only.length_monotonic

/-- The durable watermark never points past the end of the log. -/
theorem wal_flushed_within_log :
    IsInvariant walSystem.toTransitionSystem (fun s => s.flushed ≤ s.entries.length) := by
  refine walSystem.isInvariant_of_exec ?_ ?_
  · intro s ⟨_, hflushed⟩
    rw [hflushed]
    exact Nat.zero_le _
  · intro s a s' hle hstep
    dsimp [walSystem, walExec] at hstep
    cases a with
    | append entry =>
        injection hstep with hEq
        subst hEq
        dsimp only
        rw [List.length_append]
        omega
    | flush =>
        injection hstep with hEq
        subst hEq
        exact Nat.le_refl _

/-- Non-vacuity: appending to the empty log really extends it. -/
theorem wal_nonvacuous : NonVacuous walSystem.toTransitionSystem := by
  refine ⟨⟨[], 0⟩, .append "a", ⟨["a"], 0⟩, Reachable.init ⟨rfl, rfl⟩, rfl, ?_⟩
  intro h
  have hlen := congrArg (fun s => s.entries.length) h
  simp at hlen

/-! #### Length-prefixed framed codec -/

/-- A versioned frame carrying a payload of bytes. -/
structure TaggedFrame where
  version : Nat
  payload : List Nat
  deriving DecidableEq

/-- Magic number opening every encoded frame. -/
def frameMagic : Nat := 0xA5

/-- Encode a frame as `magic :: version :: length :: payload`. -/
def encodeFrame (f : TaggedFrame) : List Nat :=
  frameMagic :: f.version :: f.payload.length :: f.payload

/-- Decode a frame. Decoding fails on a short header, a wrong magic number, or a length prefix
that does not match the number of payload bytes present. -/
def decodeFrame (raw : List Nat) : Option TaggedFrame :=
  match raw with
  | magic :: version :: len :: payload =>
      if magic = frameMagic ∧ payload.length = len then
        some { version := version, payload := payload }
      else
        none
  | _ => none

/-- `encodeFrame` and `decodeFrame` satisfy `CodecSpec` (`RoundTrip`). -/
theorem frame_codec_roundtrip : CodecSpec encodeFrame decodeFrame := by
  intro f
  simp [encodeFrame, decodeFrame]

/-- The decoder accepts canonical encodings only: anything it decodes re-encodes to the same
bytes. -/
theorem frame_decode_canonical (raw : List Nat) (f : TaggedFrame)
    (h : decodeFrame raw = some f) : encodeFrame f = raw := by
  unfold decodeFrame at h
  split at h
  · next magic version len payload =>
      split at h
      · next hok =>
          injection h with hEq
          subst hEq
          simp [encodeFrame, hok.1, hok.2]
      · cases h
  · cases h

/-- Distinct frames never share an encoding. -/
theorem frame_encode_injective : Function.Injective encodeFrame :=
  Patterns.RoundTrip.injective frame_codec_roundtrip

/-- The decoder really fails: on a truncated header, a wrong magic number, and a length prefix
that disagrees with the payload. -/
theorem frame_decode_rejects_malformed :
    decodeFrame [] = none ∧ decodeFrame [frameMagic, 1] = none ∧
    decodeFrame [0, 1, 2, 7, 8] = none ∧ decodeFrame [frameMagic, 1, 3, 7, 8] = none := by
  refine ⟨rfl, rfl, ?_, ?_⟩ <;> simp [decodeFrame, frameMagic]

end Example

end InvariantDB.Domains.Storage
