# Domain: Workflows & State Machines (`workflow`)

- **Primary Lean 4 Module**: `InvariantDB.Domains.Workflow`
- **Canonical Invariants**: 2

## Idempotent Retry Handling (`core.idempotent_action`)

- **Structural Pattern**: [`Idempotent`](../patterns/idempotent.md)
- **Empirical Predicate Support**: 0
- **Summary**: Repeating an action or webhook retry produces no further state change.
- **Formal Sketch**: `∀ a, Idempotent (Example.orderSystem).toTransitionSystem a`
- **Verified Lean 4 Symbols**: `InvariantDB.Core.Patterns.Idempotent`, `InvariantDB.Domains.Ledger.Example.double_entry_idempotent_tx`, `InvariantDB.Domains.Ledger.Example.double_entry_transfer_idempotent`, `InvariantDB.Domains.Ledger.IdempotentTxSpec`, `InvariantDB.Domains.Workflow.Example.order_all_idempotent`, `InvariantDB.Domains.Workflow.Example.order_pay_idempotent`

### When to Use (Trigger Signals)
- [ ] `idempotency`
- [ ] `retry`
- [ ] `webhook`
- [ ] `dedup`
- [ ] `tx_id`
- [ ] `request_id`

### Common Exceptions
- non-idempotent external side effects without deduplication key

### Inductive Helpers
- deduplication set of processed keys
- no-op on already-applied key

## Legal Transitions & Absorbing Terminal States (`workflow.terminal_and_legal_transitions`)

- **Structural Pattern**: [`Monotonic`](../patterns/monotonic.md)
- **Empirical Predicate Support**: 0
- **Summary**: Workflows advance monotonically along legal state edges and never exit terminal states.
- **Formal Sketch**: `LegalTransitions (Example.orderSystem).toTransitionSystem (fun s => s.stage) Example.OrderLegal ∧ TerminalAbsorbing (Example.orderSystem).toTransitionSystem (fun s => s.stage) Example.orderTerminal ∧ MonotonicProgress (Example.orderSystem).toTransitionSystem (fun s => Example.stageRank s.stage)`
- **Verified Lean 4 Symbols**: `InvariantDB.Domains.Workflow.Example.orderWorkflowSpec`, `InvariantDB.Domains.Workflow.Example.order_legal_transitions`, `InvariantDB.Domains.Workflow.Example.order_monotonic_progress`, `InvariantDB.Domains.Workflow.Example.order_nonvacuous`, `InvariantDB.Domains.Workflow.Example.order_terminal_absorbing`, `InvariantDB.Domains.Workflow.Example.order_terminal_rejects_exit`, `InvariantDB.Domains.Workflow.Example.order_terminal_retry_enabled`, `InvariantDB.Domains.Workflow.LegalTransitions`, `InvariantDB.Domains.Workflow.TerminalAbsorbing`, `InvariantDB.Domains.Workflow.TerminalAbsorbing.execution`, `InvariantDB.Domains.Workflow.WorkflowSpec`

### When to Use (Trigger Signals)
- [ ] `status`
- [ ] `stage`
- [ ] `workflow`
- [ ] `order`
- [ ] `shipped`
- [ ] `cancelled`
- [ ] `terminal`
- [ ] `transition`

### Common Exceptions
- explicit compensating rollback workflow

### Inductive Helpers
- reject transitions out of terminal stages
- accept duplicate deliveries as no-ops in the stage they lead to
- rank function non-decreasing on legal edges

