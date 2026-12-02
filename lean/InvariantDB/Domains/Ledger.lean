/-
Copyright (c) 2026 Alex Newman. All rights reserved.
Released under MIT license as described in the file LICENSE.
-/

module

public import Mathlib.Algebra.BigOperators.Finsupp.Basic
public import InvariantDB.Core.Patterns

@[expose] public section

namespace InvariantDB.Domains.Ledger

open InvariantDB.Core

universe u v w z

/-- Total supply across all finitely supported account balances. -/
noncomputable def totalSupply {Account : Type w} {Amount : Type z} [AddCommMonoid Amount]
    (bal : Account →₀ Amount) : Amount :=
  bal.sum (fun _ v => v)

/-- The empty ledger has zero total supply. -/
theorem totalSupply_zero {Account : Type w} {Amount : Type z} [AddCommMonoid Amount] :
    totalSupply (0 : Account →₀ Amount) = 0 :=
  Finsupp.sum_zero_index

/-- A ledger holding a single balance has that balance as its total supply. -/
theorem totalSupply_single {Account : Type w} {Amount : Type z} [AddCommMonoid Amount]
    (a : Account) (v : Amount) : totalSupply (Finsupp.single a v) = v :=
  Finsupp.sum_single_index rfl

/-- Finsupp sum decomposition: total supply is additive in the balance map. -/
theorem totalSupply_add {Account : Type w} {Amount : Type z} [AddCommMonoid Amount]
    (f g : Account →₀ Amount) : totalSupply (f + g) = totalSupply f + totalSupply g :=
  Finsupp.sum_add_index' (fun _ => rfl) (fun _ _ _ => rfl)

/-- Over a group of amounts, total supply is subtractive in the balance map. -/
theorem totalSupply_sub {Account : Type w} {Amount : Type z} [AddCommGroup Amount]
    (f g : Account →₀ Amount) : totalSupply (f - g) = totalSupply f - totalSupply g :=
  Finsupp.sum_sub_index (fun _ _ _ => rfl)

/-- Specification bundle for a closed ledger transition system. -/
structure ClosedLedgerSpec {State : Type u} {Act : Type v} (Account : Type w) (Amount : Type z)
    [AddCommMonoid Amount] [LE Amount] (ts : TransitionSystem State Act) where
  /-- Mapping from states to finitely supported account balances. -/
  balances : State → (Account →₀ Amount)
  /-- Accounts exempt from non-negativity (e.g., mint/burn or clearing accounts). -/
  exempt : Set Account
  /-- Per-action footprint of accounts whose balances may change. -/
  touched : Act → Set Account
  /-- All non-exempt accounts remain non-negative on reachable states. -/
  nonNeg : IsInvariant ts (Patterns.NonNegative exempt (fun s a => balances s a))
  /-- Total supply is conserved across every transition. -/
  conserved : Patterns.Conserved ts (fun s => totalSupply (balances s))
  /-- Untouched accounts remain unchanged across every transition. -/
  isolated : Patterns.Frame ts touched (fun s a => balances s a)

/-- If all initial states have zero balances, total supply remains zero on all reachable states. -/
theorem ClosedLedgerSpec.zero_net_supply {State : Type u} {Act : Type v} {Account : Type w}
    {Amount : Type z} [AddCommMonoid Amount] [LE Amount] {ts : TransitionSystem State Act}
    (spec : ClosedLedgerSpec Account Amount ts)
    (hinit : ∀ s, ts.init s → spec.balances s = 0) :
    IsInvariant ts (fun s => totalSupply (spec.balances s) = 0) := by
  apply spec.conserved.const_on_reachable 0
  intro s hs
  rw [totalSupply, hinit s hs, Finsupp.sum_zero_index]

/-- Open ledger with explicit mint/burn net issuance `netIssued`. -/
structure OpenLedgerSpec {State : Type u} {Act : Type v} (Account : Type w) (Amount : Type z)
    [AddCommMonoid Amount] [LE Amount] (ts : TransitionSystem State Act) where
  balances : State → (Account →₀ Amount)
  netIssued : State → Amount
  exempt : Set Account
  nonNeg : IsInvariant ts (Patterns.NonNegative exempt (fun s a => balances s a))
  supplyMatchesIssuance : IsInvariant ts (fun s => totalSupply (balances s) = netIssued s)

