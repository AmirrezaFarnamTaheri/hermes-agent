# Porting Notes: `redact-control-split-rs`

- **Original unit:** `agent/redact_control_split.py` (`strip_shadow` / `_strip_shadow`)
- **End state:** `replace` (compiled PyO3 extension required by `agent/redact_control_split.py`)
- **Workspace:** Member of `rust/Cargo.toml`, using `mimalloc` (`MiMalloc`) global allocator

## Design Decisions

1. **Unicode scalar vs UTF-8 byte indexing:** Python `str` slices and `noise` / `orig_idx` use Unicode code-point indices, while Rust strings are UTF-8. Notably `U+009B` (`\x9b` 8-bit CSI introducer) and zero-width characters (`\u200b..\u200f`, `\u2028..\u202f`, `\u2060`, `\ufeff`) are multi-byte in UTF-8, and `\x1b[NO]` takes any single non-control Unicode scalar (`[^\x00-\x1f\x7f]`).
2. **ASCII fast path + scalar-indexed slow path:** When `text.is_ascii()` holds (1 byte == 1 code point), scanning operates directly on `&[u8]` without UTF-8 decoding. Non-ASCII input tracks separate UTF-8 byte and Unicode scalar offsets so `noise.len() == text.chars().count()` and every `orig_idx` entry matches Python `len(text)` code-point indexing.
3. **Callback exports kept in Python:** `mask_control_split_tokens` and `mask_prefix_matches` accept Python regex objects and callback functions (`mask_fn`, `skip`) and remain in `agent/redact_control_split.py`, calling the compiled `strip_shadow` extension.
4. **Known type constraint:** PyO3 `String` rejects unpaired lone surrogates (`TypeError`), consistent with Python `rust-anything` UTF-8 string contracts.

## Verification & Benchmarks

- **Diff (`rust-anything diff`):** `232/232` recorded cases exact match (including Unicode traps, orphan `\x1b`/`\x9b`, SS2/SS3, CSI, nF, cursor escapes, zero-width chars).
- **Gate (`rust-anything gate`):** Passed (`fmt`, `clippy -D warnings`, `cargo test`, `unsafe = 0`, `Cargo.lock`, `cargo-audit`, size `1.4x`, `232/232` behavior).
- **Short-string microbenchmark (`rust-anything bench`, crossing included):** `665 ns/call` vs `1,518 ns/call` optimized native Python (`2.3x` faster) and ~`5,700 ns/call` pre-optimization Python.
- **Realistic ~1.2 KB log benchmark (600 calls, crossing included):** `33.62 ms` (Rust PyO3) vs `200.98 ms` (optimized native Python) (`5.98x` faster).
