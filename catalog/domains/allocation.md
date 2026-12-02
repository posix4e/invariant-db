# Domain: Resource Allocation, Inventory & Booking (`allocation`)

- **Primary Lean 4 Module**: `InvariantDB.Domains.Allocation`
- **Canonical Invariants**: 5

## Capacity Bound & Disjoint Interval Bookings (`allocation.capacity_and_disjoint_bookings`)

- **Structural Pattern**: [`DisjointAlloc`](../patterns/disjointalloc.md)
- **Empirical Predicate Support**: 0
- **Summary**: Allocated slot counts stay within the capacity quota and distinct owners hold pairwise disjoint slot intervals.
- **Formal Sketch**: `∀ cap, IsInvariant (Example.bookingSystem cap).toTransitionSystem (CapacityBound Example.bookingAlloc (fun _ => cap)) ∧ IsInvariant (Example.bookingSystem cap).toTransitionSystem (DisjointBookings Example.bookingSlots)`
- **Verified Lean 4 Symbols**: `InvariantDB.Domains.Allocation.CapacityBound`, `InvariantDB.Domains.Allocation.DisjointBookings`, `InvariantDB.Domains.Allocation.Example.booking_capacity`, `InvariantDB.Domains.Allocation.Example.booking_disjoint`, `InvariantDB.Domains.Allocation.Example.booking_nonvacuous`, `InvariantDB.Domains.Allocation.Example.booking_rejects_overlap_and_overflow`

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

## Inventory Reservation Conservation (`allocation.reservation_conservation`)

- **Structural Pattern**: [`Conserved`](../patterns/conserved.md)
- **Empirical Predicate Support**: 0
- **Summary**: Inventory buckets satisfy available + reserved + consumed = total across reservations, releases, and consumption.
- **Formal Sketch**: `∀ cap, IsInvariant (Example.inventorySystem cap).toTransitionSystem (ReservationConservation (fun s => s.available) (fun s => s.reserved) (fun s => s.consumed) (fun s => s.total))`
- **Verified Lean 4 Symbols**: `InvariantDB.Domains.Allocation.Example.inventory_conservation`, `InvariantDB.Domains.Allocation.Example.inventory_nonvacuous`, `InvariantDB.Domains.Allocation.ReservationConservation`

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

## Non-Negative Account Balances (`ledger.non_negative_balances`)

- **Structural Pattern**: [`NonNegative`](../patterns/nonnegative.md)
- **Empirical Predicate Support**: 0
- **Summary**: All non-exempt accounts maintain non-negative balances across transitions.
- **Formal Sketch**: `IsInvariant Example.signedLedger (NonNegative {Example.treasury} (fun s k => s k))`
- **Verified Lean 4 Symbols**: `InvariantDB.Core.Patterns.NonNegative`, `InvariantDB.Core.Patterns.NonNegative.isInductive_of_frame`, `InvariantDB.Domains.Ledger.Example.fee_ledger_nonneg`, `InvariantDB.Domains.Ledger.Example.mint_ledger_nonneg`, `InvariantDB.Domains.Ledger.Example.signed_ledger_nonneg`, `InvariantDB.Domains.Ledger.Example.signed_ledger_nonvacuous`, `InvariantDB.Domains.Ledger.Example.signed_ledger_rejects_overdraft`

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

## Pending Holds Within Balance (`ledger.pending_holds_bounded`)

- **Structural Pattern**: [`Bounded`](../patterns/bounded.md)
- **Empirical Predicate Support**: 0
- **Summary**: Reserved pending holds never exceed the account's posted balance.
- **Formal Sketch**: `∀ a b, IsInvariant (Example.doubleEntrySystem a b).toTransitionSystem (HoldLedgerInvariant (fun s k => Example.ledgerBalances s k) Example.ledgerHeld)`
- **Verified Lean 4 Symbols**: `InvariantDB.Domains.Ledger.Example.double_entry_hold_bound`, `InvariantDB.Domains.Ledger.Example.double_entry_hold_invariant`, `InvariantDB.Domains.Ledger.Example.double_entry_rejects_overdraft`, `InvariantDB.Domains.Ledger.HoldLedgerInvariant`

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

