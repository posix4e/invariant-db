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

/-- Non-vacuity: reserving `2` of `5` units really moves stock between buckets. -/
theorem inventory_nonvacuous : NonVacuous (inventorySystem 5).toTransitionSystem := by
  refine ⟨⟨5, 0, 0, 5⟩, .reserve 2, ⟨3, 2, 0, 5⟩, Reachable.init ⟨rfl, rfl, rfl, rfl⟩, rfl, ?_⟩
  intro h
  have hres := congrArg InventoryState.reserved h
  simp at hres

/-! ### Worked Example: Interval Bookings under a Capacity Quota -/

/-- A booking of the half-open slot interval `[start, stop)` by `owner`. -/
structure Booking where
  owner : Nat
  start : Nat
  stop : Nat
  deriving DecidableEq

/-- Booking table. The list representation does not prevent overlapping entries; disjointness
is enforced by the overlap check in `book`. -/
structure BookingState where
  bookings : List Booking

/-- Booking actions. -/
inductive BookingAct where
  | book (owner start stop : Nat)
  | cancel (owner start stop : Nat)

/-- Number of slots consumed by a list of bookings. -/
def bookedSlotCount (bs : List Booking) : Nat :=
  (bs.map (fun b => b.stop - b.start)).sum

/-- Executable booking step: a booking is rejected if its interval is empty, if it would exceed
the capacity quota `cap`, or if it overlaps any existing booking. -/
def bookingExec (cap : Nat) (s : BookingState) (a : BookingAct) : Except String BookingState :=
  match a with
  | .book owner start stop =>
      if start < stop ∧ bookedSlotCount s.bookings + (stop - start) ≤ cap ∧
          ∀ b ∈ s.bookings, b.stop ≤ start ∨ stop ≤ b.start then
        Except.ok { bookings := { owner := owner, start := start, stop := stop } :: s.bookings }
      else
        Except.error "empty interval, over capacity, or overlapping booking"
  | .cancel owner start stop =>
      Except.ok
        { bookings :=
            s.bookings.filter (fun b => b ≠ { owner := owner, start := start, stop := stop }) }

/-- Booking system with a quota of `cap` slots, starting with no bookings. -/
def bookingSystem (cap : Nat) : ExceptSystem BookingState BookingAct String where
  init s := s.bookings = []
  exec := bookingExec cap

/-- Slots allocated to each owner, as a finitely supported map. -/
noncomputable def bookingAlloc (s : BookingState) : Nat →₀ Nat :=
  (s.bookings.map (fun b => Finsupp.single b.owner (b.stop - b.start))).sum

/-- The set of slots booked by `owner`. -/
def bookingSlots (s : BookingState) (owner : Nat) : Set Nat :=
  {t | ∃ b ∈ s.bookings, b.owner = owner ∧ b.start ≤ t ∧ t < b.stop}

/-- The `Finsupp` total of `bookingAlloc` is the number of booked slots. -/
theorem bookingAlloc_sum (s : BookingState) :
    (bookingAlloc s).sum (fun _ q => q) = bookedSlotCount s.bookings := by
  obtain ⟨bs⟩ := s
  dsimp only [bookingAlloc, bookedSlotCount]
  induction bs with
  | nil => exact Finsupp.sum_zero_index
  | cons b bs ih =>
      rw [List.map_cons, List.sum_cons, List.map_cons, List.sum_cons,
        Finsupp.sum_add_index' (fun _ => rfl) (fun _ _ _ => rfl),
        Finsupp.sum_single_index rfl, ih]

/-- Removing bookings never increases the number of booked slots. -/
theorem bookedSlotCount_filter_le (p : Booking → Bool) (bs : List Booking) :
    bookedSlotCount (bs.filter p) ≤ bookedSlotCount bs := by
  induction bs with
  | nil => exact Nat.le_refl _
  | cons b bs ih =>
      rw [List.filter_cons]
      dsimp only [bookedSlotCount] at ih ⊢
      split
      · rw [List.map_cons, List.sum_cons, List.map_cons, List.sum_cons]
        omega
      · rw [List.map_cons, List.sum_cons]
        omega