/-- Fee-splitting ledger: user balances + fee clearing balance remain conserved. -/
structure FeeLedgerSpec {State : Type u} {Act : Type v} (Account : Type w) (Amount : Type z)
    [AddCommMonoid Amount] [LE Amount] (ts : TransitionSystem State Act) where
  balances : State → (Account →₀ Amount)
  feePool : State → Amount
  exempt : Set Account
  nonNeg : IsInvariant ts (Patterns.NonNegative exempt (fun s a => balances s a))
  totalConserved : Patterns.Conserved ts (fun s => totalSupply (balances s) + feePool s)

/-- Pending-hold ledger invariant: reserved holds never exceed posted balance for any account. -/
def HoldLedgerInvariant {State : Type u} {Account : Type v} {Amount : Type w} [LE Amount]
    (balance reserved : State → Account → Amount) (s : State) : Prop :=
  ∀ a, reserved s a ≤ balance s a

/-- Idempotent transaction keys: replaying an already-processed transaction ID is a no-op. -/
def IdempotentTxSpec {State : Type u} {Act : Type v} {TxId : Type w}
    (ts : TransitionSystem State Act) (txOf : Act → Option TxId) (seen : State → Set TxId) :
    Prop :=
  ∀ a s s' tid, txOf a = some tid → tid ∈ seen s → ts.step a s s' → s' = s

/-! ### Worked Example: Two-Account Double-Entry Ledger with Holds & Idempotency -/

namespace Example

/-- Minimal two-account double-entry state with pending holds and processed tx IDs. -/
structure LedgerState where
  balA : Nat
  balB : Nat
  holdA : Nat
  processed : List Nat
  deriving DecidableEq

/-- Actions for closed transfer, hold placement, and idempotent transfer by txId. -/
inductive LedgerAct where
  | transferAB (txId : Nat) (amount : Nat)
  | placeHoldA (amount : Nat)

/-- Total supply across accounts A and B. -/
def twoAcctSupply (s : LedgerState) : Nat :=
  s.balA + s.balB

/-- Executable double-entry step function enforcing holds and idempotent tx IDs. -/
def ledgerExec (s : LedgerState) (a : LedgerAct) : Except String LedgerState :=
  match a with
  | .transferAB txId amt =>
      if txId ∈ s.processed then
        Except.ok s
      else if amt + s.holdA ≤ s.balA then
        Except.ok
          { s with
            balA := s.balA - amt
            balB := s.balB + amt
            processed := txId :: s.processed }
      else
        Except.error "insufficient available balance"
  | .placeHoldA amt =>
      if s.holdA + amt ≤ s.balA then
        Except.ok { s with holdA := s.holdA + amt }
      else
        Except.error "insufficient unheld balance"

/-- Executable double-entry ledger system. -/
def doubleEntrySystem (initA initB : Nat) : ExceptSystem LedgerState LedgerAct String where
  init s := s.balA = initA ∧ s.balB = initB ∧ s.holdA = 0 ∧ s.processed = []
  exec := ledgerExec

/-- Total supply `balA + balB` is conserved across every step. -/
theorem double_entry_conserved (initA initB : Nat) :
    Patterns.Conserved (doubleEntrySystem initA initB).toTransitionSystem twoAcctSupply := by
  intro a s s' hstep
  dsimp [ExceptSystem.toTransitionSystem, doubleEntrySystem] at hstep
  cases a with
  | transferAB txId amt =>
      dsimp [ledgerExec] at hstep
      split at hstep
      · injection hstep with hEq
        subst hEq
        rfl
      · split at hstep
        · next hle =>
            injection hstep with hEq
            subst hEq
            dsimp [twoAcctSupply]
            omega
        · cases hstep
  | placeHoldA amt =>
      dsimp [ledgerExec] at hstep
      split at hstep
      · injection hstep with hEq
        subst hEq
        rfl
      · cases hstep

