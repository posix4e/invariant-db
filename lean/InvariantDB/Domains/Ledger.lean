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

end InvariantDB.Domains.Ledger
