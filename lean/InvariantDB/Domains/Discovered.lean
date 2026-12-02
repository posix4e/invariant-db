/-
Copyright (c) 2026 Alex Newman. All rights reserved.
Released under MIT license as described in the file LICENSE.
-/

module

public import Mathlib.Data.Set.Basic
public import InvariantDB.Core.Patterns

@[expose] public section

namespace InvariantDB.Domains.Discovered

open InvariantDB.Core

universe u v w

/-!
## Bottom-Up Discovered Categories from M2 Empirical Clustering

These reusable specifications formalize cross-cutting categories surfaced directly
from unmapped high-support clusters in Milestone 2:
1. `replay_security` (e.g., `cluster:1a21671aca74`, `cluster:b8d45693443d`): monotonic nonces / seen-nonce replay prevention.
2. `rate_limiting` (e.g., `cluster:9d34fdae39a2`, `cluster:44a8c885ebc6`): bounded token-bucket rate limits.
3. `pricing_slippage` (e.g., `cluster:9be7d995c150`): minimum-output slippage guards & bounded fee ratios.
4. `feature_safety` (e.g., `cluster:81d19b7f527b`): monotonic rollout / feature-gate safety bounds.
-/

/-- Replay protection: monotonic per-sender sequence/nonce prevents replay of old messages. -/
def MonotonicNonce {State : Type u} {Act : Type v} {Sender : Type w}
    (ts : TransitionSystem State Act) (nonce : State → Sender → Nat) : Prop :=
  ∀ sender, Patterns.Monotonic ts (fun s => nonce s sender)

/-- Token-bucket rate limiting: available tokens stay bounded within `[0, maxBurst]`. -/
def TokenBucketBounded {State : Type u}
    (tokens : State → Nat) (maxBurst : Nat) (s : State) : Prop :=
  Patterns.Bounded 0 maxBurst tokens s

/-- Slippage protection: executed output `actualOut` meets caller minimum `minOut`. -/
def SlippageGuard {State : Type u} {Act : Type v}
    (ts : TransitionSystem State Act) (minRequired actualOut : Act → Nat) : Prop :=
  ∀ a s s', ts.step a s s' → minRequired a ≤ actualOut a

/-- Feature rollout safety: enabled rollout percentage stays bounded within `[0, 100]`. -/
def RolloutPercentBounded {State : Type u} (rolloutPct : State → Nat) (s : State) : Prop :=
  Patterns.Bounded 0 100 rolloutPct s

/-! ### Worked Examples -/

namespace Example

/-- State for a per-sender nonce replay guard + bounded token bucket. -/
structure GuardedGatewayState where
  lastNonce : Nat → Nat
  tokens : Nat
  maxBurst : Nat

/-- Actions for authenticated request consumption and periodic bucket refill. -/
inductive GatewayAct where
  | request (sender : Nat) (nonce : Nat)
  | refill (amt : Nat)

/-- Executable gateway transition enforcing strict nonce monotonicity and token availability. -/
def gatewayExec (s : GuardedGatewayState) (a : GatewayAct) : Except String GuardedGatewayState :=
  match a with
  | .request sender n =>
      if s.lastNonce sender < n && 1 ≤ s.tokens then
        Except.ok
          { s with
            lastNonce := fun k => if k = sender then n else s.lastNonce k
            tokens := s.tokens - 1 }
      else
        Except.error "replay or rate limit exceeded"
  | .refill amt =>
      Except.ok { s with tokens := min s.maxBurst (s.tokens + amt) }

/-- Executable gateway system initialized with zero nonces and bounded tokens. -/
def gatewaySystem (burst : Nat) : ExceptSystem GuardedGatewayState GatewayAct String where
  init s := (∀ k, s.lastNonce k = 0) ∧ s.tokens ≤ burst ∧ s.maxBurst = burst
  exec := gatewayExec

/-- Per-sender nonces are monotonically non-decreasing across every step. -/
theorem gateway_nonce_monotonic (burst : Nat) :
    MonotonicNonce (gatewaySystem burst).toTransitionSystem (fun s k => s.lastNonce k) := by
  intro sender a s s' hstep
  dsimp [ExceptSystem.toTransitionSystem, gatewaySystem] at hstep
  cases a with
  | request sndr n =>
      dsimp [gatewayExec] at hstep
      split at hstep
      · next hcond =>
          injection hstep with hEq
          subst hEq
          dsimp
          split
          · next hmatch =>
              simp only [Bool.and_eq_true, decide_eq_true_eq] at hcond
              subst hmatch
              exact Nat.le_of_lt hcond.1
          · exact Nat.le_refl _
      · cases hstep
  | refill amt =>
      dsimp [gatewayExec] at hstep
      injection hstep with hEq
      subst hEq
      exact Nat.le_refl _

/-- Token count remains bounded within `[0, maxBurst]` on all reachable states. -/
theorem gateway_tokens_bounded (burst : Nat) :
    IsInvariant (gatewaySystem burst).toTransitionSystem
      (fun s => TokenBucketBounded (fun st => st.tokens) burst s ∧ s.maxBurst = burst) := by
  refine (gatewaySystem burst).isInvariant_of_exec ?_ ?_
  · intro s ⟨_, hle, hburst⟩
    refine ⟨⟨Nat.zero_le _, hle⟩, hburst⟩
  · intro s a s' ⟨⟨_, hle⟩, hburst⟩ hstep
    cases a with
    | request sndr n =>
        dsimp [gatewaySystem, gatewayExec] at hstep
        split at hstep
        · injection hstep with hEq
          subst hEq
          refine ⟨⟨Nat.zero_le _, ?_⟩, hburst⟩
          dsimp only at hle ⊢
          omega
        · cases hstep
    | refill amt =>
        dsimp [gatewaySystem, gatewayExec] at hstep
        injection hstep with hEq
        subst hEq
        refine ⟨⟨Nat.zero_le _, ?_⟩, hburst⟩
        dsimp
        rw [hburst]
        exact Nat.min_le_left _ _

end Example

end InvariantDB.Domains.Discovered
