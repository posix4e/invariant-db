# Domain: Application Security & Boundary Safety (`security`)

- **Primary Lean 4 Module**: `InvariantDB.Domains.Security`
- **Canonical Invariants**: 5

## Bounded Resource Allocation (`security.bounded_resource_allocation`)

- **Structural Pattern**: [`Bounded`](../patterns/bounded.md)
- **Empirical Predicate Support**: 0
- **Summary**: Per-request allocations stay within maxSingle and aggregate memory usage stays below maxTotal to prevent exhaustion.
- **Formal Sketch**: `∀ maxSingle maxTotal, AllocationGuardSpec (Example.poolAllocSystem maxSingle maxTotal).toTransitionSystem (fun s => Example.allocSum s.allocs) Example.poolReqSize maxSingle maxTotal`
- **Verified Lean 4 Symbols**: `InvariantDB.Domains.Security.AllocationGuardSpec`, `InvariantDB.Domains.Security.AllocationGuardSpec.rejects_oversized`, `InvariantDB.Domains.Security.Example.pool_alloc_bounded`, `InvariantDB.Domains.Security.Example.pool_alloc_guard_spec`, `InvariantDB.Domains.Security.Example.pool_alloc_inductive`, `InvariantDB.Domains.Security.Example.pool_alloc_nonvacuous`, `InvariantDB.Domains.Security.Example.pool_alloc_rejects_exhaustion`, `InvariantDB.Domains.Security.Example.pool_alloc_rejects_oversized`, `InvariantDB.Domains.Security.ResourceBounded`, `InvariantDB.Domains.Security.resourceBounded_iff`

### When to Use (Trigger Signals)
- [ ] `cwe-400`
- [ ] `exhaustion`
- [ ] `max_bytes`
- [ ] `max_payload`
- [ ] `oom`
- [ ] `dos`
- [ ] `memory_budget`
- [ ] `oversized`

### Common Exceptions
- streaming processors with constant memory overhead

### Inductive Helpers
- guard req_bytes <= maxSingle before allocating
- guard totalBytes + req_bytes <= maxTotal
- cached totalBytes equals active allocation sum

## Information Exposure Redaction (`security.info_exposure_non_leakage`)

- **Structural Pattern**: [`Frame`](../patterns/frame.md)
- **Empirical Predicate Support**: 0
- **Summary**: Responses reflect only public state; confidential secrets and PII are redacted from observable replies.
- **Formal Sketch**: `NonInterferenceSpec (Example.redactedSystem).toTransitionSystem Example.redactedPublicView Example.redactedObserve ∧ Frame (Example.redactedSystem).toTransitionSystem Example.redactedTouched Example.redactedField`
- **Verified Lean 4 Symbols**: `InvariantDB.Domains.Security.Example.leaky_observe_violates_non_leakage`, `InvariantDB.Domains.Security.Example.redacted_execution_non_leakage`, `InvariantDB.Domains.Security.Example.redacted_non_interference`, `InvariantDB.Domains.Security.Example.redacted_nonvacuous`, `InvariantDB.Domains.Security.Example.redacted_secret_frame`, `InvariantDB.Domains.Security.LowEquiv`, `InvariantDB.Domains.Security.NonInterferenceSpec`, `InvariantDB.Domains.Security.NonInterferenceSpec.execution_non_leakage`, `InvariantDB.Domains.Security.NonLeakage`, `InvariantDB.Domains.Security.frame_preserves_public_keys`

### When to Use (Trigger Signals)
- [ ] `cwe-200`
- [ ] `redact`
- [ ] `secret`
- [ ] `confidential`
- [ ] `pii`
- [ ] `noninterference`
- [ ] `sensitive`
- [ ] `scrub`

### Common Exceptions
- authenticated secret retrieval endpoints

### Inductive Helpers
- LowEquiv publicView projection omitting secretFields
- Frame isolation separating secrets from public keys

## Canonical Path Sandbox Containment (`security.path_traversal_containment`)

- **Structural Pattern**: [`Referential`](../patterns/referential.md)
- **Empirical Predicate Support**: 0
- **Summary**: Canonicalized paths after dotdot normalization and symlink traversal stay confined beneath the sandbox rootdir.
- **Formal Sketch**: `∀ root symlinks, CanonicalPathSpec root (Example.resolveSandboxed root symlinks) ∧ IsInvariant (Example.sandboxFsSystem root symlinks).toTransitionSystem (PathContained Example.sandboxAccessed root)`
- **Verified Lean 4 Symbols**: `InvariantDB.Domains.Security.CanonicalPathSpec`, `InvariantDB.Domains.Security.CanonicalPathSpec.rejects_outside`, `InvariantDB.Domains.Security.Example.normalizeRelAux_all_safe`, `InvariantDB.Domains.Security.Example.sandbox_nonvacuous`, `InvariantDB.Domains.Security.Example.sandbox_path_contained`, `InvariantDB.Domains.Security.Example.sandbox_rejects_parent_escape`, `InvariantDB.Domains.Security.Example.sandbox_rejects_symlink_escape`, `InvariantDB.Domains.Security.Example.sandbox_resolve_spec`, `InvariantDB.Domains.Security.PathContained`

