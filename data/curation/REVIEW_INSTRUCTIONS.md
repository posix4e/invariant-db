# Cluster review instructions

This file is the rubric used to produce `cluster_labels.json`. To review a new clustering run:

1. `invariant-db dump-clusters --out clusters.json` writes every cluster with its statistics and
   15 members chosen at random (seeded by the cluster id, so the sample is reproducible).
2. A reviewer applies the rubric below to every cluster and writes one entry per cluster.
3. Every proposed link is then checked a second time against the cluster's *full* member list.
4. `invariant-db apply-cluster-labels data/curation/cluster_labels.json` validates the file and
   applies it; `python -m invariant_miner.quality --data-dir data --check` then requires that every
   cluster has an entry, that stored labels and links equal the file, and that every link rests on
   at least 60% of the reviewed samples.

Cluster ids are derived from the member set, so a label can never apply to a different set of
predicates: when membership changes, the cluster gets a new id and must be reviewed again (a review
may be carried over when at least 85% of the members are unchanged, see `review.carried_over` in the
label file).

Conventions that reviewers settled on, recorded so later reviews stay consistent:

- A value checked against a fixed constant, enum, kind or allowed set is `Bounded`; `Referential` is
  for membership tests, lookups and foreign keys against state.
- SQL `FOREIGN KEY ... REFERENCES ...` constraints are instances of
  `storage.secondary_index_referential` (its referential half: every referencing key exists among
  the referenced primary keys). They say nothing about the cache-coherence half.
- "State of every key other than the targeted one is unchanged" and "component X changes only
  through function f" rules are instances of `core.frame_isolation`.
- "A privileged action succeeds only if the caller holds the owner/admin role" rules are instances
  of `auth.no_privilege_escalation`.
- When a cluster has fewer than 15 distinct expressions, all of them are reviewed and the bar is 60%
  of those.

---

## Rubric

You are reviewing clusters of predicates mined from open-source repositories (assertions, early-exit
guards written as `if cond <exit>`, specification clauses, SQL constraints). Each cluster in your batch
file comes with its size, the languages/repos it draws from, the most frequent name tokens, and
**15 members chosen at random** (`samples`). For repositories whose license is not permissive the
sample is an identifier-abstracted shape such as `not (v1 > v2.v3)`; judge those by shape and by
`top_vars`.

A guard written `if cond { return err }` / `if (cond) throw` / `if cond: raise` / `if (cond) revert`
states the invariant `not cond`.

For every cluster write one entry. Decide three things, strictly from the samples in front of you:

## 1. Is it noise?
Set `"is_noise": true` when the cluster has **no coherent theme**: a grab-bag held together only by a
generic token (`id`, `len`, `error`, `name`, `type`, `ok`), or miscellaneous argument/format checks with
nothing in common. A cluster is NOT noise merely because it is unglamorous: "collection index within
length", "config value in allowed range", "parser token is expected kind" are coherent themes.
Rule of thumb: if you cannot write a one-sentence summary that is true of at least two thirds of the
samples, it is noise.

## 2. Label, summary, structural hint, domains (non-noise clusters)
- `label`: at most 90 characters, plain and specific to what the samples say. No words like
  "invariants" unless the samples really are stated invariants. Do not name a concept the samples do
  not show.
- `summary`: one or two sentences, true of most samples.
- `structural_hint`: exactly one of
  `Conserved` (a quantity/sum is equal before and after, or two totals are equal),
  `NonNegative` (a value stays >= 0 / a debit does not exceed a balance),
  `Bounded` (a value stays within a lower/upper bound, a size limit, a range),
  `Frame` (only the intended part of state changes; everything else is unchanged),
  `Monotonic` (a value only moves one way: counters, epochs, versions, timestamps, log length),
  `Exclusive` (at most one holder/owner/leader; uniqueness; mutual exclusion),
  `Idempotent` (repeating an operation has no further effect; duplicate detection),
  `Referential` (something referred to must exist / membership / subset / foreign key / lookup validity),
  `DisjointAlloc` (allocations or intervals of different owners do not overlap),
  `RoundTrip` (decode(encode(x)) == x; serialization consistency).
  Pick the one most samples fit. Equality/consistency checks between two fields that fit nothing else
  go under `Referential` only if one side is a lookup/reference; otherwise prefer `Bounded` for
  comparisons and `Conserved` for equalities of totals. If no pattern fits most samples, reconsider
  whether the cluster is noise.
- `domain_hints`: 1 to 3 of: `ledger`, `auth`, `workflow`, `allocation`, `consensus`, `storage`,
  `formal`, `compiler`, `networking`, `security`, `general`.

## 3. Link to a canonical invariant (rarely)
`canonical_reference.json` lists 20 canonical invariants. Set `canonical_invariant_id` only when the
samples **directly state that invariant's property**, not when they merely share vocabulary:
- at least 9 of the 15 samples (60%) must each, on its own, be an instance of the invariant;
- a test-fixture value check, a null/format check, or a generic comparison that happens to mention
  `balance`, `epoch`, `owner`, `capacity` is NOT an instance;
- when in doubt, leave `canonical_invariant_id` null. An unlinked, accurately labelled cluster is a good
  outcome. A wrong link is the failure this review exists to prevent.
If you link, `rationale` must say what the samples have in common that makes them instances and quote
three of them briefly. Record `supporting_samples`: how many of the 15 you counted as instances.

## Entry format
One object per cluster with the keys `cluster_id`, `is_noise` (bool), `label`, `summary`,
`structural_hint` (null when noise), `domain_hints` (array; `["noise"]` when noise),
`canonical_invariant_id` (string or null), `rationale` (required when linked, otherwise a short note
on why not linked or why noise), `supporting_samples` (how many reviewed samples are instances of
the linked invariant; 0 when not linked) and `reviewed_samples` (the number of samples reviewed).
