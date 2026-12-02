/-
Copyright (c) 2026 Alex Newman. All rights reserved.
Released under MIT license as described in the file LICENSE.
-/

import Mathlib.Algebra.BigOperators.Finsupp.Basic
import InvariantDB.Core.Patterns

namespace InvariantDB.Domains.Ledger

open InvariantDB.Core

/-- Total supply across all finitely supported account balances. -/
noncomputable def totalSupply {Account Amount : Type*} [AddCommMonoid Amount]
    (bal : Account →₀ Amount) : Amount :=
  bal.sum (fun _ v => v)

/-- Specification bundle for a closed ledger transition system. -/
structure ClosedLedgerSpec {State Act : Type*} (Account Amount : Type*)
    [AddCommMonoid Amount] [LE Amount] (ts : TransitionSystem State Act) where
  /-- Mapping from states to finitely supported account balances. -/
  balances : State → (Account →₀ Amount)
  /-- Accounts exempt from non-negativity (e.g., mint/burn or clearing accounts). -/
  exempt : Set Account
  /-- Per-action footprint of accounts whose balances may change. -/
  touched : Act → Set Account
  /-- All non-exempt accounts remain non-negative on reachable states. -/
  nonNeg : ts.IsInvariant (Patterns.NonNegative exempt (fun s a => balances s a))
  /-- Total supply is conserved across every transition. -/
  conserved : Patterns.Conserved ts (fun s => totalSupply (balances s))
  /-- Untouched accounts remain unchanged across every transition. -/
  isolated : Patterns.Frame ts touched (fun s a => balances s a)

/-- If all initial states have zero balances, total supply remains zero on all reachable states. -/
theorem ClosedLedgerSpec.zero_net_supply {State Act Account Amount : Type*}
    [AddCommMonoid Amount] [LE Amount] {ts : TransitionSystem State Act}
    (spec : ClosedLedgerSpec Account Amount ts)
    (hinit : ∀ s, ts.init s → spec.balances s = 0) :
    ts.IsInvariant (fun s => totalSupply (spec.balances s) = 0) := by
  apply spec.conserved.const_on_reachable 0
  intro s hs
  rw [totalSupply, hinit s hs, Finsupp.sum_zero_index]

end InvariantDB.Domains.Ledger
