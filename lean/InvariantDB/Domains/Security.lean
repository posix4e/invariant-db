/-
Copyright (c) 2026 Alex Newman. All rights reserved.
Released under MIT license as described in the file LICENSE.
-/

module

public import Mathlib.Data.Set.Basic
public import InvariantDB.Core.Patterns

@[expose] public section

namespace InvariantDB.Domains.Security

open InvariantDB.Core

universe u v w z

/-!
## Application Security & Boundary Safety Templates

Machine-checked specifications and executable worked examples for five high-frequency
application security weakness classes:
1. context-aware output encoding for cross-site scripting prevention (`CWE-79`),
2. canonical path resolution and sandbox containment (`CWE-22`, `CWE-23`, `CWE-59`),
3. per-request and aggregate resource allocation bounds (`CWE-400`),
4. information-exposure non-leakage and public/secret state framing (`CWE-200`),
5. strict allow-listed input validation at trust boundaries (`CWE-20`).
-/

/-! ### 1. Output Encoding (XSS Prevention, CWE-79) -/

/-- Output-encoding safety: every token emitted to a sink belongs to the declared safe set. -/
def SafeOutput {State : Type u} {Tok : Type v}
    (emitted : State → Set Tok) (safe : Set Tok) (s : State) : Prop :=
  Patterns.Referential emitted (fun _ => safe) s

/-- An output encoder neutralizes a predicate `dangerous` when no token produced from any raw
input satisfies `dangerous`. -/
structure EncoderSpec {Raw : Type u} {Tok : Type v}
    (encode : Raw → List Tok) (dangerous : Tok → Prop) : Prop where
  /-- No encoded token satisfies `dangerous`. -/
  neutralizes : ∀ r t, t ∈ encode r → ¬ dangerous t

/-- Concatenating outputs of a safe encoder still produces zero dangerous tokens. -/
theorem EncoderSpec.flatMap_safe {Raw : Type u} {Tok : Type v}
    {encode : Raw → List Tok} {dangerous : Tok → Prop}
    (h : EncoderSpec encode dangerous) (inputs : List Raw) {t : Tok}
    (ht : t ∈ inputs.flatMap encode) : ¬ dangerous t := by
  obtain ⟨r, _, hmem⟩ := List.mem_flatMap.mp ht
  exact h.neutralizes r t hmem

