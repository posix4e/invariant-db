# Domain: Distributed Protocols & Consensus (`consensus`)

- **Primary Lean 4 Module**: `InvariantDB.Domains.Consensus`
- **Canonical Invariants**: 3

## Kondo Regular Invariants (Message / Monotonicity / Ownership) (`consensus.kondo_regular_invariants`)

- **Structural Pattern**: [`Referential`](../patterns/referential.md)
- **Empirical Predicate Support**: 0
- **Summary**: Protocol safety decomposed into received-implies-sent messages, monotonic counters, and exclusive ownership.
- **Formal Sketch**: `∀ (node : Type) [DecidableEq node] (first n : node), IsInvariant (Example.lockSystem first) (MessageInvariant (fun s => s.received) (fun s => s.sent)) ∧ MonotonicityInvariant (Example.lockSystem first) (fun s => s.epoch n) ∧ IsInvariant (Example.lockSystem first) (OwnershipInvariant (fun s m (_ : Unit) => m ∈ s.holds))`
- **Verified Lean 4 Symbols**: `InvariantDB.Domains.Consensus.Example.lock_epoch_monotonic`, `InvariantDB.Domains.Consensus.Example.lock_message_invariant`, `InvariantDB.Domains.Consensus.Example.lock_nonvacuous`, `InvariantDB.Domains.Consensus.Example.lock_ownership`, `InvariantDB.Domains.Consensus.MessageInvariant`, `InvariantDB.Domains.Consensus.MonotonicityInvariant`, `InvariantDB.Domains.Consensus.OwnershipInvariant`

### When to Use (Trigger Signals)
- [ ] `message`
- [ ] `replica`
- [ ] `ownership`
- [ ] `epoch`
- [ ] `received`
- [ ] `sent`
- [ ] `protocol`

### Common Exceptions
- Byzantine faults exceeding f < n/3

### Inductive Helpers
- Kondo Regular Invariant decomposition: Message, Monotonicity, Ownership
- inductive strengthening LockConsistent: at most one holder, a holder implies no grant in flight, at most one grant in flight

## Majority-Quorum Agreement & Monotonic Epochs (`consensus.quorum_agreement`)

- **Structural Pattern**: [`Exclusive`](../patterns/exclusive.md)
- **Empirical Predicate Support**: 0
- **Summary**: Any two strict-majority quorums intersect, so a single-decree quorum system never decides two values and a term-based election never elects two leaders in one term, while every node's term advances monotonically.
- **Formal Sketch**: `∀ (node val : Type) [Fintype node] [DecidableEq node] (n : node) (t : Nat), IsInvariant (Example.quorumSystem node val) (Agreement (fun s => s.decided)) ∧ IsInvariant (Example.electionSystem node) (Agreement (fun s => s.leader t)) ∧ MonotonicEpoch (Example.electionSystem node) (fun s => s.term n)`
- **Verified Lean 4 Symbols**: `InvariantDB.Domains.Consensus.Agreement`, `InvariantDB.Domains.Consensus.Example.election_nonvacuous`, `InvariantDB.Domains.Consensus.Example.election_safety`, `InvariantDB.Domains.Consensus.Example.election_term_monotonic`, `InvariantDB.Domains.Consensus.Example.election_vote_stable`, `InvariantDB.Domains.Consensus.Example.quorum_agreement`, `InvariantDB.Domains.Consensus.Example.quorum_decision_reachable`, `InvariantDB.Domains.Consensus.Example.quorum_validity`, `InvariantDB.Domains.Consensus.MonotonicEpoch`, `InvariantDB.Domains.Consensus.Validity`, `InvariantDB.Domains.Consensus.quorum_intersection`

### When to Use (Trigger Signals)
- [ ] `quorum`
- [ ] `vote`
- [ ] `ballot`
- [ ] `epoch`
- [ ] `term`
- [ ] `leader`
- [ ] `decide`
- [ ] `consensus`
- [ ] `raft`

### Common Exceptions
- epoch reconfiguration with explicit handoff barrier

### Inductive Helpers
- quorum_intersection via Finset cardinality
- inductive strengthening: every decided value or elected leader is backed by a recorded majority quorum (QuorumVotesFor, LeaderHasQuorum)
- one vote per node per term: a recorded vote never changes (election_vote_stable)

## Exclusive Resource Ownership (`core.exclusive_ownership`)

- **Structural Pattern**: [`Exclusive`](../patterns/exclusive.md)
- **Empirical Predicate Support**: 0
- **Summary**: At most one principal holds or owns a resource at any reachable state.
- **Formal Sketch**: `IsInvariant (Example.leaseSystem).toTransitionSystem (Exclusive Example.leaseHolds)`
- **Verified Lean 4 Symbols**: `InvariantDB.Core.Patterns.Example.lease_exclusive`, `InvariantDB.Core.Patterns.Example.lease_nonvacuous`, `InvariantDB.Core.Patterns.Example.lease_rejects_second_holder`, `InvariantDB.Core.Patterns.Exclusive`

### When to Use (Trigger Signals)
- [ ] `owner`
- [ ] `holder`
- [ ] `lease`
- [ ] `lock`
- [ ] `exclusive`

### Common Exceptions
- shared read locks vs exclusive write locks

### Inductive Helpers
- acquire checks unheld precondition
- release only by the current holder

