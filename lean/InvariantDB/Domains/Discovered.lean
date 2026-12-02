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
## Cross-Cutting Templates: Replay Protection, Rate Limiting, Slippage and Rollout Bounds

These specifications are hand-written, top-down templates for four cross-cutting concerns:
1. replay protection through strictly increasing per-sender nonces,
2. token-bucket rate limiting,
3. minimum-output slippage guards for swaps,
4. bounded feature-rollout percentages.

The module keeps its historical name `Discovered`. Its definitions and worked examples were
written by hand; they are not derived from mined data and make no claim of bottom-up discovery.
-/

/-- Replay protection through per-sender nonces. `msgOf a` is the `(sender, nonce)` key of the
message carried by action `a`, if any, and `nonce s sender` is the last nonce stored for
`sender`. A message is accepted only when its nonce is strictly above the stored one, and
accepting it raises the stored nonce to at least the message nonce; no step lowers a stored
nonce. A mere non-decreasing nonce is not enough: see `Example.replayable_nondecreasing`. -/
structure MonotonicNonce {State : Type u} {Act : Type v} {Sender : Type w}
    (ts : TransitionSystem State Act) (msgOf : Act → Option (Sender × Nat))
    (nonce : State → Sender → Nat) : Prop where
  /-- No step lowers the nonce stored for any sender. -/
  nondecreasing : ∀ sender, Patterns.Monotonic ts (fun s => nonce s sender)
  /-- A message is accepted only if its nonce is strictly above the stored nonce. -/
  fresh : ∀ a s s' sender n, msgOf a = some (sender, n) → ts.step a s s' → nonce s sender < n
  /-- Accepting a message raises the stored nonce to at least the message nonce. -/
  recorded : ∀ a s s' sender n, msgOf a = some (sender, n) → ts.step a s s' → n ≤ nonce s' sender

