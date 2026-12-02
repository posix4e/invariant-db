# Pattern: `RoundTrip`

- **Formal Intuition**: `decode (encode a) = some a`
- **Common Inductive Helpers**: Bijective field serialization + version tags
- **Typical Exceptions**: Lossy normalization or deprecated fields

## Canonical Invariants Using This Pattern

| Invariant ID | Name | Domains | Empirical Support | Lean Symbols |
| --- | --- | --- | ---: | --- |
| `storage.codec_roundtrip_and_wal` | Codec Round-Trip & Append-Only Log Monotonicity | `storage` | 115 | `InvariantDB.Domains.Storage.CodecSpec`, `InvariantDB.Domains.Storage.Example.frame_codec_roundtrip` |
