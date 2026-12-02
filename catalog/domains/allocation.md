# Domain: Resource Allocation, Inventory & Booking (`allocation`)

- **Primary Lean 4 Module**: `InvariantDB.Domains.Allocation`
- **Canonical Invariants**: 5

## Capacity Bound & Disjoint Interval Bookings (`allocation.capacity_and_disjoint_bookings`)

- **Structural Pattern**: [`DisjointAlloc`](../patterns/disjointalloc.md)
- **Empirical Predicate Support**: 26
- **Summary**: Allocated quantities stay within capacity and distinct bookings hold pairwise disjoint resource slots.
- **Formal Sketch**: `IsInvariant ts (CapacityBound alloc capacity) ∧ IsInvariant ts (DisjointBookings bookings)`
- **Verified Lean 4 Symbols**: `InvariantDB.Domains.Allocation.CapacityBound`, `InvariantDB.Domains.Allocation.DisjointBookings`

### When to Use (Trigger Signals)
- [ ] `booking`
- [ ] `slot`
- [ ] `interval`
- [ ] `overlap`
- [ ] `capacity`
- [ ] `quota`
- [ ] `disjoint`
- [ ] `calendar`

### Common Exceptions
- overbooking allowances with explicit waitlist

### Inductive Helpers
- sum allocated + req <= capacity
- interval overlap check before booking

### Empirical GitHub Evidence

- **Rust** (`formal_spec`, `MIT`): `ensures **final(t) == 20` — [source](https://github.com/verus-lang/verus/blob/c012fb0332b646820b2909026e17aca06dbf8a11/source/rust_verify_test/tests/mut_refs_modes.rs#L1948)
- **Rust** (`formal_spec`, `MIT`): `ensures *final(a) == 5` — [source](https://github.com/verus-lang/verus/blob/c012fb0332b646820b2909026e17aca06dbf8a11/source/rust_verify_test/tests/mut_refs_loops.rs#L1563)
- **Rust** (`formal_spec`, `MIT`): `ensures *final(a) == 5` — [source](https://github.com/verus-lang/verus/blob/c012fb0332b646820b2909026e17aca06dbf8a11/source/rust_verify_test/tests/mut_refs_loops.rs#L1267)

## Inventory Reservation Conservation (`allocation.reservation_conservation`)

- **Structural Pattern**: [`Conserved`](../patterns/conserved.md)
- **Empirical Predicate Support**: 344
- **Summary**: Inventory buckets satisfy available + reserved + consumed = total across reservations, releases, and consumption.
- **Formal Sketch**: `IsInvariant ts (ReservationConservation available reserved consumed total)`
- **Verified Lean 4 Symbols**: `InvariantDB.Domains.Allocation.Example.inventory_conservation`, `InvariantDB.Domains.Allocation.ReservationConservation`

### When to Use (Trigger Signals)
- [ ] `inventory`
- [ ] `available`
- [ ] `reserved`
- [ ] `consumed`
- [ ] `stock`
- [ ] `reserve`
- [ ] `release`

### Common Exceptions
- explicit restocking or capacity expansion actions

### Inductive Helpers
- guard qty <= available on reserve
- guard qty <= reserved on release/consume

### Empirical GitHub Evidence

- **Python** (`runtime_guard`, `MIT`): `process.stdout is not None` — [source](https://github.com/duckdb/duckdb/blob/48355c3cee9af19d0236248b875103890c851d2d/scripts/ci/filter_ninja_output.py#L57)
- **Python** (`runtime_guard`, `Apache-2.0`): `dtstart is not None` — [source](https://github.com/PrefectHQ/prefect/blob/b12f0a0e080af7f869d07e6e3605dff426785ca3/src/prefect/client/schemas/schedules.py#L327)
- **Python** (`runtime_guard`, `Apache-2.0`): `dtstart is not None` — [source](https://github.com/PrefectHQ/prefect/blob/b12f0a0e080af7f869d07e6e3605dff426785ca3/src/prefect/client/schemas/schedules.py#L350)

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

## Non-Negative Account Balances (`ledger.non_negative_balances`)

- **Structural Pattern**: [`NonNegative`](../patterns/nonnegative.md)
- **Empirical Predicate Support**: 540
- **Summary**: All non-exempt accounts maintain non-negative balances across transitions.
- **Formal Sketch**: `IsInvariant ts (NonNegative exempt (fun s a => balances s a))`
- **Verified Lean 4 Symbols**: `InvariantDB.Core.Patterns.NonNegative`

### When to Use (Trigger Signals)
- [ ] `debit`
- [ ] `withdraw`
- [ ] `transfer`
- [ ] `balance`
- [ ] `available`
- [ ] `overdraft`

### Common Exceptions
- system treasury, mint, or overdraft accounts listed in exempt set

### Inductive Helpers
- precondition amount <= balance[from]
- Frame isolation on untouched accounts

### Empirical GitHub Evidence

- **TypeScript** (`runtime_guard`, `Apache-2.0`): `balances.length, 0` — [source](https://github.com/tigerbeetle/tigerbeetle/blob/95e8ea13890517c59d61bac3d621cc304bc8582d/src/clients/node/src/conformance_test.ts#L4173)
- **TypeScript** (`runtime_guard`, `Apache-2.0`): `balances.length, 0` — [source](https://github.com/tigerbeetle/tigerbeetle/blob/95e8ea13890517c59d61bac3d621cc304bc8582d/src/clients/node/src/conformance_test.ts#L4127)
- **TypeScript** (`runtime_guard`, `Apache-2.0`): `balances.length, 4` — [source](https://github.com/tigerbeetle/tigerbeetle/blob/95e8ea13890517c59d61bac3d621cc304bc8582d/src/clients/node/src/conformance_test.ts#L3655)

## Pending Holds Within Balance (`ledger.pending_holds_bounded`)

- **Structural Pattern**: [`Bounded`](../patterns/bounded.md)
- **Empirical Predicate Support**: 516
- **Summary**: Reserved pending holds never exceed the account's posted balance.
- **Formal Sketch**: `IsInvariant ts (HoldLedgerInvariant balance reserved)`
- **Verified Lean 4 Symbols**: `InvariantDB.Domains.Ledger.Example.double_entry_hold_bound`, `InvariantDB.Domains.Ledger.HoldLedgerInvariant`

### When to Use (Trigger Signals)
- [ ] `hold`
- [ ] `reserved`
- [ ] `escrow`
- [ ] `pending`
- [ ] `available_balance`
- [ ] `ledger`

### Common Exceptions
- explicit hold release or expiry paths

### Inductive Helpers
- guard amount + hold <= balance on transfer
- guard hold + amount <= balance on hold placement

### Empirical GitHub Evidence

- **Rust** (`runtime_guard`, `Apache-2.0`): `forks.len(), 3` — [source](https://github.com/paradigmxyz/reth/blob/be1e82868e541e41e1ad7f296ad244559c7744dc/crates/ethereum/hardforks/src/hardforks/mod.rs#L299)
- **Rust** (`runtime_guard`, `Apache-2.0`): `forks.len(), 4` — [source](https://github.com/paradigmxyz/reth/blob/be1e82868e541e41e1ad7f296ad244559c7744dc/crates/ethereum/hardforks/src/hardforks/mod.rs#L233)
- **Rust** (`runtime_guard`, `Apache-2.0`): `neighbors.len() <= 1` — [source](https://github.com/FuelLabs/sway/blob/2ce2b31118efa701fb21c1c2e2a4ad9f32ba5e9c/sway-core/src/control_flow_analysis/analyze_return_paths.rs#L99)

