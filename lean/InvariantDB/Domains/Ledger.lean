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

end Example

end InvariantDB.Domains.Ledger
