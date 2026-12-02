# Pattern: `RoundTrip`

- **Formal Intuition**: `decode (encode a) = some a`
- **Common Inductive Helpers**: Bijective field serialization + version tags
- **Typical Exceptions**: Lossy normalization or deprecated fields

## Canonical Invariants Using This Pattern

| Invariant ID | Name | Domains | Empirical Support | Lean Symbols |
| --- | --- | --- | ---: | --- |
| `storage.codec_roundtrip_and_wal` | Codec Round-Trip & Append-Only Log Monotonicity | `storage` | 0 | `InvariantDB.Domains.Storage.AppendOnlyLogSpec`, `InvariantDB.Domains.Storage.AppendOnlyLogSpec.length_monotonic`, `InvariantDB.Domains.Storage.CodecSpec`, `InvariantDB.Domains.Storage.Example.frame_codec_roundtrip`, `InvariantDB.Domains.Storage.Example.frame_decode_canonical`, `InvariantDB.Domains.Storage.Example.frame_decode_rejects_malformed`, `InvariantDB.Domains.Storage.Example.frame_encode_injective`, `InvariantDB.Domains.Storage.Example.wal_append_only`, `InvariantDB.Domains.Storage.Example.wal_length_monotonic`, `InvariantDB.Domains.Storage.Example.wal_nonvacuous` |
