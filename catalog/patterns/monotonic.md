# Pattern: `Monotonic`

- **Formal Intuition**: `measure s ≤ measure s'` across every step
- **Common Inductive Helpers**: Non-decreasing sequence numbers / timestamps
- **Typical Exceptions**: Explicit resets in new epochs or admin rollbacks

## Canonical Invariants Using This Pattern

| Invariant ID | Name | Domains | Empirical Support | Lean Symbols |
| --- | --- | --- | ---: | --- |
| `discovered.replay_protection` | Monotonic Nonce Replay Protection | `discovered`, `replay_security`, `auth` | 143 | `InvariantDB.Domains.Discovered.Example.gateway_nonce_monotonic`, `InvariantDB.Domains.Discovered.MonotonicNonce` |
| `workflow.terminal_and_legal_transitions` | Legal Transitions & Absorbing Terminal States | `workflow` | 116 | `InvariantDB.Domains.Workflow.Example.order_monotonic_progress`, `InvariantDB.Domains.Workflow.Example.order_terminal_absorbing`, `InvariantDB.Domains.Workflow.WorkflowSpec` |
