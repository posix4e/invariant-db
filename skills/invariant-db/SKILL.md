---
name: invariant-db
description: Query mined software application invariants and Mathlib-backed Lean 4 templates before designing state transitions, writing guards/constraints, or proving safety properties.
---

# Using `invariant-db`

`invariant-db` pairs an empirical DuckDB database of mined software invariants (from real-world repos across Rust, Solidity, Python, TypeScript, Go, SQL, TLA+, Dafny, Verus, and Lean) with verified Lean 4 + Mathlib specification templates.

## When to Use

Invoke `invariant-db` whenever you are:
- Designing or reviewing state transitions, database schemas, ledgers, auth/RBAC rules, workflows, booking/inventory systems, consensus protocols, or codecs.
- Checking which **edge cases & common exceptions** production systems run into for a pattern.
- Writing **Lean 4** safety proofs and needing reusable **inductive strengthening helpers**.

## CLI Quick Reference

All commands work offline against git-tracked `data/` (`--json` outputs structured JSON):

```bash
# Suggest invariants for code, SQL DDL, or a PR diff
invariant-db query-by-code --file path/to/file.rs --json
invariant-db query-by-code --code "fn transfer(from_balance, amount)" --domain ledger --json

# Browse all canonical invariants & empirical clusters in a domain
invariant-db lookup-domain ledger --json

# Retrieve a Lean 4 template definition and module import
invariant-db get-lean-template ClosedLedgerSpec --json

# Inspect common exceptions to watch out for
invariant-db list-exceptions --domain ledger --json
```

## Stdio MCP Server

Launch `invariant-db mcp` to expose:
- `query_by_code`
- `lookup_domain`
- `get_lean_template`
- `list_exceptions`
