# Porting Notes: `text-utils-rs`

- **Original unit:** `utils/text.py` (`strip_ansi`, `sanitize_display_text`, `strip_unicode_tags`, `strip_tool_metadata_text`)
- **End state:** `replace` (compiled PyO3 extension required by `utils/text.py`)
- **Workspace:** Member of `rust/Cargo.toml`, using `mimalloc` (`MiMalloc`) global allocator

## Design Decisions

1. **Zero-regex UTF-8 byte & scalar scanning:** Replaces Python regex engines (`_ANSI_ESCAPE_RE`, `_CONTROL_CHARS_RE`, `_UNICODE_TAG_SUB_RE`, `_BIDI_CONTROL_RE`) with direct single-pass scans that short-circuit cleanly when candidate escape/control/tag/bidi bytes are absent.
2. **Exact unterminated fallback parity:** Preserves Python regex backtracking when ESC sequences (`\x1b[`, `\x1b]`, `\x1bP/X/^/_`, `\x9b`, `\x9d`) lack terminators: `[`/`]`/`P`/`X`/`^`/`_` and C1 introducers fall through to the single-byte/2-byte introducer strip rather than swallowing trailing text to EOF.
3. **TR51 flag preservation & identity fast path:** Preserves valid `U+1F3F4 [U+E0020..=U+E007E]+ U+E007F` emoji tag sequences while stripping smuggled plane-14 tags and Trojan-Source bidi controls (`U+202A..=U+202E`, `U+2066..=U+2069`). Keeps Python `strip_unicode_tags_deep` recursive traversal and object-identity return (`out == text`) on clean non-ASCII inputs.

## Verification & Benchmarks

- **Diff (`rust-anything diff`):** `976/976` recorded cases exact match (including regex traps, unterminated OSC/DCS/CSI, 8-bit C1, CR/CRLF, TR51 flags, bidi controls).
- **Gate (`rust-anything gate`):** Passed (all 15 checks: `fmt`, `clippy -D warnings`, `cargo test`, `unsafe = 0`, `ported`, `size` 220 lines / `2.9x`, `api`, `behavior` `976/976`).
- **Microbenchmark (`rust-anything bench`, crossing included):** `strip_ansi` `1.5x`, `sanitize_display_text` `1.6x`, `strip_unicode_tags` `1.2x`, `strip_tool_metadata_text` `2.0x` (`1.6x` geomean).
- **Realistic ~2–3 KB payload benchmark (3,000 calls, crossing included):** `strip_ansi` clean `6.99x`, `strip_ansi` dirty `13.90x`, `sanitize_display_text` dirty `12.12x`, `strip_unicode_tags` dirty `9.33x`, `strip_tool_metadata_text` dirty `9.00x`.
