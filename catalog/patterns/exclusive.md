# Pattern: `Exclusive`

- **Formal Intuition**: At most one principal holds resource `r`
- **Common Inductive Helpers**: Lock-owner token or linear ownership check
- **Typical Exceptions**: Shared read locks vs. exclusive write locks

## Canonical Invariants Using This Pattern

| Invariant ID | Name | Domains | Empirical Support | Lean Symbols |
| --- | --- | --- | ---: | --- |
| `consensus.quorum_agreement` | Majority-Quorum Agreement & Monotonic Epochs | `consensus` | 21 | `InvariantDB.Domains.Consensus.Example.quorum_agreement`, `InvariantDB.Domains.Consensus.quorum_intersection` |
| `core.exclusive_ownership` | Exclusive Resource Ownership | `allocation`, `consensus`, `auth` | 163 | `InvariantDB.Core.Patterns.Exclusive` |
