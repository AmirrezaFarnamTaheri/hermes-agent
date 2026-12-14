//! The Rust port of `utils/text.py`.

#![forbid(unsafe_code)]

use mimalloc::MiMalloc;

#[global_allocator]
static GLOBAL: MiMalloc = MiMalloc;

/// Return matched byte count at `rest` start for `[\x30-\x3f]*[\x20-\x2f]*[\x40-\x7e]`.
fn match_csi_tail(rest: &[u8]) -> Option<usize> {
    let i = rest
        .iter()
        .take_while(|&&b| (0x30..=0x3f).contains(&b))
        .count();
    let j = i + rest[i..]
        .iter()
        .take_while(|&&b| (0x20..=0x2f).contains(&b))
        .count();
    rest.get(j)
        .filter(|&&b| (0x40..=0x7e).contains(&b))
        .map(|_| j + 1)
}

/// Find end byte offset (inclusive) of earliest `delim1` (optional) or 2-byte `delim2`.
fn find_delim(rest: &[u8], bel: bool, delim2: [u8; 2]) -> Option<usize> {
    for i in 0..rest.len() {
        if bel && rest[i] == 0x07 {
            return Some(i + 1);
        }
        if i + 1 < rest.len() && rest[i] == delim2[0] && rest[i + 1] == delim2[1] {
            return Some(i + 2);
        }
    }
    None
}

#[derive(Default)]
struct UnterminatedFlags {
    osc: bool,
    st: bool,
    c1_osc: bool,
}

/// Match `_ANSI_ESCAPE_RE` at byte `i` of UTF-8 `b`, returning consumed bytes.
fn match_ansi_at(b: &[u8], i: usize, flags: &mut UnterminatedFlags) -> Option<usize> {
    if b[i] == 0x1b {
        let next = *b.get(i + 1)?;
        return match next {
            b'[' => Some(match_csi_tail(&b[i + 2..]).map_or(2, |n| 2 + n)),
            b']' => {
                if flags.osc {
                    return Some(2);
                }
                Some(find_delim(&b[i + 2..], true, *b"\x1b\\").map_or_else(
                    || {
                        flags.osc = true;
                        2
                    },
                    |n| 2 + n,
                ))
            }
            b'P' | b'X' | b'^' | b'_' => {
                if flags.st {
                    return Some(2);
                }
                Some(find_delim(&b[i + 2..], false, *b"\x1b\\").map_or_else(
                    || {
                        flags.st = true;
                        2
                    },
                    |n| 2 + n,
                ))
            }
            0x20..=0x2f => {
                let n = b[i + 2..]
                    .iter()
                    .take_while(|&&c| (0x20..=0x2f).contains(&c))
                    .count();
                b.get(i + 2 + n)
                    .filter(|&&c| (0x30..=0x7e).contains(&c))
                    .map(|_| 3 + n)
            }
            0x30..=0x7e => Some(2),
            _ => None,
        };
    }
    if b[i] == 0xc2 && b.get(i + 1).is_some_and(|c| (0x80..=0x9f).contains(c)) {
        return match b[i + 1] {
            0x9b => Some(match_csi_tail(&b[i + 2..]).map_or(2, |n| 2 + n)),
            0x9d => {
                if flags.c1_osc {
                    return Some(2);
                }
                Some(find_delim(&b[i + 2..], true, [0xc2, 0x9c]).map_or_else(
                    || {
                        flags.c1_osc = true;
                        2
                    },
                    |n| 2 + n,
                ))
            }
            _ => Some(2),
        };
    }
    None
}

/// Remove ECMA-48 ANSI escape sequences while preserving text (`utils/text.py:strip_ansi`).
pub fn strip_ansi(text: String) -> Result<String, String> {
    let b = text.as_bytes();
    if b.is_empty()
        || (!b.contains(&0x1b)
            && !b
                .windows(2)
                .any(|w| w[0] == 0xc2 && (0x80..=0x9f).contains(&w[1])))
    {
        return Ok(text);
    }
    let mut out = Vec::with_capacity(b.len());
    let (mut pos, mut i) = (0usize, 0usize);
    let mut flags = UnterminatedFlags::default();
    while i < b.len() {
        if (b[i] == 0x1b || b[i] == 0xc2)
            && let Some(n) = match_ansi_at(b, i, &mut flags)
        {
            out.extend_from_slice(&b[pos..i]);
            i += n;
            pos = i;
            continue;
        }
        i += 1;
    }
    if pos == 0 {
        return Ok(text);
    }
    out.extend_from_slice(&b[pos..]);
    String::from_utf8(out).map_err(|e| format!("UnicodeError: {e}"))
}

#[inline]
const fn is_disallowed_control(byte: u8) -> bool {
    matches!(byte, 0x00..=0x08 | 0x0b | 0x0c | 0x0e..=0x1f | 0x7f)
}