/-- Inductive strengthening for the booking example: the quota is respected and any two
distinct bookings occupy non-overlapping intervals. -/
def BookingsConsistent (cap : Nat) (s : BookingState) : Prop :=
  bookedSlotCount s.bookings ≤ cap ∧
  ∀ b ∈ s.bookings, ∀ c ∈ s.bookings, b ≠ c → b.stop ≤ c.start ∨ c.stop ≤ b.start

/-- `BookingsConsistent` is inductive. -/
theorem bookings_consistent_inductive (cap : Nat) :
    IsInductive (bookingSystem cap).toTransitionSystem (BookingsConsistent cap) := by
  refine (bookingSystem cap).isInductive_of_exec ?_ ?_
  · intro s hs
    refine ⟨?_, ?_⟩
    · rw [hs]
      exact Nat.zero_le _
    · intro b hb
      rw [hs] at hb
      cases hb
  · intro s a s' ⟨hcap, hdisj⟩ hstep
    cases a with
    | book owner start stop =>
        dsimp [bookingSystem, bookingExec] at hstep
        split at hstep
        · next hguard =>
            obtain ⟨_, hquota, hfree⟩ := hguard
            injection hstep with hEq
            subst hEq
            refine ⟨?_, ?_⟩
            · simp only [bookedSlotCount, List.map_cons, List.sum_cons] at hquota ⊢
              omega
            · intro b hb c hc hne
              rcases List.mem_cons.mp hb with eb | mb <;> rcases List.mem_cons.mp hc with ec | mc
              · exact absurd (eb.trans ec.symm) hne
              · subst eb
                exact (hfree c mc).symm
              · subst ec
                exact hfree b mb
              · exact hdisj b mb c mc hne
        · cases hstep
    | cancel owner start stop =>
        dsimp [bookingSystem, bookingExec] at hstep
        injection hstep with hEq
        subst hEq
        refine ⟨Nat.le_trans (bookedSlotCount_filter_le _ _) hcap, ?_⟩
        intro b hb c hc hne
        exact hdisj b (List.mem_filter.mp hb).1 c (List.mem_filter.mp hc).1 hne

/-- Total allocated slots never exceed the capacity quota on any reachable state. -/
theorem booking_capacity (cap : Nat) :
    IsInvariant (bookingSystem cap).toTransitionSystem
      (CapacityBound bookingAlloc (fun _ => cap)) := by
  refine isInvariant_of_strengthening (bookings_consistent_inductive cap) ?_
  intro s hs
  dsimp only [CapacityBound]
  rw [bookingAlloc_sum]
  exact hs.1

/-- Distinct owners hold pairwise disjoint slot sets on every reachable state. -/
theorem booking_disjoint (cap : Nat) :
    IsInvariant (bookingSystem cap).toTransitionSystem (DisjointBookings bookingSlots) := by
  refine isInvariant_of_strengthening (bookings_consistent_inductive cap) ?_
  intro s hs o₁ o₂ hne
  rw [Set.disjoint_left]
  rintro t ⟨b, hb, hbo, hbs, hbe⟩ ⟨c, hc, hco, hcs, hce⟩
  have hbc : b ≠ c := by
    intro h
    rw [h] at hbo
    exact hne (hbo.symm.trans hco)
  rcases hs.2 b hb c hc hbc with h | h <;> omega

/-- Non-vacuity: with a quota of `8`, owner `1` really books the slots `[0, 2)`. -/
theorem booking_nonvacuous : NonVacuous (bookingSystem 8).toTransitionSystem := by
  refine ⟨{ bookings := [] }, .book 1 0 2, { bookings := [⟨1, 0, 2⟩] }, Reachable.init rfl,
    ?_, ?_⟩
  · simp [ExceptSystem.toTransitionSystem, bookingSystem, bookingExec, bookedSlotCount]
  · intro h
    cases h

/-- An overlapping booking by another owner and a booking beyond the quota are both rejected. -/
theorem booking_rejects_overlap_and_overflow :
    bookingExec 8 { bookings := [⟨1, 0, 2⟩] } (.book 2 1 3) =
      Except.error "empty interval, over capacity, or overlapping booking" ∧
    bookingExec 8 { bookings := [⟨1, 0, 2⟩] } (.book 2 2 10) =
      Except.error "empty interval, over capacity, or overlapping booking" := by
  constructor <;> simp [bookingExec, bookedSlotCount]

end Example

end InvariantDB.Domains.Allocation