/-- Accepting a message strictly increases the nonce stored for its sender. -/
theorem MonotonicNonce.strict_on_accept {State : Type u} {Act : Type v} {Sender : Type w}
    {ts : TransitionSystem State Act} {msgOf : Act → Option (Sender × Nat)}
    {nonce : State → Sender → Nat} (h : MonotonicNonce ts msgOf nonce)
    {a : Act} {s s' : State} {sender : Sender} {n : Nat}
    (hmsg : msgOf a = some (sender, n)) (hstep : ts.step a s s') :
    nonce s sender < nonce s' sender :=
  Nat.lt_of_lt_of_le (h.fresh a s s' sender n hmsg hstep) (h.recorded a s s' sender n hmsg hstep)

/-- A message whose nonce is not above the stored nonce is rejected. -/
theorem MonotonicNonce.rejects_stale {State : Type u} {Act : Type v} {Sender : Type w}
    {ts : TransitionSystem State Act} {msgOf : Act → Option (Sender × Nat)}
    {nonce : State → Sender → Nat} (h : MonotonicNonce ts msgOf nonce)
    {a : Act} {s s' : State} {sender : Sender} {n : Nat}
    (hmsg : msgOf a = some (sender, n)) (hstale : n ≤ nonce s sender) : ¬ ts.step a s s' :=
  fun hstep => Nat.not_lt.mpr hstale (h.fresh a s s' sender n hmsg hstep)

/-- Every message accepted during an execution has a nonce strictly above the nonce that was
stored for its sender when the execution started. -/
theorem MonotonicNonce.accepted_above_start {State : Type u} {Act : Type v} {Sender : Type w}
    {ts : TransitionSystem State Act} {msgOf : Act → Option (Sender × Nat)}
    {nonce : State → Sender → Nat} (h : MonotonicNonce ts msgOf nonce)
    {s s' : State} {acts : List Act} (hexec : Execution ts s acts s')
    {sender : Sender} {n : Nat} (hmem : (sender, n) ∈ acts.filterMap msgOf) :
    nonce s sender < n := by
  induction hexec with
  | nil _ => cases hmem
  | @cons a s s₁ _ acts hstep _ ih =>
      cases hmsg : msgOf a with
      | none =>
          rw [List.filterMap_cons_none hmsg] at hmem
          exact Nat.lt_of_le_of_lt (h.nondecreasing sender a s s₁ hstep) (ih hmem)
      | some key =>
          rw [List.filterMap_cons_some hmsg] at hmem
          rcases List.mem_cons.mp hmem with heq | htail
          · exact h.fresh a s s₁ sender n (hmsg.trans (congrArg some heq.symm)) hstep
          · exact Nat.lt_of_le_of_lt (h.nondecreasing sender a s s₁ hstep) (ih htail)

/-- Once a message has been accepted, the same `(sender, nonce)` is rejected in every state
reached afterwards. -/
theorem MonotonicNonce.rejects_replay {State : Type u} {Act : Type v} {Sender : Type w}
    {ts : TransitionSystem State Act} {msgOf : Act → Option (Sender × Nat)}
    {nonce : State → Sender → Nat} (h : MonotonicNonce ts msgOf nonce)
    {a b : Act} {s s₁ s₂ s₃ : State} {acts : List Act} {sender : Sender} {n : Nat}
    (hmsg : msgOf a = some (sender, n)) (hstep : ts.step a s s₁)
    (hexec : Execution ts s₁ acts s₂) (hreplay : msgOf b = some (sender, n)) :
    ¬ ts.step b s₂ s₃ :=
  h.rejects_stale hreplay
    (Nat.le_trans (h.recorded a s s₁ sender n hmsg hstep) ((h.nondecreasing sender).execution hexec))

/-- Trace-level replay protection: in every execution, the accepted `(sender, nonce)` keys are
pairwise distinct, so no message is accepted twice. -/
theorem MonotonicNonce.no_double_accept {State : Type u} {Act : Type v} {Sender : Type w}
    {ts : TransitionSystem State Act} {msgOf : Act → Option (Sender × Nat)}
    {nonce : State → Sender → Nat} (h : MonotonicNonce ts msgOf nonce)
    {s s' : State} {acts : List Act} (hexec : Execution ts s acts s') :
    (acts.filterMap msgOf).Nodup := by
  induction hexec with
  | nil _ => exact List.nodup_nil
  | @cons a s s₁ s₂ acts hstep htail ih =>
      cases hmsg : msgOf a with
      | none =>
          rw [List.filterMap_cons_none hmsg]
          exact ih
      | some key =>
          obtain ⟨sender, n⟩ := key
          rw [List.filterMap_cons_some hmsg]
          refine List.nodup_cons.mpr ⟨fun hmem => ?_, ih⟩
          exact Nat.lt_irrefl _
            (Nat.lt_of_lt_of_le (h.accepted_above_start htail hmem)
              (h.recorded a s s₁ sender n hmsg hstep))

/-- Token-bucket rate limiting: available tokens stay bounded within `[0, maxBurst]`. On `Nat`
the lower bound is automatic, see `tokenBucketBounded_iff`. -/
def TokenBucketBounded {State : Type u}
    (tokens : State → Nat) (maxBurst : Nat) (s : State) : Prop :=
  Patterns.Bounded 0 maxBurst tokens s

/-- On `Nat`, `TokenBucketBounded` is exactly the upper bound `tokens s ≤ maxBurst`. -/
theorem tokenBucketBounded_iff {State : Type u} (tokens : State → Nat) (maxBurst : Nat)
    (s : State) : TokenBucketBounded tokens maxBurst s ↔ tokens s ≤ maxBurst :=
  ⟨fun h => h.2, fun h => ⟨Nat.zero_le _, h⟩⟩

/-- Slippage protection: on every step the output realised by the transition meets the caller's
minimum. `actualOut s a s'` observes the transition itself (state before, action, state after),
so it can be instantiated with a real balance change rather than a figure quoted by the caller.
Actions that are not swaps use `minRequired a = 0`. -/
def SlippageGuard {State : Type u} {Act : Type v}
    (ts : TransitionSystem State Act) (minRequired : Act → Nat)
    (actualOut : State → Act → State → Nat) : Prop :=
  ∀ a s s', ts.step a s s' → minRequired a ≤ actualOut s a s'

/-- When the realised output is measured as the increase of a balance, `SlippageGuard` forces
every step with a positive minimum to raise that balance by at least the minimum. -/
theorem SlippageGuard.balance_increase {State : Type u} {Act : Type v}
    {ts : TransitionSystem State Act} {minRequired : Act → Nat} {balance : State → Nat}
    (h : SlippageGuard ts minRequired (fun s _ s' => balance s' - balance s))
    {a : Act} {s s' : State} (hstep : ts.step a s s') (hpos : 0 < minRequired a) :
    balance s + minRequired a ≤ balance s' := by
  have hmin : minRequired a ≤ balance s' - balance s := h a s s' hstep
  omega

/-- Feature rollout safety: enabled rollout percentage stays bounded within `[0, 100]`. On `Nat`
the lower bound is automatic, see `rolloutPercentBounded_iff`. -/
def RolloutPercentBounded {State : Type u} (rolloutPct : State → Nat) (s : State) : Prop :=
  Patterns.Bounded 0 100 rolloutPct s

/-- On `Nat`, `RolloutPercentBounded` is exactly the upper bound `rolloutPct s ≤ 100`. -/
theorem rolloutPercentBounded_iff {State : Type u} (rolloutPct : State → Nat) (s : State) :
    RolloutPercentBounded rolloutPct s ↔ rolloutPct s ≤ 100 :=
  ⟨fun h => h.2, fun h => ⟨Nat.zero_le _, h⟩⟩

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

/-- The `(sender, nonce)` key of a gateway action; refills carry no message. -/
def gatewayMsg : GatewayAct → Option (Nat × Nat)
  | .request sender n => some (sender, n)
  | .refill _ => none

/-- Per-sender nonces are monotonically non-decreasing across every step. This alone does not
rule out replays; `gateway_replay_protected` does. -/
theorem gateway_nonce_monotonic (burst : Nat) (sender : Nat) :
    Patterns.Monotonic (gatewaySystem burst).toTransitionSystem
      (fun s => s.lastNonce sender) := by
  intro a s s' hstep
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

/-- Executable replay rejection: a request whose nonce is not above the stored nonce fails. -/
theorem gateway_rejects_replay (s : GuardedGatewayState) (sender n : Nat)
    (h : n ≤ s.lastNonce sender) :
    gatewayExec s (.request sender n) = Except.error "replay or rate limit exceeded" := by
  simp [gatewayExec, Nat.not_lt.mpr h]

/-- The gateway satisfies `MonotonicNonce`: requests are accepted only with a strictly fresh
nonce, and acceptance records that nonce. -/
theorem gateway_replay_protected (burst : Nat) :
    MonotonicNonce (gatewaySystem burst).toTransitionSystem gatewayMsg
      (fun s k => s.lastNonce k) where
  nondecreasing := gateway_nonce_monotonic burst
  fresh := by
    intro a s s' sender n hmsg hstep
    cases a with
    | request sndr m =>
        injection hmsg with hkey
        injection hkey with hs hn
        subst hs hn
        dsimp [ExceptSystem.toTransitionSystem, gatewaySystem, gatewayExec] at hstep
        split at hstep
        · next hcond =>
            simp only [Bool.and_eq_true, decide_eq_true_eq] at hcond
            exact hcond.1
        · cases hstep
    | refill amt => cases hmsg
  recorded := by
    intro a s s' sender n hmsg hstep
    cases a with
    | request sndr m =>
        injection hmsg with hkey
        injection hkey with hs hn
        subst hs hn
        dsimp [ExceptSystem.toTransitionSystem, gatewaySystem, gatewayExec] at hstep
        split at hstep
        · injection hstep with hEq
          subst hEq
          simp
        · cases hstep
    | refill amt => cases hmsg

/-- Trace-level replay protection for the gateway: in every execution, from any starting state,
no `(sender, nonce)` request is accepted twice. -/
theorem gateway_no_double_accept (burst : Nat) (s : GuardedGatewayState)
    (acts : List GatewayAct) (s' : GuardedGatewayState)
    (hexec : Execution (gatewaySystem burst).toTransitionSystem s acts s') :
    (acts.filterMap gatewayMsg).Nodup :=
  (gateway_replay_protected burst).no_double_accept hexec

/-- Once the gateway has accepted `(sender, n)`, the same request is rejected in every state
reached afterwards. -/
theorem gateway_replay_rejected_later (burst : Nat) (s s₁ s₂ s₃ : GuardedGatewayState)
    (acts : List GatewayAct) (sender n : Nat)
    (hstep : (gatewaySystem burst).toTransitionSystem.step (.request sender n) s s₁)
    (hexec : Execution (gatewaySystem burst).toTransitionSystem s₁ acts s₂) :
    ¬ (gatewaySystem burst).toTransitionSystem.step (.request sender n) s₂ s₃ :=
  (gateway_replay_protected burst).rejects_replay rfl hstep hexec rfl

/-- `TokenBucketBounded` holds on every reachable gateway state. -/
theorem gateway_token_bucket (burst : Nat) :
    IsInvariant (gatewaySystem burst).toTransitionSystem
      (TokenBucketBounded (fun s => s.tokens) burst) :=
  fun s hreach => (gateway_tokens_bounded burst s hreach).1

/-- Non-vacuity: with a full bucket of `3`, the request `(sender 0, nonce 1)` is accepted and
really consumes a token. -/
theorem gateway_nonvacuous : NonVacuous (gatewaySystem 3).toTransitionSystem := by
  refine ⟨⟨fun _ => 0, 3, 3⟩, .request 0 1, _,
    Reachable.init ⟨fun _ => rfl, Nat.le_refl _, rfl⟩, rfl, ?_⟩
  intro h
  have htok := congrArg GuardedGatewayState.tokens h
  simp at htok

/-! #### Negative example: a non-decreasing nonce does not prevent replays -/

/-- A gateway that only keeps the maximum nonce seen per sender and performs no freshness check.
State is the stored nonce per sender; an action is a `(sender, nonce)` message. -/
def replayableGateway : TransitionSystem (Nat → Nat) (Nat × Nat) where
  init s := ∀ k, s k = 0
  step a s s' := s' = fun k => if k = a.1 then max (s k) a.2 else s k

/-- The replayable gateway's stored nonces never decrease. -/
theorem replayable_nondecreasing (sender : Nat) :
    Patterns.Monotonic replayableGateway (fun s => s sender) := by
  intro a s s' hstep
  subst hstep
  dsimp only
  split
  · exact Nat.le_max_left _ _
  · exact Nat.le_refl _

/-- The replayable gateway accepts the identical message twice in a row from its initial
state. -/
theorem replayable_accepts_replay :
    ∃ s₀ s₁ s₂, replayableGateway.init s₀ ∧ replayableGateway.step (7, 5) s₀ s₁ ∧
      replayableGateway.step (7, 5) s₁ s₂ :=
  ⟨fun _ => 0, _, _, fun _ => rfl, rfl, rfl⟩

/-- The replayable gateway does not satisfy `MonotonicNonce`, although its nonces are
non-decreasing. -/
theorem replayable_not_protected :
    ¬ MonotonicNonce replayableGateway (fun a => some a) (fun s k => s k) := by
  intro h
  obtain ⟨_, s₁, s₂, _, h₁, h₂⟩ := replayable_accepts_replay
  exact h.rejects_replay (a := (7, 5)) (b := (7, 5)) rfl h₁ (Execution.nil s₁) rfl h₂

/-! #### Constant-product pool with a caller-supplied minimum output -/

/-- Pool reserves of the input and output asset, plus the output asset paid out to traders. -/
structure PoolState where
  reserveIn : Nat
  reserveOut : Nat
  traderOut : Nat

/-- Pool actions: a swap with a caller-supplied minimum output, or a liquidity deposit. -/
inductive PoolAct where
  | swap (amountIn minOut : Nat)
  | addLiquidity (amountIn amountOut : Nat)

/-- Constant-product quote, computed from the reserves in the current state. -/
def poolQuote (s : PoolState) (amountIn : Nat) : Nat :=
  s.reserveOut * amountIn / (s.reserveIn + amountIn)

/-- Executable pool step: a swap is rejected when the quoted output is below `minOut`;
otherwise the quoted amount moves from the reserve to the trader. -/
def poolExec (s : PoolState) (a : PoolAct) : Except String PoolState :=
  match a with
  | .swap amountIn minOut =>
      if minOut ≤ poolQuote s amountIn then
        Except.ok
          { reserveIn := s.reserveIn + amountIn
            reserveOut := s.reserveOut - poolQuote s amountIn
            traderOut := s.traderOut + poolQuote s amountIn }
      else
        Except.error "slippage: output below caller minimum"
  | .addLiquidity amountIn amountOut =>
      Except.ok
        { s with reserveIn := s.reserveIn + amountIn, reserveOut := s.reserveOut + amountOut }

/-- Pool system with opening reserves `x` and `y` and nothing paid out yet. -/
def poolSystem (x y : Nat) : ExceptSystem PoolState PoolAct String where
  init s := s.reserveIn = x ∧ s.reserveOut = y ∧ s.traderOut = 0
  exec := poolExec

/-- Caller minimum carried by each pool action. -/
def poolMinOut : PoolAct → Nat
  | .swap _ minOut => minOut
  | .addLiquidity _ _ => 0

/-- Output realised by a transition: the increase of the traders' balance. -/
def poolRealisedOut (s : PoolState) (_ : PoolAct) (s' : PoolState) : Nat :=
  s'.traderOut - s.traderOut

/-- A quote never exceeds the output reserve. -/
theorem poolQuote_le_reserve (s : PoolState) (amountIn : Nat) :
    poolQuote s amountIn ≤ s.reserveOut := by
  unfold poolQuote
  by_cases hpos : 0 < s.reserveIn + amountIn
  · exact Nat.div_le_of_le_mul (by
      rw [Nat.mul_comm (s.reserveIn + amountIn)]
      exact Nat.mul_le_mul_left _ (Nat.le_add_left _ _))
  · have hzero : s.reserveIn + amountIn = 0 := by omega
    rw [hzero, Nat.div_zero]
    exact Nat.zero_le _

/-- `SlippageGuard` for the pool: on every step the traders' balance grows by at least the
caller's minimum output. -/
theorem pool_slippage_guard (x y : Nat) :
    SlippageGuard (poolSystem x y).toTransitionSystem poolMinOut poolRealisedOut := by
  intro a s s' hstep
  cases a with
  | swap amountIn minOut =>
      dsimp [ExceptSystem.toTransitionSystem, poolSystem, poolExec] at hstep
      split at hstep
      · next hmin =>
          injection hstep with hEq
          subst hEq
          dsimp only [poolMinOut, poolRealisedOut]
          omega
      · cases hstep
  | addLiquidity amountIn amountOut => exact Nat.zero_le _

/-- What traders receive comes out of the reserve: the output reserve plus the amount paid out
changes only by liquidity deposits, never by swaps. -/
theorem pool_payout_backed (x y : Nat) (amountIn minOut : Nat) (s s' : PoolState)
    (hstep : (poolSystem x y).toTransitionSystem.step (.swap amountIn minOut) s s') :
    s'.reserveOut + s'.traderOut = s.reserveOut + s.traderOut ∧
      poolRealisedOut s (.swap amountIn minOut) s' = poolQuote s amountIn := by
  dsimp [ExceptSystem.toTransitionSystem, poolSystem, poolExec] at hstep
  split at hstep
  · injection hstep with hEq
    subst hEq
    have hle := poolQuote_le_reserve s amountIn
    dsimp only [poolRealisedOut]
    omega
  · cases hstep

/-- A swap whose quote is below the caller's minimum is rejected. -/
theorem pool_rejects_slippage (s : PoolState) (amountIn minOut : Nat)
    (h : poolQuote s amountIn < minOut) :
    poolExec s (.swap amountIn minOut) = Except.error "slippage: output below caller minimum" := by
  simp [poolExec, Nat.not_le.mpr h]

/-- Non-vacuity: with reserves `100`/`100`, swapping `100` in with minimum `50` is accepted and
pays out exactly `50`, while asking for `51` is rejected. -/
theorem pool_nonvacuous :
    NonVacuous (poolSystem 100 100).toTransitionSystem ∧
    poolExec ⟨100, 100, 0⟩ (.swap 100 50) = Except.ok ⟨200, 50, 50⟩ ∧
    poolExec ⟨100, 100, 0⟩ (.swap 100 51) =
      Except.error "slippage: output below caller minimum" := by
  refine ⟨⟨⟨100, 100, 0⟩, .swap 100 50, ⟨200, 50, 50⟩, Reachable.init ⟨rfl, rfl, rfl⟩, rfl, ?_⟩,
    rfl, rfl⟩
  intro h
  have hout := congrArg PoolState.traderOut h
  simp at hout

/-! #### Negative example: a pool that pays nothing fails the guard -/

/-- A "pool" whose state is the total paid out to traders and whose swaps, each carrying a
caller minimum, never pay anything. -/
def zeroPayoutPool : TransitionSystem Nat Nat where
  init s := s = 0
  step _ s s' := s' = s

/-- With the realised output measured as the change of the paid-out total, the zero-payout
pool violates `SlippageGuard`: it accepts a swap asking for at least `1` and pays `0`. -/
theorem zero_payout_violates_guard :
    ¬ SlippageGuard zeroPayoutPool (fun minOut => minOut) (fun s _ s' => s' - s) := by
  intro h
  have hmin : 1 ≤ 0 - 0 := h 1 0 0 rfl
  omega

/-! #### Feature-flag rollout percentage -/

/-- Feature flag with a rollout percentage. -/
structure RolloutState where
  pct : Nat

/-- Rollout actions: set an explicit percentage, ramp up by a step, or kill the feature. -/
inductive RolloutAct where
  | setPct (pct : Nat)
  | ramp (step : Nat)
  | kill

/-- Executable rollout step: explicit percentages above `100` are rejected and ramps are
clamped at `100`. -/
def rolloutExec (s : RolloutState) (a : RolloutAct) : Except String RolloutState :=
  match a with
  | .setPct pct =>
      if pct ≤ 100 then Except.ok { pct := pct }
      else Except.error "rollout percentage above 100"
  | .ramp step => Except.ok { pct := min 100 (s.pct + step) }
  | .kill => Except.ok { pct := 0 }

/-- Rollout system starting with the feature disabled. -/
def rolloutSystem : ExceptSystem RolloutState RolloutAct String where
  init s := s.pct = 0
  exec := rolloutExec

/-- The rollout percentage stays within `[0, 100]` on every reachable state. -/
theorem rollout_bounded :
    IsInvariant rolloutSystem.toTransitionSystem (RolloutPercentBounded (fun s => s.pct)) := by
  refine rolloutSystem.isInvariant_of_exec ?_ ?_
  · intro s hs
    have h0 : s.pct = 0 := hs
    refine ⟨Nat.zero_le _, ?_⟩
    dsimp only
    omega
  · intro s a s' _ hstep
    refine ⟨Nat.zero_le _, ?_⟩
    cases a with
    | setPct pct =>
        dsimp [rolloutSystem, rolloutExec] at hstep
        split at hstep
        · next hle =>
            injection hstep with hEq
            subst hEq
            exact hle
        · cases hstep
    | ramp step =>
        dsimp [rolloutSystem, rolloutExec] at hstep
        injection hstep with hEq
        subst hEq
        exact Nat.min_le_left _ _
    | kill =>
        dsimp [rolloutSystem, rolloutExec] at hstep
        injection hstep with hEq
        subst hEq
        exact Nat.zero_le _

/-- Non-vacuity: ramping by `25` really enables the feature for `25` percent, a ramp past the
top is clamped to `100`, and an explicit `150` is rejected. -/
theorem rollout_nonvacuous :
    NonVacuous rolloutSystem.toTransitionSystem ∧
    rolloutExec ⟨90⟩ (.ramp 25) = Except.ok ⟨100⟩ ∧
    rolloutExec ⟨90⟩ (.setPct 150) = Except.error "rollout percentage above 100" := by
  refine ⟨⟨⟨0⟩, .ramp 25, ⟨25⟩, Reachable.init rfl, rfl, ?_⟩, rfl, rfl⟩
  intro h
  have hpct := congrArg RolloutState.pct h
  simp at hpct

end Example

end InvariantDB.Domains.Discovered