/// Strip ANSI escape sequences and bare control characters (`utils/text.py:sanitize_display_text`).
pub fn sanitize_display_text(text: String) -> Result<String, String> {
    let b = text.as_bytes();
    let has_ctrl = b
        .iter()
        .any(|&c| c <= 0x08 || (0x0b..=0x1f).contains(&c) || c == 0x7f)
        || b.windows(2)
            .any(|w| w[0] == 0xc2 && (0x80..=0x9f).contains(&w[1]));
    if b.is_empty() || !has_ctrl {
        return Ok(text);
    }
    let stripped = strip_ansi(text)?;
    let sb = stripped.as_bytes();
    if !sb.iter().any(|&c| c == b'\r' || is_disallowed_control(c)) {
        return Ok(stripped);
    }
    let mut out = Vec::with_capacity(sb.len());
    let mut i = 0;
    while i < sb.len() {
        let c = sb[i];
        if c == b'\r' {
            if sb.get(i + 1) == Some(&b'\n') {
                i += 1;
            }
            out.push(b'\n');
        } else if !is_disallowed_control(c) {
            out.push(c);
        }
        i += 1;
    }
    String::from_utf8(out).map_err(|e| format!("UnicodeError: {e}"))
}

/// Remove invisible plane-14 Unicode TAG characters while keeping valid TR51 emoji flag tag sequences.
pub fn strip_unicode_tags(text: String) -> Result<String, String> {
    let b = text.as_bytes();
    let has_tag = !text.is_ascii()
        && b.windows(3)
            .any(|w| w[0] == 0xf3 && w[1] == 0xa0 && (w[2] == 0x80 || w[2] == 0x81));
    if text.is_empty() || !has_tag {
        return Ok(text);
    }
    let mut out = String::with_capacity(text.len());
    let mut i = 0usize;
    while i < b.len() {
        let ch = text[i..]
            .chars()
            .next()
            .ok_or_else(|| "UnicodeError: invalid utf-8".to_string())?;
        if ch == '\u{1f3f4}' {
            let after = i + ch.len_utf8();
            let mut end = after;
            let mut specs = 0usize;
            let mut terminated = false;
            for next_ch in text[after..].chars() {
                if matches!(next_ch, '\u{e0020}'..='\u{e007e}') {
                    specs += 1;
                    end += next_ch.len_utf8();
                } else {
                    if specs > 0 && next_ch == '\u{e007f}' {
                        end += next_ch.len_utf8();
                        terminated = true;
                    }
                    break;
                }
            }
            if terminated {
                out.push_str(&text[i..end]);
                i = end;
                continue;
            }
        }
        if !matches!(ch, '\u{e0000}'..='\u{e007f}') {
            out.push(ch);
        }
        i += ch.len_utf8();
    }
    Ok(out)
}

/// Remove plane-14 Unicode tags plus bidi embedding/override/isolate controls (`utils/text.py:strip_tool_metadata_text`).
pub fn strip_tool_metadata_text(text: String) -> Result<String, String> {
    if text.is_empty() || text.is_ascii() {
        return Ok(text);
    }
    let after = strip_unicode_tags(text)?;
    let has_bidi = after.as_bytes().windows(3).any(|w| {
        w[0] == 0xe2
            && ((w[1] == 0x80 && (0xaa..=0xae).contains(&w[2]))
                || (w[1] == 0x81 && (0xa6..=0xa9).contains(&w[2])))
    });
    if !has_bidi {
        return Ok(after);
    }
    Ok(after
        .chars()
        .filter(|&ch| !matches!(ch, '\u{202a}'..='\u{202e}' | '\u{2066}'..='\u{2069}'))
        .collect())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ansi_display_and_tags() {
        assert_eq!(strip_ansi("plain".into()).unwrap(), "plain");
        assert_eq!(
            strip_ansi("\x1b[32mhi\x1b[0m\x1b]0;t\x07\x1b[12\x1b]\x1bP\x1b \x1b".into()).unwrap(),
            "hi12\x1b \x1b"
        );
        assert_eq!(
            strip_ansi("\u{009b}31mr\u{009b}\u{009d}o\u{009c}k\u{009d}u".into()).unwrap(),
            "rku"
        );
        assert_eq!(
            sanitize_display_text("\x1b[31mhi\x1b[0m\r\nnext\r\x00\x07\t\n".into()).unwrap(),
            "hi\nnext\n\t\n"
        );
        let scot = "\u{1f3f4}\u{e0067}\u{e0062}\u{e0073}\u{e0063}\u{e0074}\u{e007f}";
        let inp = format!("a{scot}\u{e0041}\u{202e}b\u{200d}c");
        assert_eq!(
            strip_unicode_tags(inp.clone()).unwrap(),
            format!("a{scot}\u{202e}b\u{200d}c")
        );
        assert_eq!(
            strip_tool_metadata_text(inp).unwrap(),
            format!("a{scot}b\u{200d}c")
        );
        assert_eq!(
            strip_unicode_tags("\u{1f3f4}\u{e0067}\u{e0062}".into()).unwrap(),
            "\u{1f3f4}"
        );
    }

    #[test]
    fn unterminated_sequences_stay_linear() {
        let osc = "\x1b]".repeat(20_000);
        assert_eq!(strip_ansi(osc).unwrap(), "");
        let dcs = "\x1bP".repeat(20_000);
        assert_eq!(strip_ansi(dcs).unwrap(), "");
        let c1 = "\u{009d}".repeat(20_000);
        assert_eq!(strip_ansi(c1).unwrap(), "");
    }
}
