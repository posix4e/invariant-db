# Pattern: `Exclusive`

- **Formal Intuition**: At most one principal holds resource `r`
- **Common Inductive Helpers**: Lock-owner token or linear ownership check
- **Typical Exceptions**: Shared read locks vs. exclusive write locks

## Canonical Invariants Using This Pattern

| Invariant ID | Name | Domains | Empirical Support | Lean Symbols |
| --- | --- | --- | ---: | --- |
| `consensus.quorum_agreement` | Majority-Quorum Agreement & Monotonic Epochs | `consensus` | 0 | `InvariantDB.Domains.Consensus.Agreement`, `InvariantDB.Domains.Consensus.Example.election_nonvacuous`, `InvariantDB.Domains.Consensus.Example.election_safety`, `InvariantDB.Domains.Consensus.Example.election_term_monotonic`, `InvariantDB.Domains.Consensus.Example.election_vote_stable`, `InvariantDB.Domains.Consensus.Example.quorum_agreement`, `InvariantDB.Domains.Consensus.Example.quorum_decision_reachable`, `InvariantDB.Domains.Consensus.Example.quorum_validity`, `InvariantDB.Domains.Consensus.MonotonicEpoch`, `InvariantDB.Domains.Consensus.Validity`, `InvariantDB.Domains.Consensus.quorum_intersection` |
| `core.exclusive_ownership` | Exclusive Resource Ownership | `allocation`, `consensus`, `auth` | 0 | `InvariantDB.Core.Patterns.Example.lease_exclusive`, `InvariantDB.Core.Patterns.Example.lease_nonvacuous`, `InvariantDB.Core.Patterns.Example.lease_rejects_second_holder`, `InvariantDB.Core.Patterns.Exclusive` |
