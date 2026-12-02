/-
Copyright (c) 2026 Alex Newman. All rights reserved.
Released under MIT license as described in the file LICENSE.
-/

module

public import Mathlib.Algebra.BigOperators.Finsupp.Basic
public import InvariantDB.Core.Patterns

@[expose] public section

namespace InvariantDB.Domains.Allocation

open InvariantDB.Core

universe u v w z

/-- Total allocated quantity across all holders does not exceed `capacity`. -/
noncomputable def CapacityBound {State : Type u} {Holder : Type v} {Qty : Type w}
    [AddCommMonoid Qty] [LE Qty]
    (alloc : State → (Holder →₀ Qty)) (capacity : State → Qty) (s : State) : Prop :=
  (alloc s).sum (fun _ q => q) ≤ capacity s

/-- Pairwise disjoint resource/interval bookings across distinct owners. -/
def DisjointBookings {State : Type u} {Owner : Type v} {Slot : Type w}
    (bookings : State → Owner → Set Slot) (s : State) : Prop :=
  Patterns.DisjointAlloc bookings s

/-- Conservation across inventory buckets: `available + reserved + consumed = total`. -/
def ReservationConservation {State : Type u} {Qty : Type v} [Add Qty]
    (available reserved consumed total : State → Qty) (s : State) : Prop :=
  available s + reserved s + consumed s = total s

/-! ### Worked Example: Bounded Inventory Reservation & Consumption -/

namespace Example

/-- Inventory bucket counts for a single SKU. -/
structure InventoryState where
  available : Nat
  reserved : Nat
  consumed : Nat
  total : Nat

/-- Inventory lifecycle actions. -/
inductive InventoryAct where
  | reserve (qty : Nat)
  | release (qty : Nat)
  | consume (qty : Nat)

/-- Executable inventory transition guarding stock sufficiency before each state update. -/
def inventoryExec (s : InventoryState) (a : InventoryAct) : Except String InventoryState :=
  match a with
  | .reserve q =>
      if q ≤ s.available then
        Except.ok { s with available := s.available - q, reserved := s.reserved + q }
      else
        Except.error "insufficient available stock"
  | .release q =>
      if q ≤ s.reserved then
        Except.ok { s with available := s.available + q, reserved := s.reserved - q }
      else
        Except.error "insufficient reserved stock"
  | .consume q =>
      if q ≤ s.reserved then
        Except.ok { s with reserved := s.reserved - q, consumed := s.consumed + q }
      else
        Except.error "insufficient reserved stock"

/-- Inventory system initialized with all stock available. -/
def inventorySystem (cap : Nat) : ExceptSystem InventoryState InventoryAct String where
  init s := s.available = cap ∧ s.reserved = 0 ∧ s.consumed = 0 ∧ s.total = cap
  exec := inventoryExec

/-- Total stock `available + reserved + consumed = total` is invariant across all transitions. -/
theorem inventory_conservation (cap : Nat) :
    IsInvariant (inventorySystem cap).toTransitionSystem
      (ReservationConservation
        (fun s => s.available) (fun s => s.reserved) (fun s => s.consumed) (fun s => s.total)) := by
  refine (inventorySystem cap).isInvariant_of_exec ?_ ?_
  · intro s ⟨ha, hr, hc, ht⟩
    dsimp [ReservationConservation]
    omega
  · intro s a s' hcons hstep
    dsimp [ReservationConservation] at hcons ⊢
    cases a with
    | reserve q =>
        dsimp [inventorySystem, inventoryExec] at hstep
        split at hstep
        · injection hstep with hEq
          subst hEq
          dsimp
          omega
        · cases hstep
    | release q =>
        dsimp [inventorySystem, inventoryExec] at hstep
        split at hstep
        · injection hstep with hEq
          subst hEq
          dsimp
          omega
        · cases hstep
    | consume q =>
        dsimp [inventorySystem, inventoryExec] at hstep
        split at hstep
        · injection hstep with hEq
          subst hEq
          dsimp
          omega
        · cases hstep

end Example

end InvariantDB.Domains.Allocation