/-- Pending hold `holdA ≤ balA` holds on all reachable states. -/
theorem double_entry_hold_bound (initA initB : Nat) :
    IsInvariant (doubleEntrySystem initA initB).toTransitionSystem
      (fun s => s.holdA ≤ s.balA) := by
  refine (doubleEntrySystem initA initB).isInvariant_of_exec ?_ ?_
  · intro s ⟨_, _, hh, _⟩
    omega
  · intro s a s' hhold hstep
    cases a with
    | transferAB txId amt =>
        dsimp [doubleEntrySystem, ledgerExec] at hstep
        split at hstep
        · injection hstep with hEq
          subst hEq
          exact hhold
        · split at hstep
          · next hle =>
              injection hstep with hEq
              subst hEq
              dsimp
              omega
          · cases hstep
    | placeHoldA amt =>
        dsimp [doubleEntrySystem, ledgerExec] at hstep
        split at hstep
        · next hle =>
            injection hstep with hEq
            subst hEq
            exact hle
        · cases hstep

/-- The two accounts of the double-entry example. -/
inductive Acct where
  | A
  | B
  deriving DecidableEq

/-- Finitely supported balance map of the double-entry state. -/
noncomputable def ledgerBalances (s : LedgerState) : Acct →₀ Nat :=
  Finsupp.single Acct.A s.balA + Finsupp.single Acct.B s.balB

/-- Pending holds per account (only account `A` can carry a hold). -/
def ledgerHeld (s : LedgerState) : Acct → Nat
  | .A => s.holdA
  | .B => 0

/-- Accounts whose balance an action may change. -/
def ledgerTouched : LedgerAct → Set Acct
  | .transferAB _ _ => {Acct.A, Acct.B}
  | .placeHoldA _ => ∅

/-- Idempotency key carried by each action, if any. -/
def ledgerTxId : LedgerAct → Option Nat
  | .transferAB txId _ => some txId
  | .placeHoldA _ => none

theorem ledgerBalances_A (s : LedgerState) : ledgerBalances s Acct.A = s.balA := by
  simp [ledgerBalances]

theorem ledgerBalances_B (s : LedgerState) : ledgerBalances s Acct.B = s.balB := by
  simp [ledgerBalances]

/-- The `Finsupp` total supply of the example is `balA + balB`. -/
theorem totalSupply_ledgerBalances (s : LedgerState) :
    totalSupply (ledgerBalances s) = twoAcctSupply s := by
  rw [ledgerBalances, totalSupply_add, totalSupply_single, totalSupply_single]
  rfl

/-- `totalSupply` of the `Finsupp` balance map is conserved across every step. -/
theorem double_entry_supply_conserved (initA initB : Nat) :
    Patterns.Conserved (doubleEntrySystem initA initB).toTransitionSystem
      (fun s => totalSupply (ledgerBalances s)) := by
  intro a s s' hstep
  simp only [totalSupply_ledgerBalances]
  exact double_entry_conserved initA initB a s s' hstep

/-- Total supply equals `initA + initB` on every reachable state. -/
theorem double_entry_total_supply (initA initB : Nat) :
    IsInvariant (doubleEntrySystem initA initB).toTransitionSystem
      (fun s => totalSupply (ledgerBalances s) = initA + initB) := by
  refine (double_entry_supply_conserved initA initB).const_on_reachable _ ?_
  intro s ⟨hA, hB, _, _⟩
  rw [totalSupply_ledgerBalances, twoAcctSupply, hA, hB]

/-- Placing a hold never changes a balance; only transfers touch accounts `A` and `B`. -/
theorem double_entry_frame (initA initB : Nat) :
    Patterns.Frame (doubleEntrySystem initA initB).toTransitionSystem ledgerTouched
      (fun s k => ledgerBalances s k) := by
  intro a s s' hstep k hk
  cases a with
  | transferAB txId amt =>
      cases k
      · exact absurd (Set.mem_insert _ _) hk
      · exact absurd (Set.mem_insert_of_mem _ rfl) hk
  | placeHoldA amt =>
      dsimp [ExceptSystem.toTransitionSystem, doubleEntrySystem, ledgerExec] at hstep
      split at hstep
      · injection hstep with hEq
        subst hEq
        rfl
      · cases hstep

/-- The double-entry example satisfies the whole `ClosedLedgerSpec` bundle. Balances are `Nat`,
so the non-negativity field is immediate here; see `signedLedgerSpec` for a ledger over `Int`
where it is a real obligation. -/
noncomputable def doubleEntrySpec (initA initB : Nat) :
    ClosedLedgerSpec Acct Nat (doubleEntrySystem initA initB).toTransitionSystem where
  balances := ledgerBalances
  exempt := ∅
  touched := ledgerTouched
  nonNeg := fun _ _ _ _ => Nat.zero_le _
  conserved := double_entry_supply_conserved initA initB
  isolated := double_entry_frame initA initB

