# Pattern: `Monotonic`

- **Formal Intuition**: `measure s ≤ measure s'` across every step
- **Common Inductive Helpers**: Non-decreasing sequence numbers / timestamps
- **Typical Exceptions**: Explicit resets in new epochs or admin rollbacks

## Canonical Invariants Using This Pattern

| Invariant ID | Name | Domains | Empirical Support | Lean Symbols |
| --- | --- | --- | ---: | --- |
| `discovered.replay_protection` | Monotonic Nonce Replay Protection | `discovered`, `replay_security`, `auth` | 0 | `InvariantDB.Domains.Discovered.Example.gateway_no_double_accept`, `InvariantDB.Domains.Discovered.Example.gateway_nonce_monotonic`, `InvariantDB.Domains.Discovered.Example.gateway_nonvacuous`, `InvariantDB.Domains.Discovered.Example.gateway_rejects_replay`, `InvariantDB.Domains.Discovered.Example.gateway_replay_protected`, `InvariantDB.Domains.Discovered.Example.gateway_replay_rejected_later`, `InvariantDB.Domains.Discovered.Example.replayable_not_protected`, `InvariantDB.Domains.Discovered.MonotonicNonce`, `InvariantDB.Domains.Discovered.MonotonicNonce.no_double_accept`, `InvariantDB.Domains.Discovered.MonotonicNonce.rejects_replay` |
| `workflow.terminal_and_legal_transitions` | Legal Transitions & Absorbing Terminal States | `workflow` | 0 | `InvariantDB.Domains.Workflow.Example.orderWorkflowSpec`, `InvariantDB.Domains.Workflow.Example.order_legal_transitions`, `InvariantDB.Domains.Workflow.Example.order_monotonic_progress`, `InvariantDB.Domains.Workflow.Example.order_nonvacuous`, `InvariantDB.Domains.Workflow.Example.order_terminal_absorbing`, `InvariantDB.Domains.Workflow.Example.order_terminal_rejects_exit`, `InvariantDB.Domains.Workflow.Example.order_terminal_retry_enabled`, `InvariantDB.Domains.Workflow.LegalTransitions`, `InvariantDB.Domains.Workflow.TerminalAbsorbing`, `InvariantDB.Domains.Workflow.TerminalAbsorbing.execution`, `InvariantDB.Domains.Workflow.WorkflowSpec` |