/-- `SafeOutput` is preserved whenever initial states emit only safe tokens and every step
emits only previously emitted tokens or tokens from `safe`. -/
theorem SafeOutput.isInductive_of_step {State : Type u} {Act : Type v} {Tok : Type w}
    {ts : TransitionSystem State Act} {emitted : State → Set Tok} {safe : Set Tok}
    (hinit : ∀ s, ts.init s → SafeOutput emitted safe s)
    (hstep : ∀ a s s' t, ts.step a s s' → t ∈ emitted s' → t ∈ emitted s ∨ t ∈ safe) :
    IsInductive ts (SafeOutput emitted safe) where
  init_holds := hinit
  step_preserves a s s' hs htr t ht := by
    rcases hstep a s s' t htr ht with hold | hsafe
    · exact hs hold
    · exact hsafe

/-! ### 2. Path Canonicalization & Sandbox Containment (CWE-22, CWE-23, CWE-59) -/

/-- Sandbox containment: every accessed canonical path stays under `root` as a segment prefix. -/
def PathContained {State : Type u} {Seg : Type v}
    (accessed : State → Set (List Seg)) (root : List Seg) (s : State) : Prop :=
  Patterns.Referential accessed (fun _ => {p | root <+: p}) s

/-- A canonical path resolver enforces sandbox containment when every resolved path begins with
the configured `root` prefix. -/
structure CanonicalPathSpec {Raw : Type u} {Seg : Type v}
    (root : List Seg) (resolve : Raw → Option (List Seg)) : Prop where
  /-- Every accepted request resolves to a canonical path prefixed by `root`. -/
  stays_within_root : ∀ raw canon, resolve raw = some canon → root <+: canon

/-- A resolver satisfying `CanonicalPathSpec` rejects any target outside `root`. -/
theorem CanonicalPathSpec.rejects_outside {Raw : Type u} {Seg : Type v}
    {root : List Seg} {resolve : Raw → Option (List Seg)}
    (h : CanonicalPathSpec root resolve) {raw : Raw} {target : List Seg}
    (hout : ¬ root <+: target) : resolve raw ≠ some target :=
  fun heq => hout (h.stays_within_root raw target heq)

/-! ### 3. Bounded Resource Allocation (CWE-400) -/

/-- Aggregate resource usage stays within `[0, maxTotal]`. -/
def ResourceBounded {State : Type u}
    (used : State → Nat) (maxTotal : Nat) (s : State) : Prop :=
  Patterns.Bounded 0 maxTotal used s

/-- On `Nat`, `ResourceBounded` reduces to the upper bound `used s ≤ maxTotal`. -/
theorem resourceBounded_iff {State : Type u} (used : State → Nat) (maxTotal : Nat) (s : State) :
    ResourceBounded used maxTotal s ↔ used s ≤ maxTotal :=
  ⟨fun h => h.2, fun h => ⟨Nat.zero_le _, h⟩⟩

/-- Combined per-request and aggregate resource-exhaustion guard specification. -/
structure AllocationGuardSpec {State : Type u} {Act : Type v}
    (ts : TransitionSystem State Act) (used : State → Nat) (reqSize : Act → Nat)
    (maxSingle maxTotal : Nat) : Prop where
  /-- No accepted step requests more than `maxSingle` units at once. -/
  single_capped : ∀ a s s', ts.step a s s' → reqSize a ≤ maxSingle
  /-- Aggregate usage stays within `[0, maxTotal]` on every reachable state. -/
  total_bounded : IsInvariant ts (ResourceBounded used maxTotal)

/-- Any action whose requested allocation exceeds `maxSingle` is disabled. -/
theorem AllocationGuardSpec.rejects_oversized {State : Type u} {Act : Type v}
    {ts : TransitionSystem State Act} {used : State → Nat} {reqSize : Act → Nat}
    {maxSingle maxTotal : Nat}
    (h : AllocationGuardSpec ts used reqSize maxSingle maxTotal)
    {a : Act} {s s' : State} (hover : maxSingle < reqSize a) : ¬ ts.step a s s' :=
  fun hstep => Nat.not_lt.mpr (h.single_capped a s s' hstep) hover

/-! ### 4. Information Exposure & Non-Leakage Framing (CWE-200) -/

/-- Two states are low-equivalent when they agree on their public projection. -/
def LowEquiv {State : Type u} {Pub : Type v}
    (publicView : State → Pub) (s₁ s₂ : State) : Prop :=
  publicView s₁ = publicView s₂

/-- Non-leakage: external observation depends exclusively on the public state slice, so changes
to confidential state cannot be distinguished by the observer. -/
def NonLeakage {State : Type u} {Pub : Type v} {Obs : Type w}
    (publicView : State → Pub) (observe : State → Obs) : Prop :=
  ∀ s₁ s₂, LowEquiv publicView s₁ s₂ → observe s₁ = observe s₂

/-- State-transition non-interference combining observation non-leakage with preservation of
low-equivalence across accepted steps. -/
structure NonInterferenceSpec {State : Type u} {Act : Type v} {Pub : Type w} {Obs : Type z}
    (ts : TransitionSystem State Act) (publicView : State → Pub) (observe : State → Obs) : Prop where
  /-- Observables are determined by the public projection alone. -/
  nonLeakage : NonLeakage publicView observe
  /-- Stepping low-equivalent states under the same action preserves low-equivalence. -/
  stepNonInterference :
    ∀ a s₁ s₂ s₁' s₂',
      LowEquiv publicView s₁ s₂ →
      ts.step a s₁ s₁' →
      ts.step a s₂ s₂' →
      LowEquiv publicView s₁' s₂'

/-- Trace-level non-interference: running the same action sequence from low-equivalent initial
states ends in low-equivalent states with identical external observations. -/
theorem NonInterferenceSpec.execution_non_leakage {State : Type u} {Act : Type v}
    {Pub : Type w} {Obs : Type z}
    {ts : TransitionSystem State Act} {publicView : State → Pub} {observe : State → Obs}
    (h : NonInterferenceSpec ts publicView observe)
    {acts : List Act} {s₁ s₂ s₁' s₂' : State}
    (heq : LowEquiv publicView s₁ s₂)
    (h₁ : Execution ts s₁ acts s₁') (h₂ : Execution ts s₂ acts s₂') :
    observe s₁' = observe s₂' := by
  have hlow : ∀ (as : List Act) (x y x' y' : State),
      LowEquiv publicView x y →
      Execution ts x as x' →
      Execution ts y as y' →
      LowEquiv publicView x' y' := by
    intro as
    induction as with
    | nil =>
        intro x y x' y' hxy hx hy
        cases hx
        cases hy
        exact hxy
    | cons a rest ih =>
        intro x y x' y' hxy hx hy
        cases hx with
        | cons hsx htx =>
            cases hy with
            | cons hsy hty =>
                exact ih _ _ _ _ (h.stepNonInterference a x y _ _ hxy hsx hsy) htx hty
  exact h.nonLeakage s₁' s₂' (hlow acts s₁ s₂ s₁' s₂' heq h₁ h₂)

/-- Frame-based secret isolation: under `Patterns.Frame`, any action whose touched footprint is
disjoint from `publicKeys` leaves every public key unchanged. -/
theorem frame_preserves_public_keys {State : Type u} {Act : Type v} {Key : Type w} {Val : Type z}
    {ts : TransitionSystem State Act} {touched : Act → Set Key} {proj : State → Key → Val}
    (hframe : Patterns.Frame ts touched proj)
    {publicKeys : Set Key} {a : Act} {s s' : State}
    (hdisj : ∀ k, k ∈ publicKeys → k ∉ touched a)
    (hstep : ts.step a s s') :
    ∀ k, k ∈ publicKeys → proj s' k = proj s k :=
  fun k hk => hframe a s s' hstep k (hdisj k hk)

/-! ### 5. Strict Input Validation / Allow-Listed Domain (CWE-20) -/

/-- Every stored or accepted value belongs to the explicit allow-listed domain `allowed`. -/
def InputAllowListed {State : Type u} {Val : Type v}
    (stored : State → Set Val) (allowed : Set Val) (s : State) : Prop :=
  Patterns.Referential stored (fun _ => allowed) s

/-- A boundary parser/validator is sound with respect to `allowed` when every value it accepts
lies in `allowed`. -/
structure InputValidatorSpec {Raw : Type u} {Val : Type v}
    (validate : Raw → Option Val) (allowed : Set Val) : Prop where
  /-- Every accepted value satisfies the allow-list predicate. -/
  sound : ∀ raw v, validate raw = some v → v ∈ allowed

/-- A sound validator never outputs a value outside `allowed`. -/
theorem InputValidatorSpec.rejects_outside {Raw : Type u} {Val : Type v}
    {validate : Raw → Option Val} {allowed : Set Val}
    (h : InputValidatorSpec validate allowed) {raw : Raw} {v : Val}
    (hout : v ∉ allowed) : validate raw ≠ some v :=
  fun heq => hout (h.sound raw v heq)

/-! ### Worked Examples -/

namespace Example

/-! #### Worked Example 1: HTML Context Output Encoder (XSS, CWE-79) -/

/-- Characters that carry syntactic meaning in HTML text and quoted attributes. -/
def isHtmlMeta (c : Char) : Bool :=
  c == '<' || c == '>' || c == '&' || c == '"' || c == '\''

/-- Raw markup delimiter characters that must never appear unescaped in rendered HTML text. -/
def isRawMarkupChar (c : Char) : Prop :=
  c = '<' ∨ c = '>' ∨ c = '"' ∨ c = '\''

/-- Structured HTML output tokens produced by escaping untrusted text. -/
inductive HtmlToken where
  | plain (c : Char)
  | entityLt
  | entityGt
  | entityAmp
  | entityQuot
  | entityApos
  deriving DecidableEq, Repr

/-- Predicate characterizing an unescaped HTML metacharacter token. -/
def isRawHtmlMeta : HtmlToken → Prop
  | .plain c => isHtmlMeta c = true
  | _ => False

/-- Decidable safety check for literal HTML tokens. -/
def isSafeHtmlToken : HtmlToken → Bool
  | .plain c => !isHtmlMeta c
  | _ => true

/-- Escape a single character into a safe `HtmlToken`. -/
def escapeHtmlChar (c : Char) : HtmlToken :=
  if c == '<' then .entityLt
  else if c == '>' then .entityGt
  else if c == '&' then .entityAmp
  else if c == '"' then .entityQuot
  else if c == '\'' then .entityApos
  else .plain c

/-- Escape an untrusted character list into structured HTML tokens. -/
def escapeHtml (raw : List Char) : List HtmlToken :=
  raw.map escapeHtmlChar

/-- Serialize an `HtmlToken` to characters (named/numeric HTML character references). -/
def serializeHtmlToken : HtmlToken → List Char
  | .plain c => [c]
  | .entityLt => ['&', 'l', 't', ';']
  | .entityGt => ['&', 'g', 't', ';']
  | .entityAmp => ['&', 'a', 'm', 'p', ';']
  | .entityQuot => ['&', 'q', 'u', 'o', 't', ';']
  | .entityApos => ['&', '#', '3', '9', ';']

/-- End-to-end HTML text escaping from raw characters to serialized output characters. -/
def renderHtml (raw : List Char) : List Char :=
  (escapeHtml raw).flatMap serializeHtmlToken

theorem escapeHtmlChar_safe (c : Char) : ¬ isRawHtmlMeta (escapeHtmlChar c) := by
  unfold escapeHtmlChar
  split_ifs with h1 h2 h3 h4 h5
  · simp [isRawHtmlMeta]
  · simp [isRawHtmlMeta]
  · simp [isRawHtmlMeta]
  · simp [isRawHtmlMeta]
  · simp [isRawHtmlMeta]
  · simp [isRawHtmlMeta, isHtmlMeta, h1, h2, h3, h4, h5]

/-- `escapeHtml` satisfies `EncoderSpec`: no output token is an unescaped HTML metacharacter. -/
theorem html_escape_neutralizes : EncoderSpec escapeHtml isRawHtmlMeta where
  neutralizes raw t ht := by
    obtain ⟨c, _, rfl⟩ := List.mem_map.mp ht
    exact escapeHtmlChar_safe c

/-- Serializing any safe `HtmlToken` produces no raw markup delimiter character. -/
theorem serializeHtmlToken_no_raw_markup {tok : HtmlToken} (hsafe : ¬ isRawHtmlMeta tok)
    {c : Char} (hmem : c ∈ serializeHtmlToken tok) : ¬ isRawMarkupChar c := by
  cases tok with
  | plain ch =>
      simp only [serializeHtmlToken, List.mem_singleton] at hmem
      subst hmem
      intro hbad
      apply hsafe
      rcases hbad with rfl | rfl | rfl | rfl <;> simp [isRawHtmlMeta, isHtmlMeta]
  | entityLt =>
      simp only [serializeHtmlToken, List.mem_cons, List.not_mem_nil, or_false] at hmem
      rcases hmem with rfl | rfl | rfl | rfl <;> simp [isRawMarkupChar]
  | entityGt =>
      simp only [serializeHtmlToken, List.mem_cons, List.not_mem_nil, or_false] at hmem
      rcases hmem with rfl | rfl | rfl | rfl <;> simp [isRawMarkupChar]
  | entityAmp =>
      simp only [serializeHtmlToken, List.mem_cons, List.not_mem_nil, or_false] at hmem
      rcases hmem with rfl | rfl | rfl | rfl | rfl <;> simp [isRawMarkupChar]
  | entityQuot =>
      simp only [serializeHtmlToken, List.mem_cons, List.not_mem_nil, or_false] at hmem
      rcases hmem with rfl | rfl | rfl | rfl | rfl | rfl <;> simp [isRawMarkupChar]
  | entityApos =>
      simp only [serializeHtmlToken, List.mem_cons, List.not_mem_nil, or_false] at hmem
      rcases hmem with rfl | rfl | rfl | rfl | rfl <;> simp [isRawMarkupChar]

/-- `renderHtml` satisfies `EncoderSpec`: no raw `<`, `>`, `"`, or `'` appears in rendered text. -/
theorem html_render_no_raw_markup : EncoderSpec renderHtml isRawMarkupChar where
  neutralizes raw c hc := by
    unfold renderHtml at hc
    obtain ⟨tok, htok, hmem⟩ := List.mem_flatMap.mp hc
    exact serializeHtmlToken_no_raw_markup (html_escape_neutralizes.neutralizes raw tok htok) hmem

/-- `escapeHtml` is injective: distinct raw strings produce distinct escaped token lists. -/
theorem html_escape_injective : Function.Injective escapeHtml := by
  have hchar : Function.Injective escapeHtmlChar := by
    intro a b heq
    unfold escapeHtmlChar at heq
    split_ifs at heq with ha1 ha2 ha3 ha4 ha5 hb1 hb2 hb3 hb4 hb5 <;> simp_all
  intro xs
  induction xs with
  | nil =>
      intro ys heq
      cases ys with
      | nil => rfl
      | cons _ _ => cases heq
  | cons x xt ih =>
      intro ys heq
      cases ys with
      | nil => cases heq
      | cons y yt =>
          simp only [escapeHtml, List.map_cons, List.cons.injEq] at heq
          exact congrArg₂ List.cons (hchar heq.1) (ih heq.2)

/-- Response buffer holding escaped HTML tokens written across handler actions. -/
structure HtmlResponseState where
  tokens : List HtmlToken
  deriving DecidableEq, Repr

/-- Actions writing content to an HTML response sink. -/
inductive HtmlResponseAct where
  | writeUntrusted (raw : List Char)
  | writeSafeToken (tok : HtmlToken)
  | clear

/-- Executable response step: untrusted strings pass through `escapeHtml`; direct tokens must
pass `isSafeHtmlToken`. -/
def htmlResponseExec (s : HtmlResponseState) (a : HtmlResponseAct) : Option HtmlResponseState :=
  match a with
  | .writeUntrusted raw => some { tokens := s.tokens ++ escapeHtml raw }
  | .writeSafeToken tok =>
      if isSafeHtmlToken tok then some { tokens := s.tokens ++ [tok] } else none
  | .clear => some { tokens := [] }

/-- HTML response sink transition system starting with an empty buffer. -/
def htmlResponseSystem : FuncSystem HtmlResponseState HtmlResponseAct where
  init s := s.tokens = []
  exec := htmlResponseExec

/-- Set of tokens currently present in the HTML response buffer. -/
def htmlEmittedTokens (s : HtmlResponseState) : Set HtmlToken :=
  {t | t ∈ s.tokens}

/-- Set of serialized characters produced from the HTML response buffer. -/
def htmlEmittedChars (s : HtmlResponseState) : Set Char :=
  {c | c ∈ s.tokens.flatMap serializeHtmlToken}

/-- Every reachable HTML response buffer contains zero unescaped metacharacter tokens. -/
theorem html_response_safe :
    IsInvariant htmlResponseSystem.toTransitionSystem
      (SafeOutput htmlEmittedTokens {t | ¬ isRawHtmlMeta t}) := by
  apply IsInductive.isInvariant
  refine SafeOutput.isInductive_of_step ?_ ?_
  · intro s hs t ht
    change t ∈ s.tokens at ht
    rw [hs] at ht
    cases ht
  · intro a s s' t hstep ht
    cases a with
    | writeUntrusted raw =>
        dsimp [FuncSystem.toTransitionSystem, htmlResponseSystem, htmlResponseExec] at hstep
        injection hstep with hEq
        subst hEq
        change t ∈ s.tokens ++ escapeHtml raw at ht
        rcases List.mem_append.mp ht with hold | hnew
        · exact Or.inl hold
        · exact Or.inr (html_escape_neutralizes.neutralizes raw t hnew)
    | writeSafeToken tok =>
        dsimp [FuncSystem.toTransitionSystem, htmlResponseSystem, htmlResponseExec] at hstep
        split at hstep
        · next hsafe =>
            injection hstep with hEq
            subst hEq
            change t ∈ s.tokens ++ [tok] at ht
            rcases List.mem_append.mp ht with hold | hnew
            · exact Or.inl hold
            · right
              change ¬ isRawHtmlMeta t
              rw [List.mem_singleton.mp hnew]
              cases tok with
              | plain c =>
                  simp only [isSafeHtmlToken, Bool.not_eq_true'] at hsafe
                  simp [isRawHtmlMeta, hsafe]
              | _ => simp [isRawHtmlMeta]
        · cases hstep
    | clear =>
        dsimp [FuncSystem.toTransitionSystem, htmlResponseSystem, htmlResponseExec] at hstep
        injection hstep with hEq
        subst hEq
        change t ∈ ([] : List HtmlToken) at ht
        cases ht

/-- Every reachable serialized HTML response contains no raw `<`, `>`, `"`, or `'` characters. -/
theorem html_response_no_markup :
    IsInvariant htmlResponseSystem.toTransitionSystem
      (SafeOutput htmlEmittedChars {c | ¬ isRawMarkupChar c}) := by
  intro s hreach c hc
  change c ∈ s.tokens.flatMap serializeHtmlToken at hc
  obtain ⟨tok, htok, hmem⟩ := List.mem_flatMap.mp hc
  exact serializeHtmlToken_no_raw_markup (html_response_safe s hreach htok) hmem

/-- Attempting to inject a raw `<` token directly into the sink is rejected. -/
theorem html_rejects_raw_script_char :
    htmlResponseExec { tokens := [] } (.writeSafeToken (.plain '<')) = none := by
  decide

/-- Negative example: the identity encoder violates `EncoderSpec` for raw HTML markup. -/
theorem unescaped_violates_encoder :
    ¬ EncoderSpec (fun (r : List Char) => r) isRawMarkupChar := by
  intro h
  exact h.neutralizes ['<'] '<' (List.mem_singleton.mpr rfl) (Or.inl rfl)

/-- Non-vacuity: writing `"<s>"` appends escaped tokens and really updates the buffer. -/
theorem html_response_nonvacuous : NonVacuous htmlResponseSystem.toTransitionSystem := by
  refine ⟨{ tokens := [] }, .writeUntrusted ['<', 's', '>'],
    { tokens := [.entityLt, .plain 's', .entityGt] }, Reachable.init rfl, ?_, ?_⟩
  · change htmlResponseExec { tokens := [] } (.writeUntrusted ['<', 's', '>']) =
      some { tokens := [.entityLt, .plain 's', .entityGt] }
    decide
  · intro h
    cases h

/-! #### Worked Example 2: Canonicalizing Sandboxed Filesystem (CWE-22, CWE-23, CWE-59) -/

/-- A single relative path component is clean when it is non-empty, neither `.` nor `..`, and
contains no path separator or NUL character. -/
def isSafePathSeg (seg : String) : Bool :=
  !seg.isEmpty && seg != "." && seg != ".." &&
    seg.toList.all (fun c => c != '/' && c != '\\' && c != '\x00')

/-- Stack-based relative path canonicalizer. Collapses empty and `.` segments, pops on `..`,
and returns `none` if `..` would climb above the sandbox root or a segment is malformed. -/
def normalizeRelAux (revStack : List String) : List String → Option (List String)
  | [] => some revStack.reverse
  | seg :: rest =>
      if seg == "" || seg == "." then
        normalizeRelAux revStack rest
      else if seg == ".." then
        match revStack with
        | [] => none
        | _ :: tail => normalizeRelAux tail rest
      else if isSafePathSeg seg then
        normalizeRelAux (seg :: revStack) rest
      else
        none

/-- Canonicalize a requested path under `root`, resolving an optional symlink table and
rejecting any target (direct or via symlink) that escapes `root`. -/
def resolveSandboxed (root : List String) (symlinks : List String → Option (List String))
    (req : List String) : Option (List String) :=
  match normalizeRelAux [] req with
  | none => none
  | some rel =>
      let candidate := root ++ rel
      match symlinks candidate with
      | none => some candidate
      | some target =>
          match normalizeRelAux [] target with
          | none => none
          | some canonTarget =>
              if root.isPrefixOf canonTarget then some canonTarget else none

/-- Every segment emitted by `normalizeRelAux` passes `isSafePathSeg` (so no `.`, `..`,
separators, or NUL bytes remain). -/
theorem normalizeRelAux_all_safe (revStack req out : List String)
    (hstk : ∀ s ∈ revStack, isSafePathSeg s = true)
    (hres : normalizeRelAux revStack req = some out) :
    ∀ s ∈ out, isSafePathSeg s = true := by
  induction req generalizing revStack with
  | nil =>
      simp only [normalizeRelAux, Option.some.injEq] at hres
      subst hres
      intro s hs
      exact hstk s (List.mem_reverse.mp hs)
  | cons seg rest ih =>
      unfold normalizeRelAux at hres
      split_ifs at hres with hdot hup hsafe
      · exact ih revStack hstk hres
      · cases revStack with
        | nil => cases hres
        | cons _ tail =>
            exact ih tail (fun s hs => hstk s (List.mem_cons_of_mem _ hs)) hres
      · refine ih (seg :: revStack) ?_ hres
        intro s hs
        rcases List.mem_cons.mp hs with rfl | htail
        · exact hsafe
        · exact hstk s htail

/-- `resolveSandboxed` satisfies `CanonicalPathSpec`: every resolved path begins with `root`. -/
theorem sandbox_resolve_spec (root : List String)
    (symlinks : List String → Option (List String)) :
    CanonicalPathSpec root (resolveSandboxed root symlinks) where
  stays_within_root req canon hres := by
    unfold resolveSandboxed at hres
    cases hnorm : normalizeRelAux [] req with
    | none => rw [hnorm] at hres; cases hres
    | some rel =>
        rw [hnorm] at hres
        dsimp only at hres
        cases hsym : symlinks (root ++ rel) with
        | none =>
            rw [hsym] at hres
            injection hres with hEq
            subst hEq
            exact List.prefix_append root rel
        | some target =>
            rw [hsym] at hres
            dsimp only at hres
            cases htnorm : normalizeRelAux [] target with
            | none => rw [htnorm] at hres; cases hres
            | some canonTarget =>
                rw [htnorm] at hres
                dsimp only at hres
                split at hres
                · next hpfx =>
                    injection hres with hEq
                    subst hEq
                    exact List.isPrefixOf_iff_prefix.mp hpfx
                · cases hres

/-- State recording every canonical file path opened by the sandboxed filesystem service. -/
structure SandboxFsState where
  accessed : List (List String)
  deriving DecidableEq, Repr

/-- Filesystem request actions carrying untrusted user-supplied path segments. -/
inductive SandboxFsAct where
  | readFile (req : List String)
  | writeFile (req : List String)

/-- Request path carried by a filesystem action. -/
def sandboxActReq : SandboxFsAct → List String
  | .readFile r => r
  | .writeFile r => r

/-- Executable sandboxed filesystem step enforcing canonical path containment. -/
def sandboxFsExec (root : List String) (symlinks : List String → Option (List String))
    (s : SandboxFsState) (a : SandboxFsAct) : Except String SandboxFsState :=
  match resolveSandboxed root symlinks (sandboxActReq a) with
  | some canon => Except.ok { accessed := canon :: s.accessed }
  | none => Except.error "path escapes sandbox root"

/-- Sandboxed filesystem transition system starting with no accessed paths. -/
def sandboxFsSystem (root : List String) (symlinks : List String → Option (List String)) :
    ExceptSystem SandboxFsState SandboxFsAct String where
  init s := s.accessed = []
  exec := sandboxFsExec root symlinks

/-- Set of canonical paths accessed so far. -/
def sandboxAccessed (s : SandboxFsState) : Set (List String) :=
  {p | p ∈ s.accessed}

/-- Every path accessed in any reachable state stays prefixed by `root`. -/
theorem sandbox_path_contained (root : List String)
    (symlinks : List String → Option (List String)) :
    IsInvariant (sandboxFsSystem root symlinks).toTransitionSystem
      (PathContained sandboxAccessed root) := by
  refine (sandboxFsSystem root symlinks).isInvariant_of_exec ?_ ?_
  · intro s hs p hp
    change p ∈ s.accessed at hp
    rw [hs] at hp
    cases hp
  · intro s a s' hinv hstep p hp
    dsimp [sandboxFsSystem, sandboxFsExec] at hstep
    cases hres : resolveSandboxed root symlinks (sandboxActReq a) with
    | none =>
        rw [hres] at hstep
        cases hstep
    | some canon =>
        rw [hres] at hstep
        injection hstep with hEq
        subst hEq
        change p ∈ canon :: s.accessed at hp
        rcases List.mem_cons.mp hp with rfl | hold
        · exact (sandbox_resolve_spec root symlinks).stays_within_root _ _ hres
        · exact hinv hold

/-- A relative `..` traversal escaping above the sandbox root is rejected (`CWE-22` / `CWE-23`). -/
theorem sandbox_rejects_parent_escape :
    resolveSandboxed ["var", "data"] (fun _ => none) ["sub", "..", "..", "etc", "passwd"] = none := by
  rfl

/-- A symlink inside the sandbox pointing outside `root` is rejected (`CWE-59`). -/
theorem sandbox_rejects_symlink_escape :
    resolveSandboxed ["var", "data"]
      (fun p => if p == ["var", "data", "link"] then some ["etc", "shadow"] else none)
      ["link"] = none := by
  rfl

/-- Non-vacuity: an in-bounds path using `.` and internal `..` resolves inside `root`. -/
theorem sandbox_nonvacuous :
    NonVacuous (sandboxFsSystem ["var", "data"] (fun _ => none)).toTransitionSystem := by
  refine ⟨{ accessed := [] }, .readFile [".", "sub", "..", "report.txt"],
    { accessed := [["var", "data", "report.txt"]] }, Reachable.init rfl, rfl, ?_⟩
  intro h
  cases h

/-! #### Worked Example 3: Bounded Memory / Payload Allocator (CWE-400) -/

/-- Total bytes across a list of `(allocId, size)` pairs. -/
def allocSum (xs : List (Nat × Nat)) : Nat :=
  (xs.map Prod.snd).sum

/-- Remove the first entry matching `id`, returning its freed size and the remaining list. -/
def removeAlloc (id : Nat) : List (Nat × Nat) → Option (Nat × List (Nat × Nat))
  | [] => none
  | (k, sz) :: rest =>
      if k == id then
        some (sz, rest)
      else
        match removeAlloc id rest with
        | none => none
        | some (freed, tail) => some (freed, (k, sz) :: tail)

theorem removeAlloc_sum (id : Nat) (xs : List (Nat × Nat)) (sz : Nat) (ys : List (Nat × Nat))
    (h : removeAlloc id xs = some (sz, ys)) : sz + allocSum ys = allocSum xs := by
  induction xs generalizing ys with
  | nil => cases h
  | cons entry rest ih =>
      obtain ⟨k, s⟩ := entry
      unfold removeAlloc at h
      split at h
      · injection h with hEq
        obtain ⟨rfl, rfl⟩ := Prod.mk.inj hEq
        simp [allocSum]
      · cases hrec : removeAlloc id rest with
        | none => rw [hrec] at h; cases h
        | some pair =>
            obtain ⟨freed, tail⟩ := pair
            rw [hrec] at h
            injection h with hEq
            obtain ⟨rfl, rfl⟩ := Prod.mk.inj hEq
            have := ih tail hrec
            simp only [allocSum, List.map_cons, List.sum_cons] at this ⊢
            omega

/-- Allocator tracking active `(id, bytes)` allocations alongside a cached running total. -/
structure PoolAllocState where
  allocs : List (Nat × Nat)
  totalBytes : Nat
  deriving DecidableEq, Repr

/-- Resource allocation lifecycle actions. -/
inductive PoolAllocAct where
  | alloc (id size : Nat)
  | free (id : Nat)
  | reset

/-- Requested byte size of each action (`0` for non-allocating actions). -/
def poolReqSize : PoolAllocAct → Nat
  | .alloc _ size => size
  | .free _ => 0
  | .reset => 0

/-- Executable allocator step enforcing both the per-request ceiling `maxSingle` and the
aggregate ceiling `maxTotal`. -/
def poolAllocExec (maxSingle maxTotal : Nat) (s : PoolAllocState) (a : PoolAllocAct) :
    Except String PoolAllocState :=
  match a with
  | .alloc id size =>
      if size ≤ maxSingle ∧ s.totalBytes + size ≤ maxTotal ∧ (∀ p ∈ s.allocs, p.1 ≠ id) then
        Except.ok { allocs := (id, size) :: s.allocs, totalBytes := s.totalBytes + size }
      else
        Except.error "allocation exceeds quota or duplicates id"
  | .free id =>
      match removeAlloc id s.allocs with
      | some (sz, rest) => Except.ok { allocs := rest, totalBytes := s.totalBytes - sz }
      | none => Except.error "unknown allocation"
  | .reset => Except.ok { allocs := [], totalBytes := 0 }

/-- Bounded allocator system starting with zero bytes allocated. -/
def poolAllocSystem (maxSingle maxTotal : Nat) :
    ExceptSystem PoolAllocState PoolAllocAct String where
  init s := s.allocs = [] ∧ s.totalBytes = 0
  exec := poolAllocExec maxSingle maxTotal

/-- Inductive strengthening: cached `totalBytes` equals `allocSum allocs` and stays `≤ maxTotal`. -/
theorem pool_alloc_inductive (maxSingle maxTotal : Nat) :
    IsInductive (poolAllocSystem maxSingle maxTotal).toTransitionSystem
      (fun s => s.totalBytes = allocSum s.allocs ∧ s.totalBytes ≤ maxTotal) := by
  refine (poolAllocSystem maxSingle maxTotal).isInductive_of_exec ?_ ?_
  · intro s ⟨ha, ht⟩
    rw [ha, ht]
    exact ⟨rfl, Nat.zero_le _⟩
  · intro s a s' ⟨hsum, hle⟩ hstep
    cases a with
    | alloc id size =>
        dsimp [poolAllocSystem, poolAllocExec] at hstep
        split at hstep
        · next hcond =>
            injection hstep with hEq
            subst hEq
            simp only [allocSum, List.map_cons, List.sum_cons] at hsum ⊢
            omega
        · cases hstep
    | free id =>
        dsimp [poolAllocSystem, poolAllocExec] at hstep
        cases hrem : removeAlloc id s.allocs with
        | none => rw [hrem] at hstep; cases hstep
        | some pair =>
            obtain ⟨sz, rest⟩ := pair
            rw [hrem] at hstep
            injection hstep with hEq
            subst hEq
            have hremSum := removeAlloc_sum id s.allocs sz rest hrem
            dsimp only
            omega
    | reset =>
        dsimp [poolAllocSystem, poolAllocExec] at hstep
        injection hstep with hEq
        subst hEq
        exact ⟨rfl, Nat.zero_le _⟩

/-- Actual summed allocation bytes stay bounded within `[0, maxTotal]` on all reachable states. -/
theorem pool_alloc_bounded (maxSingle maxTotal : Nat) :
    IsInvariant (poolAllocSystem maxSingle maxTotal).toTransitionSystem
      (ResourceBounded (fun s => allocSum s.allocs) maxTotal) :=
  isInvariant_of_strengthening (pool_alloc_inductive maxSingle maxTotal) fun s ⟨hsum, hle⟩ => by
    rw [resourceBounded_iff, ← hsum]
    exact hle

/-- The allocator satisfies the full `AllocationGuardSpec` (per-request and total caps). -/
theorem pool_alloc_guard_spec (maxSingle maxTotal : Nat) :
    AllocationGuardSpec (poolAllocSystem maxSingle maxTotal).toTransitionSystem
      (fun s => allocSum s.allocs) poolReqSize maxSingle maxTotal where
  single_capped a s s' hstep := by
    cases a with
    | alloc id size =>
        dsimp [ExceptSystem.toTransitionSystem, poolAllocSystem, poolAllocExec] at hstep
        split at hstep
        · next hcond => exact hcond.1
        · cases hstep
    | free _ => exact Nat.zero_le _
    | reset => exact Nat.zero_le _
  total_bounded := pool_alloc_bounded maxSingle maxTotal

/-- A single request above `maxSingle` is rejected even when `maxTotal` has headroom. -/
theorem pool_alloc_rejects_oversized :
    poolAllocExec 64 256 { allocs := [], totalBytes := 0 } (.alloc 1 65) =
      Except.error "allocation exceeds quota or duplicates id" := by
  simp [poolAllocExec]

/-- A request that would exceed the aggregate budget `maxTotal` is rejected. -/
theorem pool_alloc_rejects_exhaustion :
    poolAllocExec 64 100 { allocs := [(1, 60)], totalBytes := 60 } (.alloc 2 41) =
      Except.error "allocation exceeds quota or duplicates id" := by
  simp [poolAllocExec]

/-- Non-vacuity: allocating `32` bytes under `(64, 256)` succeeds and changes the state. -/
theorem pool_alloc_nonvacuous :
    NonVacuous (poolAllocSystem 64 256).toTransitionSystem := by
  refine ⟨{ allocs := [], totalBytes := 0 }, .alloc 1 32,
    { allocs := [(1, 32)], totalBytes := 32 }, Reachable.init ⟨rfl, rfl⟩, ?_, ?_⟩
  · simp [ExceptSystem.toTransitionSystem, poolAllocSystem, poolAllocExec]
  · intro h
    cases h

/-! #### Worked Example 4: Redacted Public Response Service (CWE-200) -/

/-- Service state partitioned into public fields, confidential secrets, and the latest external
response body. -/
structure RedactedState where
  publicFields : Nat → Option String
  secretFields : Nat → Option String
  lastResponse : String

/-- Service actions separating public updates, secret rotation, public reads, and sanitized
error responses. -/
inductive RedactedAct where
  | setPublic (k : Nat) (v : String)
  | setSecret (k : Nat) (v : String)
  | fetchPublic (k : Nat)
  | reportError (code : Nat)

/-- Executable step: secret updates never alter `publicFields` or `lastResponse`, and reads /
error reports never inspect `secretFields`. -/
def redactedExec (s : RedactedState) (a : RedactedAct) : Option RedactedState :=
  match a with
  | .setPublic k v =>
      some
        { s with
          publicFields := fun k' => if k' = k then some v else s.publicFields k'
          lastResponse := "ok" }
  | .setSecret k v =>
      some { s with secretFields := fun k' => if k' = k then some v else s.secretFields k' }
  | .fetchPublic k =>
      some { s with lastResponse := (s.publicFields k).getD "not_found" }
  | .reportError code =>
      some { s with lastResponse := s!"error:{code}" }

/-- Redacted response system starting with empty public fields and an empty response; secrets
may hold arbitrary initial values. -/
def redactedSystem : FuncSystem RedactedState RedactedAct where
  init s := (∀ k, s.publicFields k = none) ∧ s.lastResponse = ""
  exec := redactedExec

/-- Public projection used for low-equivalence: excludes `secretFields` completely. -/
def redactedPublicView (s : RedactedState) : (Nat → Option String) × String :=
  (s.publicFields, s.lastResponse)

/-- External observation exposed to an unprivileged caller. -/
def redactedObserve (s : RedactedState) : String :=
  s.lastResponse

/-- Unified key-partitioned field map (`false` = public, `true` = secret) for `Patterns.Frame`. -/
def redactedField (s : RedactedState) : Bool × Nat → Option String
  | (false, k) => s.publicFields k
  | (true, k) => s.secretFields k

/-- Field footprint touched by each action. -/
def redactedTouched : RedactedAct → Set (Bool × Nat)
  | .setPublic k _ => {(false, k)}
  | .setSecret k _ => {(true, k)}
  | .fetchPublic _ => ∅
  | .reportError _ => ∅

/-- The redacted response service satisfies `NonInterferenceSpec`. -/
theorem redacted_non_interference :
    NonInterferenceSpec redactedSystem.toTransitionSystem redactedPublicView redactedObserve where
  nonLeakage s₁ s₂ hlow := (Prod.mk.inj hlow).2
  stepNonInterference a s₁ s₂ s₁' s₂' hlow h₁ h₂ := by
    obtain ⟨hpub, hresp⟩ := Prod.mk.inj hlow
    cases a with
    | setPublic k v =>
        dsimp [FuncSystem.toTransitionSystem, redactedSystem, redactedExec] at h₁ h₂
        injection h₁ with e₁; injection h₂ with e₂; subst e₁; subst e₂
        simp [LowEquiv, redactedPublicView, hpub]
    | setSecret k v =>
        dsimp [FuncSystem.toTransitionSystem, redactedSystem, redactedExec] at h₁ h₂
        injection h₁ with e₁; injection h₂ with e₂; subst e₁; subst e₂
        simp [LowEquiv, redactedPublicView, hpub, hresp]
    | fetchPublic k =>
        dsimp [FuncSystem.toTransitionSystem, redactedSystem, redactedExec] at h₁ h₂
        injection h₁ with e₁; injection h₂ with e₂; subst e₁; subst e₂
        simp [LowEquiv, redactedPublicView, hpub]
    | reportError code =>
        dsimp [FuncSystem.toTransitionSystem, redactedSystem, redactedExec] at h₁ h₂
        injection h₁ with e₁; injection h₂ with e₂; subst e₁; subst e₂
        simp [LowEquiv, redactedPublicView, hpub]

/-- Trace-level non-leakage: identical action sequences started from states differing only in
`secretFields` yield identical external responses. -/
theorem redacted_execution_non_leakage {acts : List RedactedAct} {s₁ s₂ s₁' s₂' : RedactedState}
    (hlow : LowEquiv redactedPublicView s₁ s₂)
    (h₁ : Execution redactedSystem.toTransitionSystem s₁ acts s₁')
    (h₂ : Execution redactedSystem.toTransitionSystem s₂ acts s₂') :
    redactedObserve s₁' = redactedObserve s₂' :=
  redacted_non_interference.execution_non_leakage hlow h₁ h₂

/-- Frame isolation: secret writes never touch any public key and public writes touch only
their own key. -/
theorem redacted_secret_frame :
    Patterns.Frame redactedSystem.toTransitionSystem redactedTouched redactedField := by
  intro a s s' hstep key hnot
  cases a with
  | setPublic k v =>
      dsimp [FuncSystem.toTransitionSystem, redactedSystem, redactedExec] at hstep
      injection hstep with hEq; subst hEq
      cases key with
      | mk isSec k' =>
          cases isSec
          · have hne : k' ≠ k := fun he => hnot (by simp [redactedTouched, he])
            simp [redactedField, hne]
          · rfl
  | setSecret k v =>
      dsimp [FuncSystem.toTransitionSystem, redactedSystem, redactedExec] at hstep
      injection hstep with hEq; subst hEq
      cases key with
      | mk isSec k' =>
          cases isSec
          · rfl
          · have hne : k' ≠ k := fun he => hnot (by simp [redactedTouched, he])
            simp [redactedField, hne]
  | fetchPublic k =>
      dsimp [FuncSystem.toTransitionSystem, redactedSystem, redactedExec] at hstep
      injection hstep with hEq; subst hEq
      cases key with | mk isSec _ => cases isSec <;> rfl
  | reportError code =>
      dsimp [FuncSystem.toTransitionSystem, redactedSystem, redactedExec] at hstep
      injection hstep with hEq; subst hEq
      cases key with | mk isSec _ => cases isSec <;> rfl

/-- Negative example: an observer that includes a secret field violates `NonLeakage`. -/
theorem leaky_observe_violates_non_leakage :
    ¬ NonLeakage redactedPublicView (fun s => (s.secretFields 0).getD "") := by
  intro h
  let s₁ : RedactedState := ⟨fun _ => none, fun _ => some "tok-a", ""⟩
  let s₂ : RedactedState := ⟨fun _ => none, fun _ => some "tok-b", ""⟩
  have heq := h s₁ s₂ rfl
  simp [s₁, s₂] at heq

/-- Non-vacuity: setting a public field really updates the external response. -/
theorem redacted_nonvacuous : NonVacuous redactedSystem.toTransitionSystem := by
  let s₀ : RedactedState := ⟨fun _ => none, fun _ => some "secret", ""⟩
  refine ⟨s₀, .setPublic 1 "hello", _, Reachable.init ⟨fun _ => rfl, rfl⟩, rfl, ?_⟩
  intro h
  have hr := congrArg RedactedState.lastResponse h
  simp [s₀] at hr

/-! #### Worked Example 5: Allow-Listed Endpoint Input Validator (CWE-20) -/

/-- Untrusted external endpoint configuration submitted at an API boundary. -/
structure EndpointInput where
  scheme : String
  port : Nat
  ident : String
  deriving DecidableEq, Repr

/-- Explicit allow-list of permitted URL schemes. -/
def allowedSchemes : List String :=
  ["https", "http"]

/-- Character allow-list for endpoint identifiers: ASCII alphanumerics, `_`, or `-`. -/
def isIdentChar (c : Char) : Bool :=
  c.isAlphanum || c == '_' || c == '-'

/-- Bounded, allow-listed identifier predicate. -/
def isValidIdent (s : String) : Bool :=
  !s.isEmpty && s.length ≤ 64 && s.toList.all isIdentChar

/-- Formal allow-list domain for accepted `EndpointInput` records. -/
def validEndpointDomain : Set EndpointInput :=
  {r | r.scheme ∈ allowedSchemes ∧ (1 ≤ r.port ∧ r.port ≤ 65535) ∧ isValidIdent r.ident = true}

/-- Executable allow-list boundary validator (`parse, don't trust`). -/
def validateEndpoint (r : EndpointInput) : Option EndpointInput :=
  if r.scheme ∈ allowedSchemes && decide (1 ≤ r.port) && decide (r.port ≤ 65535) &&
      isValidIdent r.ident then
    some r
  else
    none

/-- `validateEndpoint` is sound with respect to `validEndpointDomain`. -/
theorem validateEndpoint_spec : InputValidatorSpec validateEndpoint validEndpointDomain where
  sound raw v hv := by
    unfold validateEndpoint at hv
    split at hv
    · next hcond =>
        injection hv with hEq
        subst hEq
        simp only [Bool.and_eq_true, decide_eq_true_eq] at hcond
        exact ⟨hcond.1.1.1, ⟨hcond.1.1.2, hcond.1.2⟩, hcond.2⟩
    · cases hv

/-- Registry storing accepted endpoint configurations. -/
structure EndpointState where
  entries : List EndpointInput
  deriving DecidableEq, Repr

/-- Boundary actions on the endpoint registry. -/
inductive EndpointAct where
  | register (raw : EndpointInput)
  | remove (ident : String)

/-- Executable registry step gating every `register` through `validateEndpoint`. -/
def endpointExec (s : EndpointState) (a : EndpointAct) : Except String EndpointState :=
  match a with
  | .register raw =>
      match validateEndpoint raw with
      | some clean => Except.ok { entries := clean :: s.entries }
      | none => Except.error "input rejected by allow-list validator"
  | .remove ident =>
      Except.ok { entries := s.entries.filter (fun e => e.ident != ident) }

/-- Endpoint registry transition system starting empty. -/
def endpointSystem : ExceptSystem EndpointState EndpointAct String where
  init s := s.entries = []
  exec := endpointExec

/-- Set of endpoint records currently stored in the registry. -/
def endpointStored (s : EndpointState) : Set EndpointInput :=
  {e | e ∈ s.entries}

/-- Every endpoint stored in any reachable state belongs to `validEndpointDomain`. -/
theorem endpoint_allow_listed :
    IsInvariant endpointSystem.toTransitionSystem
      (InputAllowListed endpointStored validEndpointDomain) := by
  refine endpointSystem.isInvariant_of_exec ?_ ?_
  · intro s hs e he
    change e ∈ s.entries at he
    rw [hs] at he
    cases he
  · intro s a s' hinv hstep e he
    cases a with
    | register raw =>
        dsimp [endpointSystem, endpointExec] at hstep
        cases hv : validateEndpoint raw with
        | none => rw [hv] at hstep; cases hstep
        | some clean =>
            rw [hv] at hstep
            injection hstep with hEq
            subst hEq
            change e ∈ clean :: s.entries at he
            rcases List.mem_cons.mp he with rfl | hold
            · exact validateEndpoint_spec.sound raw e hv
            · exact hinv hold
    | remove ident =>
        dsimp [endpointSystem, endpointExec] at hstep
        injection hstep with hEq
        subst hEq
        exact hinv (List.mem_filter.mp he).1

/-- A disallowed URI scheme (`javascript:`) is rejected at the boundary. -/
theorem endpoint_rejects_disallowed_scheme :
    validateEndpoint ⟨"javascript", 443, "api-1"⟩ = none := by
  rfl

/-- An out-of-range port (`0`) is rejected at the boundary. -/
theorem endpoint_rejects_zero_port :
    validateEndpoint ⟨"https", 0, "api-1"⟩ = none := by
  rfl

/-- An identifier containing shell/SQL delimiter characters is rejected at the boundary. -/
theorem endpoint_rejects_bad_ident :
    validateEndpoint ⟨"https", 443, "api;drop"⟩ = none := by
  rfl

/-- Non-vacuity: registering a valid HTTPS endpoint succeeds and populates the registry. -/
theorem endpoint_nonvacuous : NonVacuous endpointSystem.toTransitionSystem := by
  refine ⟨{ entries := [] }, .register ⟨"https", 443, "api-1"⟩,
    { entries := [⟨"https", 443, "api-1"⟩] }, Reachable.init rfl, rfl, ?_⟩
  intro h
  cases h

end Example

end InvariantDB.Domains.Security
