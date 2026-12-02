# Domain: Resource Allocation, Inventory & Booking (`allocation`)

- **Primary Lean 4 Module**: `InvariantDB.Domains.Allocation`
- **Canonical Invariants**: 5

## Capacity Bound & Disjoint Interval Bookings (`allocation.capacity_and_disjoint_bookings`)

- **Structural Pattern**: [`DisjointAlloc`](../patterns/disjointalloc.md)
- **Empirical Predicate Support**: 98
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

- **SQL** (`sql_constraint`, `UNKNOWN`): `EXCLUDE USING gist (cage WITH =` — [source](https://github.com/postgres/postgres/blob/ede11da551b673c90332e2352acce5aa0efd7f4d/contrib/btree_gist/sql/not_equal.sql#L30)
- **SQL** (`sql_constraint`, `UNKNOWN`): `EXCLUDE USING gist (a WITH =))` — [source](https://github.com/postgres/postgres/blob/ede11da551b673c90332e2352acce5aa0efd7f4d/contrib/btree_gist/sql/float4.sql#L41)
- **SQL** (`sql_constraint`, `UNKNOWN`): `EXCLUDE USING gist (a WITH =))` — [source](https://github.com/postgres/postgres/blob/ede11da551b673c90332e2352acce5aa0efd7f4d/contrib/btree_gist/sql/float8.sql#L41)

## Inventory Reservation Conservation (`allocation.reservation_conservation`)

- **Structural Pattern**: [`Conserved`](../patterns/conserved.md)
- **Empirical Predicate Support**: 0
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

## Exclusive Resource Ownership (`core.exclusive_ownership`)

- **Structural Pattern**: [`Exclusive`](../patterns/exclusive.md)
- **Empirical Predicate Support**: 29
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

- **Rust** (`runtime_guard`, `Apache-2.0`): `!x.is_locked()` — [source](https://github.com/FuelLabs/sway/blob/2ce2b31118efa701fb21c1c2e2a4ad9f32ba5e9c/forc-util/src/fs_locking.rs#L242)
- **Rust** (`runtime_guard`, `Apache-2.0`): `!x.is_locked()` — [source](https://github.com/FuelLabs/sway/blob/2ce2b31118efa701fb21c1c2e2a4ad9f32ba5e9c/forc-util/src/fs_locking.rs#L199)
- **Rust** (`runtime_guard`, `Apache-2.0`): `!x.is_locked()` — [source](https://github.com/FuelLabs/sway/blob/2ce2b31118efa701fb21c1c2e2a4ad9f32ba5e9c/forc-util/src/fs_locking.rs#L215)

## Non-Negative Account Balances (`ledger.non_negative_balances`)

- **Structural Pattern**: [`NonNegative`](../patterns/nonnegative.md)
- **Empirical Predicate Support**: 31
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

- **Certora** (`formal_spec`, `UNKNOWN`): `invariant alwaysPositive(address a)` — [source](https://github.com/Certora/Examples/blob/6348aa1c33585bf08bdb3b49bdb781f165335095/CVLByExample/Invariant/RequireInvariant/DataInvariant.spec#L12)
- **Certora** (`formal_spec`, `MIT`): `invariant zeroAddressHasNoApprovedOperator(address a)` — [source](https://github.com/OpenZeppelin/openzeppelin-contracts/blob/c00c43cc5acdfaff1c65428f7bf63e0e0c6315cf/fv/specs/ERC721.spec#L244)
- **Certora** (`formal_spec`, `UNKNOWN`): `invariant allowanceOfPoolAlwaysZero(address a)` — [source](https://github.com/Certora/Examples/blob/6348aa1c33585bf08bdb3b49bdb781f165335095/DEFI/ConstantProductPool/certora/spec/ConstantProductPool.spec#L144)

## Pending Holds Within Balance (`ledger.pending_holds_bounded`)

- **Structural Pattern**: [`Bounded`](../patterns/bounded.md)
- **Empirical Predicate Support**: 57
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

- **TypeScript** (`runtime_guard`, `Apache-2.0`): `accounts_2[1].credits_pending, 0n` — [source](https://github.com/tigerbeetle/tigerbeetle/blob/95e8ea13890517c59d61bac3d621cc304bc8582d/src/clients/node/src/conformance_test.ts#L5850)
- **TypeScript** (`runtime_guard`, `Apache-2.0`): `accounts_5[1].credits_pending, 0n` — [source](https://github.com/tigerbeetle/tigerbeetle/blob/95e8ea13890517c59d61bac3d621cc304bc8582d/src/clients/node/src/conformance_test.ts#L5961)
- **TypeScript** (`runtime_guard`, `Apache-2.0`): `accounts_3[0].credits_pending, 0n` — [source](https://github.com/tigerbeetle/tigerbeetle/blob/95e8ea13890517c59d61bac3d621cc304bc8582d/src/clients/node/src/conformance_test.ts#L5885)