/-- `HoldLedgerInvariant` holds on every reachable state: holds never exceed posted balances. -/
theorem double_entry_hold_invariant (initA initB : Nat) :
    IsInvariant (doubleEntrySystem initA initB).toTransitionSystem
      (HoldLedgerInvariant (fun s k => ledgerBalances s k) ledgerHeld) := by
  intro s hreach k
  cases k
  · show s.holdA ≤ ledgerBalances s Acct.A
    rw [ledgerBalances_A]
    exact double_entry_hold_bound initA initB s hreach
  · exact Nat.zero_le _

/-- Replaying a transfer whose `txId` was already processed leaves the state unchanged. -/
theorem double_entry_idempotent_tx (initA initB : Nat) :
    IdempotentTxSpec (doubleEntrySystem initA initB).toTransitionSystem ledgerTxId
      (fun s => {t | t ∈ s.processed}) := by
  intro a s s' tid htx hseen hstep
  cases a with
  | transferAB txId amt =>
      injection htx with htx
      subst htx
      have hmem : txId ∈ s.processed := hseen
      simp [ExceptSystem.toTransitionSystem, doubleEntrySystem, ledgerExec, hmem] at hstep
      exact hstep.symm
  | placeHoldA amt => cases htx

/-- Every accepted transfer records its `txId` as processed. -/
theorem double_entry_records_tx (initA initB : Nat) (txId amt : Nat) (s s' : LedgerState)
    (hstep : (doubleEntrySystem initA initB).toTransitionSystem.step (.transferAB txId amt) s s') :
    txId ∈ s'.processed := by
  dsimp [ExceptSystem.toTransitionSystem, doubleEntrySystem, ledgerExec] at hstep
  split at hstep
  · next hmem =>
      injection hstep with hEq
      subst hEq
      exact hmem
  · split at hstep
    · injection hstep with hEq
      subst hEq
      exact List.mem_cons_self
    · cases hstep

/-- Submitting the same transfer twice in a row moves the money once. -/
theorem double_entry_transfer_idempotent (initA initB txId amt : Nat) :
    Patterns.Idempotent (doubleEntrySystem initA initB).toTransitionSystem
      (.transferAB txId amt) := by
  intro s s₁ s₂ h₁ h₂
  exact double_entry_idempotent_tx initA initB _ s₁ s₂ txId rfl
    (double_entry_records_tx initA initB txId amt s s₁ h₁) h₂

/-- Non-vacuity: with opening balances `10` and `5`, a transfer of `3` really moves money. -/
theorem double_entry_nonvacuous : NonVacuous (doubleEntrySystem 10 5).toTransitionSystem :=
  ⟨⟨10, 5, 0, []⟩, .transferAB 1 3, ⟨7, 8, 0, [1]⟩, Reachable.init ⟨rfl, rfl, rfl, rfl⟩, rfl,
    by decide⟩

/-- A transfer that would dip into held funds is rejected. -/
theorem double_entry_rejects_overdraft :
    ledgerExec ⟨10, 5, 4, []⟩ (.transferAB 1 7) =
      Except.error "insufficient available balance" :=
  rfl

/-! ### Worked Example: Signed Ledger with an Exempt Treasury (`Int` balances) -/

/-- Account id of the treasury, the only account allowed to carry a negative balance. -/
def treasury : Nat := 0

/-- Actions of the signed ledger. -/
inductive SignedAct where
  | transfer (src dst amt : Nat)

/-- Signed double-entry ledger over arbitrarily many accounts. All balances start at zero; the
treasury funds users by going negative, and every other account must cover its debits. -/
def signedLedger : TransitionSystem (Nat →₀ Int) SignedAct where
  init s := s = 0
  step a s s' :=
    match a with
    | .transfer src dst amt =>
        (src = treasury ∨ (amt : Int) ≤ s src) ∧
        s' = s + Finsupp.single dst (amt : Int) - Finsupp.single src (amt : Int)

/-- Accounts touched by a signed-ledger action. -/
def signedTouched : SignedAct → Set Nat
  | .transfer src dst _ => {src, dst}

/-- Balance of account `k` after a transfer. -/
theorem signed_transfer_apply (s : Nat →₀ Int) (src dst amt k : Nat) :
    (s + Finsupp.single dst (amt : Int) - Finsupp.single src (amt : Int)) k =
      s k + (if dst = k then (amt : Int) else 0) - (if src = k then (amt : Int) else 0) := by
  simp [Finsupp.single_apply]

/-- Transfers conserve the `Finsupp` total supply. -/
theorem signed_ledger_conserved :
    Patterns.Conserved signedLedger (fun s => totalSupply s) := by
  intro a s s' hstep
  cases a with
  | transfer src dst amt =>
      obtain ⟨_, hEq⟩ := hstep
      subst hEq
      dsimp only
      rw [totalSupply_sub, totalSupply_add, totalSupply_single, totalSupply_single]
      omega

/-- A transfer changes the balances of its source and destination only. -/
theorem signed_ledger_frame :
    Patterns.Frame signedLedger signedTouched (fun s k => s k) := by
  intro a s s' hstep k hk
  cases a with
  | transfer src dst amt =>
      obtain ⟨_, hEq⟩ := hstep
      subst hEq
      have hsrc : src ≠ k := fun h => hk (h ▸ Set.mem_insert _ _)
      have hdst : dst ≠ k := fun h => hk (h ▸ Set.mem_insert_of_mem _ rfl)
      dsimp only
      rw [signed_transfer_apply]
      simp only [hsrc, hdst, ↓reduceIte]
      omega

/-- Every account except the treasury keeps a non-negative balance on all reachable states. -/
theorem signed_ledger_nonneg :
    IsInvariant signedLedger (Patterns.NonNegative {treasury} (fun s k => s k)) := by
  refine (Patterns.NonNegative.isInductive_of_frame signed_ledger_frame ?_ ?_).isInvariant
  · intro s hs k _
    rw [hs]
    exact le_refl _
  · intro a s s' hnn hstep k _ hk
    cases a with
    | transfer src dst amt =>
        obtain ⟨hguard, hEq⟩ := hstep
        subst hEq
        have hk0 : 0 ≤ s k := hnn k hk
        rw [signed_transfer_apply]
        by_cases hsrc : src = k
        · subst hsrc
          have hcover : (amt : Int) ≤ s src := hguard.resolve_left hk
          simp only [↓reduceIte]
          split <;> omega
        · simp only [hsrc, ↓reduceIte]
          split <;> omega

/-- The signed ledger satisfies the whole `ClosedLedgerSpec` bundle with the treasury exempt. -/
def signedLedgerSpec : ClosedLedgerSpec Nat Int signedLedger where
  balances := fun s => s
  exempt := {treasury}
  touched := signedTouched
  nonNeg := signed_ledger_nonneg
  conserved := signed_ledger_conserved
  isolated := signed_ledger_frame

/-- Net supply is zero on every reachable state: user balances are backed by treasury debt. -/
theorem signed_ledger_zero_supply :
    IsInvariant signedLedger (fun s => totalSupply s = 0) :=
  signedLedgerSpec.zero_net_supply (fun _ hs => hs)

/-- Non-vacuity: the treasury funds account `1` with `5` units and itself goes to `-5`, so the
exemption is genuinely needed. -/
theorem signed_ledger_nonvacuous :
    NonVacuous signedLedger ∧
    ∃ s, Reachable signedLedger s ∧ s 1 = 5 ∧ s treasury = -5 := by
  have h0 : Reachable signedLedger 0 := Reachable.init rfl
  have hstep : signedLedger.step (.transfer treasury 1 5) 0
      (0 + Finsupp.single 1 (5 : Int) - Finsupp.single treasury (5 : Int)) :=
    ⟨Or.inl rfl, rfl⟩
  have h1 : (0 + Finsupp.single 1 (5 : Int) - Finsupp.single treasury (5 : Int) : Nat →₀ Int) 1
      = 5 := by
    simp [treasury]
  refine ⟨⟨0, _, _, h0, hstep, ?_⟩, _, Reachable.step h0 hstep, h1, ?_⟩
  · intro h
    rw [h] at h1
    simp at h1
  · simp [treasury]

/-- A non-treasury account cannot overdraw: with balance `5`, a debit of `6` is not enabled. -/
theorem signed_ledger_rejects_overdraft (s' : Nat →₀ Int) :
    ¬ signedLedger.step (.transfer 1 2 6) (Finsupp.single 1 (5 : Int)) s' := by
  rintro ⟨hguard, _⟩
  rcases hguard with h | h
  · simp [treasury] at h
  · simp at h

/-! ### Worked Example: Open Ledger with Mint and Burn -/

/-- Open-ledger state: balances plus the running net issuance. -/
structure MintState where
  bal : Nat →₀ Int
  issued : Int

/-- Mint credits an account and raises net issuance; burn does the reverse. -/
inductive MintAct where
  | mint (acct amt : Nat)
  | burn (acct amt : Nat)

/-- Open ledger: burning requires the account to hold the burned amount. -/
def mintLedger : TransitionSystem MintState MintAct where
  init s := s.bal = 0 ∧ s.issued = 0
  step a s s' :=
    match a with
    | .mint acct amt =>
        s' = { bal := s.bal + Finsupp.single acct (amt : Int), issued := s.issued + amt }
    | .burn acct amt =>
        (amt : Int) ≤ s.bal acct ∧
        s' = { bal := s.bal - Finsupp.single acct (amt : Int), issued := s.issued - amt }

/-- Total supply always equals tracked net issuance. -/
theorem mint_ledger_supply_matches :
    IsInvariant mintLedger (fun s => totalSupply s.bal = s.issued) := by
  apply IsInductive.isInvariant
  refine { init_holds := ?_, step_preserves := ?_ }
  · intro s ⟨hbal, hiss⟩
    rw [hbal, hiss, totalSupply_zero]
  · intro a s s' hs hstep
    cases a with
    | mint acct amt =>
        subst hstep
        dsimp only at hs ⊢
        rw [totalSupply_add, totalSupply_single, hs]
    | burn acct amt =>
        obtain ⟨_, hEq⟩ := hstep
        subst hEq
        dsimp only at hs ⊢
        rw [totalSupply_sub, totalSupply_single, hs]

/-- No account balance ever goes negative (no exempt accounts). -/
theorem mint_ledger_nonneg :
    IsInvariant mintLedger (Patterns.NonNegative ∅ (fun s k => s.bal k)) := by
  apply IsInductive.isInvariant
  refine { init_holds := ?_, step_preserves := ?_ }
  · intro s ⟨hbal, _⟩ k _
    dsimp only
    rw [hbal]
    exact le_refl _
  · intro a s s' hnn hstep k hk
    have hk0 : 0 ≤ s.bal k := hnn k hk
    cases a with
    | mint acct amt =>
        subst hstep
        dsimp only
        rw [Finsupp.add_apply, Finsupp.single_apply]
        split <;> omega
    | burn acct amt =>
        obtain ⟨hcover, hEq⟩ := hstep
        subst hEq
        dsimp only
        rw [Finsupp.sub_apply, Finsupp.single_apply]
        split
        · next h => subst h; omega
        · omega

/-- The mint/burn ledger satisfies the whole `OpenLedgerSpec` bundle. -/
def mintLedgerSpec : OpenLedgerSpec Nat Int mintLedger where
  balances := fun s => s.bal
  netIssued := fun s => s.issued
  exempt := ∅
  nonNeg := mint_ledger_nonneg
  supplyMatchesIssuance := mint_ledger_supply_matches

/-- Non-vacuity: minting `5` to account `1` really raises net issuance from `0` to `5`. -/
theorem mint_ledger_nonvacuous : NonVacuous mintLedger := by
  refine ⟨⟨0, 0⟩, .mint 1 5, _, Reachable.init ⟨rfl, rfl⟩, rfl, ?_⟩
  intro h
  have hiss := congrArg MintState.issued h
  simp at hiss

/-- Burning more than an account holds is not enabled. -/
theorem mint_ledger_rejects_overburn (s' : MintState) :
    ¬ mintLedger.step (.burn 1 6) ⟨Finsupp.single 1 (5 : Int), 5⟩ s' := by
  rintro ⟨hcover, _⟩
  simp at hcover

/-! ### Worked Example: Fee-Splitting Ledger with a Fee Pool -/

/-- Fee-ledger state: user balances plus the fee clearing pool. -/
structure FeeState where
  bal : Nat →₀ Int
  feePool : Int

/-- A transfer pays `fee` into the pool on top of `amt`; a sweep pays the pool out. -/
inductive FeeAct where
  | transfer (src dst amt fee : Nat)
  | sweepFees (dst : Nat)

/-- Fee-splitting ledger: the sender must cover amount plus fee. -/
def feeLedger : TransitionSystem FeeState FeeAct where
  init s := s.feePool = 0 ∧ ∀ k, 0 ≤ s.bal k
  step a s s' :=
    match a with
    | .transfer src dst amt fee =>
        (amt : Int) + (fee : Int) ≤ s.bal src ∧
        s' = { bal := s.bal + Finsupp.single dst (amt : Int) -
                 Finsupp.single src ((amt : Int) + (fee : Int))
               feePool := s.feePool + fee }
    | .sweepFees dst =>
        s' = { bal := s.bal + Finsupp.single dst s.feePool, feePool := 0 }

/-- User balances plus the fee pool are conserved across every step. -/
theorem fee_ledger_conserved :
    Patterns.Conserved feeLedger (fun s => totalSupply s.bal + s.feePool) := by
  intro a s s' hstep
  cases a with
  | transfer src dst amt fee =>
      obtain ⟨_, hEq⟩ := hstep
      subst hEq
      dsimp only
      rw [totalSupply_sub, totalSupply_add, totalSupply_single, totalSupply_single]
      omega
  | sweepFees dst =>
      subst hstep
      dsimp only
      rw [totalSupply_add, totalSupply_single]
      omega

/-- Inductive strengthening: all balances and the fee pool stay non-negative. -/
theorem fee_ledger_nonneg_inductive :
    IsInductive feeLedger (fun s => (∀ k, 0 ≤ s.bal k) ∧ 0 ≤ s.feePool) := by
  refine { init_holds := ?_, step_preserves := ?_ }
  · intro s ⟨hpool, hbal⟩
    exact ⟨hbal, by omega⟩
  · intro a s s' ⟨hbal, hpool⟩ hstep
    cases a with
    | transfer src dst amt fee =>
        obtain ⟨hcover, hEq⟩ := hstep
        subst hEq
        refine ⟨fun k => ?_, by dsimp only; omega⟩
        have hk0 := hbal k
        dsimp only
        rw [Finsupp.sub_apply, Finsupp.add_apply, Finsupp.single_apply, Finsupp.single_apply]
        by_cases hsrc : src = k
        · subst hsrc
          simp only [↓reduceIte]
          split <;> omega
        · simp only [hsrc, ↓reduceIte]
          split <;> omega
    | sweepFees dst =>
        subst hstep
        refine ⟨fun k => ?_, le_refl _⟩
        have hk0 := hbal k
        dsimp only
        rw [Finsupp.add_apply, Finsupp.single_apply]
        split <;> omega

/-- No user balance ever goes negative (no exempt accounts). -/
theorem fee_ledger_nonneg :
    IsInvariant feeLedger (Patterns.NonNegative ∅ (fun s k => s.bal k)) :=
  isInvariant_of_strengthening fee_ledger_nonneg_inductive (fun _ h k _ => h.1 k)

/-- The fee ledger satisfies the whole `FeeLedgerSpec` bundle. -/
def feeLedgerSpec : FeeLedgerSpec Nat Int feeLedger where
  balances := fun s => s.bal
  feePool := fun s => s.feePool
  exempt := ∅
  nonNeg := fee_ledger_nonneg
  totalConserved := fee_ledger_conserved

/-- Non-vacuity: from an opening balance of `100`, a transfer of `10` with fee `1` really moves
the fee pool from `0` to `1`. -/
theorem fee_ledger_nonvacuous : NonVacuous feeLedger := by
  have hinit : feeLedger.init ⟨Finsupp.single 1 (100 : Int), 0⟩ := by
    refine ⟨rfl, fun k => ?_⟩
    dsimp only
    rw [Finsupp.single_apply]
    split <;> omega
  refine ⟨⟨Finsupp.single 1 (100 : Int), 0⟩, .transfer 1 2 10 1, _, Reachable.init hinit,
    ⟨by simp, rfl⟩, ?_⟩
  intro h
  have hpool := congrArg FeeState.feePool h
  simp at hpool

end Example

end InvariantDB.Domains.Ledger
