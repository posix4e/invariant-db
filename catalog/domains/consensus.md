# Domain: Distributed Protocols & Consensus (`consensus`)

- **Primary Lean 4 Module**: `InvariantDB.Domains.Consensus`
- **Canonical Invariants**: 3

## Kondo Regular Invariants (Message / Monotonicity / Ownership) (`consensus.kondo_regular_invariants`)

- **Structural Pattern**: [`Referential`](../patterns/referential.md)
- **Empirical Predicate Support**: 63
- **Summary**: Protocol safety decomposed into received-implies-sent messages, monotonic counters, and exclusive ownership.
- **Formal Sketch**: `MessageInvariant received sent ∧ OwnershipInvariant owns`
- **Verified Lean 4 Symbols**: `InvariantDB.Domains.Consensus.MessageInvariant`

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

### Empirical GitHub Evidence

- **Certora** (`formal_spec`, `MIT`): `invariant cleanStorageExecutor(uint256 index)` — [source](https://github.com/OpenZeppelin/openzeppelin-contracts/blob/c00c43cc5acdfaff1c65428f7bf63e0e0c6315cf/fv/specs/Account.spec#L56)
- **Certora** (`formal_spec`, `MIT`): `invariant cleanStorageValidator(uint256 index)` — [source](https://github.com/OpenZeppelin/openzeppelin-contracts/blob/c00c43cc5acdfaff1c65428f7bf63e0e0c6315cf/fv/specs/Account.spec#L46)
- **Certora** (`formal_spec`, `MIT`): `invariant indexedContainedExecutor(uint256 index)` — [source](https://github.com/OpenZeppelin/openzeppelin-contracts/blob/c00c43cc5acdfaff1c65428f7bf63e0e0c6315cf/fv/specs/Account.spec#L75)

## Majority-Quorum Agreement & Monotonic Epochs (`consensus.quorum_agreement`)

- **Structural Pattern**: [`Exclusive`](../patterns/exclusive.md)
- **Empirical Predicate Support**: 21
- **Summary**: Any two majority quorums intersect, preventing conflicting decisions while epochs advance monotonically.
- **Formal Sketch**: `IsInvariant ts (Agreement decided) ∧ MonotonicEpoch ts epoch`
- **Verified Lean 4 Symbols**: `InvariantDB.Domains.Consensus.Example.quorum_agreement`, `InvariantDB.Domains.Consensus.quorum_intersection`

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
- one-vote-per-node-per-term inductive strengthening

### Empirical GitHub Evidence

- **TLA+** (`formal_spec`, `UNKNOWN`): `RealInv ==` — [source](https://github.com/tlaplus/Examples/blob/984af672f76467c5d43b699b3f0e3290c300e7a0/specifications/ewd998/EWD998ChanID_export.tla#L30)
- **TLA+** (`formal_spec`, `UNKNOWN`): `BasicInv ==` — [source](https://github.com/tlaplus/Examples/blob/984af672f76467c5d43b699b3f0e3290c300e7a0/specifications/lamport_mutex/LamportMutex_proofs.tla#L283)
- **TLA+** (`formal_spec`, `UNKNOWN`): `FlushInv ==` — [source](https://github.com/tlaplus/Examples/blob/984af672f76467c5d43b699b3f0e3290c300e7a0/specifications/barriers/Barriers.tla#L238)

## Exclusive Resource Ownership (`core.exclusive_ownership`)

- **Structural Pattern**: [`Exclusive`](../patterns/exclusive.md)
- **Empirical Predicate Support**: 163
- **Summary**: At most one principal holds or owns a resource at any reachable state.
- **Formal Sketch**: `IsInvariant ts (Exclusive holds)`
- **Verified Lean 4 Symbols**: `InvariantDB.Core.Patterns.Exclusive`

### When to Use (Trigger Signals)
- [ ] `owner`
- [ ] `holder`
- [ ] `lease`
- [ ] `lock`
- [ ] `exclusive`

### Common Exceptions
- shared read locks vs exclusive write locks

### Inductive Helpers
- ownership token uniqueness
- acquire checks unheld precondition

### Empirical GitHub Evidence

- **TLA+** (`formal_spec`, `UNKNOWN`): `Inv == /\ TypeOK` — [source](https://github.com/tlaplus/Examples/blob/984af672f76467c5d43b699b3f0e3290c300e7a0/specifications/TeachingConcurrency/Simple.tla#L114)
- **TLA+** (`formal_spec`, `UNKNOWN`): `Inv == /\ TypeOK` — [source](https://github.com/tlaplus/Examples/blob/984af672f76467c5d43b699b3f0e3290c300e7a0/specifications/Paxos/Paxos.tla#L203)
- **TLA+** (`formal_spec`, `UNKNOWN`): `Inv == /\ TypeOK` — [source](https://github.com/tlaplus/Examples/blob/984af672f76467c5d43b699b3f0e3290c300e7a0/specifications/LoopInvariance/SumSequence.tla#L126)

