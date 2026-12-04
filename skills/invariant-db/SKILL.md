---
name: invariant-db
description: Look up catalogued software invariants (ledgers, accounting, auth, workflows, allocation, consensus, storage, discovered, rate_limiting, replay_security, pricing_slippage), their common exceptions and matching Lean 4 templates before designing state transitions, writing guards or constraints, or proving safety properties.
---

# Using `invariant-db`

`invariant-db` is an offline catalog of software invariants. Tier 1 is a small set of
curated canonical invariants, each with trigger signals, common exceptions, inductive
helpers and Lean 4 + Mathlib bindings. Tier 2 is a set of unmapped clusters of predicates
mined from open-source repositories; they are evidence, not reviewed invariants. Run
`invariant-db lookup-domain <domain>` to see what a domain contains.

## When to Use

- Designing or reviewing state transitions, schemas, ledgers, auth/RBAC rules, workflows,
  booking/inventory systems, consensus protocols, or codecs.
- Checking which edge cases and common exceptions apply to an invariant.
- Writing Lean 4 safety proofs and looking for reusable definitions and helper lemmas.

## What the ranker can and cannot do

`query-by-code` is a lexical ranker: it splits identifiers (`fromBalance`, `tenant_id`),
applies a small synonym lexicon and scores cards with BM25. It does not embed the query,
does not parse the code, and does not use a language model. Consequences:

- It works when your snippet names things recognisably (`balance`, `funds`, `nonce`,
  `quorum`, `lease`). It cannot recognise an invariant from structure alone.
- Pass a focused snippet (a function, a DDL statement, a spec fragment). BM25 evidence is
  normalized for query length (`_length_scale`, `QUERY_SIZE_REFERENCE = 8.0`), so a long
  unrelated file does not look confident; the cost is that a few relevant lines inside a
  long file usually do not look confident either.
- Measured accuracy, including on queries that avoid the cards' vocabulary and on code where
  nothing applies, is in `benchmarks/RESULTS.md` (with Method-2 CVE blind evaluation under
  `benchmarks/cve_corpus/`). Read it before relying on a top hit.

## CLI

Every command prints one JSON document on stdout and works offline against the git-tracked
`data/`. Errors are a JSON object `{"error": {"code", "message"}}` on stderr with a non-zero
exit code (2 for usage or input errors). `--json` is accepted and ignored.

```bash
# Suggest invariants: give the snippet with exactly one of --code, --file, or - (stdin)
invariant-db query-by-code --code "fn transfer(from_balance: u64, amount: u64)"
invariant-db query-by-code --file path/to/snippet.rs --domain ledger --limit 5
git diff -U0 | invariant-db query-by-code -

# Everything recorded for a domain; an unknown domain returns found=false + known_domains
invariant-db lookup-domain ledger

# Lean 4 declarations bound to an invariant id, a Lean symbol, or Module.Symbol;
# no match returns found=false + suggestions
invariant-db get-lean-template ledger.conserved_total_supply

# Common exceptions recorded for canonical invariants (a JSON array)
invariant-db list-exceptions --domain ledger --pattern Conserved
```

`query-by-code` options: `--domain <slug>`, `--pattern <StructuralPattern>`,
`--limit <n>` (n >= 1, default 8), `--no-clusters` (canonical invariants only). With no
snippet source it fails immediately; it never waits on stdin unless `-` is given.

Global options go before the subcommand: `--db <file.duckdb>` (must exist; default is an
in-memory rebuild from `--data-dir`), `--data-dir`, `--lean-dir`, `--embeddings-dir`.

### Reading `query-by-code` output

```json
{
  "signals": {"tokens": ["transfer", "balance", "amount"], "domain_hints": ["ledger"]},
  "results": [
    {"tier": "canonical", "id": "ledger.non_negative_balances", "score": 0.6, "confident": true,
     "matched_terms": ["transfer", "balance", "amount"], "common_exceptions": ["..."],
     "inductive_helpers": ["..."], "lean_symbols": ["..."]}
  ],
  "no_confident_match": false,
  "confidence_threshold": 0.5
}
```

(Values above are illustrative.)

- `score` is in [0, 1) and means the same on every query, short or long: it is a fixed
  function of the length-normalized BM25 evidence (`_length_scale`) and the size of the
  query, not a rank within this result list.
- `confident` is true for a `canonical` hit when `score >= confidence_threshold` (`0.5`). An
  `empirical_cluster` hit needs `score >= 0.59` (`CLUSTER_CONFIDENCE_THRESHOLD`; see
  `benchmarks/RESULTS.md`): there are many more clusters than canonical invariants, so one
  of them matches unrelated code by accident more often. Read the flag rather than comparing
  scores yourself, and do not read it off the position: a cluster that is not confident can
  be listed above a canonical hit that is. `matched_terms` shows the evidence: literal
  tokens, then `token~concept` for synonym matches.
- `no_confident_match: true` means no listed hit is confident. The listed hits are then
  weak leads; treat the answer as "no invariant suggested" unless a lead clearly fits.
- An unrelated or empty snippet returns an empty `results` list or an error, not filler.
- `tier` is `canonical` (curated, has Lean bindings) or `empirical_cluster` (LLM-reviewed cluster, informal evidence, not formalized).

A confident hit is a candidate to check, not a verdict: confirm that the invariant's
summary and exceptions describe your code before acting on it.

## MCP server

`invariant-db mcp` serves JSON-RPC 2.0 over stdio (one message per line). Tools and their
arguments:

| Tool | Arguments |
| --- | --- |
| `query_by_code` | `code` (string, required), `domain` (string), `structural_pattern` (string), `limit` (integer 1-50, default 8), `include_clusters` (boolean, default true) |
| `lookup_domain` | `domain` (string, required) |
| `get_lean_template` | `target` (string, required) |
| `list_exceptions` | `domain` (string), `structural_pattern` (string) |

The structural-pattern filter is called `structural_pattern` in MCP and `--pattern` in the
CLI. Each tool returns the same JSON as the corresponding CLI command, as text content.
Arguments that do not match the schema, and failures inside a tool, come back as a result
with `isError: true` and a message; the server keeps running.