### When to Use (Trigger Signals)
- [ ] `cwe-22`
- [ ] `traversal`
- [ ] `dotdot`
- [ ] `realpath`
- [ ] `canonicalize`
- [ ] `symlink`
- [ ] `chroot`
- [ ] `basedir`

### Common Exceptions
- explicitly mounted shared asset directories

### Inductive Helpers
- reject dotdot, separator, and nul segments in normalization
- canonicalize symlinks before verifying basedir confinement

## Allowlisted Input Validation (`security.strict_input_validation`)

- **Structural Pattern**: [`Referential`](../patterns/referential.md)
- **Empirical Predicate Support**: 0
- **Summary**: Untrusted payloads are validated against an explicit allowlist of permitted schemas, schemes, and charset rules before persistence.
- **Formal Sketch**: `InputValidatorSpec Example.validateEndpoint Example.validEndpointDomain ∧ IsInvariant (Example.endpointSystem).toTransitionSystem (InputAllowListed Example.endpointStored Example.validEndpointDomain)`
- **Verified Lean 4 Symbols**: `InvariantDB.Domains.Security.Example.endpoint_allow_listed`, `InvariantDB.Domains.Security.Example.endpoint_nonvacuous`, `InvariantDB.Domains.Security.Example.endpoint_rejects_bad_ident`, `InvariantDB.Domains.Security.Example.endpoint_rejects_disallowed_scheme`, `InvariantDB.Domains.Security.Example.endpoint_rejects_zero_port`, `InvariantDB.Domains.Security.Example.validateEndpoint_spec`, `InvariantDB.Domains.Security.InputAllowListed`, `InvariantDB.Domains.Security.InputValidatorSpec`, `InvariantDB.Domains.Security.InputValidatorSpec.rejects_outside`

### When to Use (Trigger Signals)
- [ ] `cwe-20`
- [ ] `allowlist`
- [ ] `whitelist`
- [ ] `untrusted`
- [ ] `sanitize`
- [ ] `schema`
- [ ] `malformed`
- [ ] `charset`

### Common Exceptions
- opaque unparsed payloads forwarded without server interpretation

### Inductive Helpers
- validate untrusted payloads via allowlist before mutating state
- prefer explicit allowlists over denylist regexes

## XSS Output Encoding (`security.xss_output_encoding`)

- **Structural Pattern**: [`Referential`](../patterns/referential.md)
- **Empirical Predicate Support**: 0
- **Summary**: Tainted markup written into HTML sinks is converted to character entities so raw metacharacters never cause script injection.
- **Formal Sketch**: `EncoderSpec Example.escapeHtml Example.isRawHtmlMeta ∧ EncoderSpec Example.renderHtml Example.isRawMarkupChar ∧ IsInvariant (Example.htmlResponseSystem).toTransitionSystem (SafeOutput Example.htmlEmittedChars {c | ¬ Example.isRawMarkupChar c})`
- **Verified Lean 4 Symbols**: `InvariantDB.Domains.Security.EncoderSpec`, `InvariantDB.Domains.Security.EncoderSpec.flatMap_safe`, `InvariantDB.Domains.Security.Example.html_escape_injective`, `InvariantDB.Domains.Security.Example.html_escape_neutralizes`, `InvariantDB.Domains.Security.Example.html_rejects_raw_script_char`, `InvariantDB.Domains.Security.Example.html_render_no_raw_markup`, `InvariantDB.Domains.Security.Example.html_response_no_markup`, `InvariantDB.Domains.Security.Example.html_response_nonvacuous`, `InvariantDB.Domains.Security.Example.html_response_safe`, `InvariantDB.Domains.Security.Example.unescaped_violates_encoder`, `InvariantDB.Domains.Security.SafeOutput`, `InvariantDB.Domains.Security.SafeOutput.isInductive_of_step`

### When to Use (Trigger Signals)
- [ ] `cwe-79`
- [ ] `xss`
- [ ] `htmlspecialchars`
- [ ] `dompurify`
- [ ] `innerhtml`
- [ ] `autoescape`
- [ ] `csp`
- [ ] `sanitize_html`

### Common Exceptions
- presanitized richtext produced by a vetted DOM sanitizer

### Inductive Helpers
- convert angle brackets and ampersands into HTML character entities
- forbid raw unescaped markup in response sinks

