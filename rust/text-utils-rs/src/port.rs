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

const MIN_FRAGMENT_LENGTH: usize = 400;
const REPEAT_WINDOW: usize = 60;
const MIN_REPEAT_COUNT: usize = 5;
const MAX_ANCHOR_SAMPLES: usize = 32;
const MAX_ANCHOR_MATCHES: usize = 8;
const BLOCK_LEN: usize = 40;
const BLOCK_STEP: usize = 20;

#[derive(Clone, Default)]
struct FnvBuildHasher;

struct FnvHasher(u64);

impl std::hash::BuildHasher for FnvBuildHasher {
    type Hasher = FnvHasher;
    fn build_hasher(&self) -> Self::Hasher {
        FnvHasher(0xcbf29ce484222325)
    }
}

impl std::hash::Hasher for FnvHasher {
    fn finish(&self) -> u64 {
        self.0
    }

    fn write(&mut self, bytes: &[u8]) {
        for &b in bytes {
            self.0 ^= b as u64;
            self.0 = self.0.wrapping_mul(0x100000001b3);
        }
    }
}

#[inline]
fn is_ascii_ws(b: u8) -> bool {
    matches!(b, b' ' | 0x09..=0x0d | 0x1c..=0x1f)
}

#[inline]
fn trim_ascii_ws(mut s: &[u8]) -> &[u8] {
    while let Some(&first) = s.first() {
        if !is_ascii_ws(first) {
            break;
        }
        s = &s[1..];
    }
    while let Some(&last) = s.last() {
        if !is_ascii_ws(last) {
            break;
        }
        s = &s[..s.len() - 1];
    }
    s
}

#[inline]
fn trim_py_ws(s: &str) -> &str {
    s.trim_matches(|ch: char| ch.is_whitespace() || matches!(ch, '\x1c'..='\x1f'))
}

fn line_repetition_ascii(b: &[u8], half_n: f64) -> bool {
    let mut counts: std::collections::HashMap<&[u8], usize, FnvBuildHasher> =
        std::collections::HashMap::with_hasher(FnvBuildHasher);
    let mut i = 0;
    let len = b.len();
    while i < len {
        let start = i;
        while i < len && !matches!(b[i], b'\n' | b'\r' | 0x0b | 0x0c | 0x1c | 0x1d | 0x1e) {
            i += 1;
        }
        let trimmed = trim_ascii_ws(&b[start..i]);
        if !trimmed.is_empty() {
            let entry = counts.entry(trimmed).or_insert(0);
            *entry += 1;
            if *entry >= MIN_REPEAT_COUNT && (*entry * trimmed.len()) as f64 >= half_n {
                return true;
            }
        }
        if i < len {
            if b[i] == b'\r' && b.get(i + 1) == Some(&b'\n') {
                i += 2;
            } else {
                i += 1;
            }
        }
    }
    false
}

fn line_repetition_unicode(text: &str, half_n: f64) -> bool {
    let mut counts: std::collections::HashMap<&str, (usize, usize), FnvBuildHasher> =
        std::collections::HashMap::with_hasher(FnvBuildHasher);
    let b = text.as_bytes();
    let mut start = 0usize;
    for (idx, ch) in text.char_indices() {
        let sep_len = match ch {
            '\r' if b.get(idx + 1) == Some(&b'\n') => 2,
            '\n' | '\r' | '\x0b' | '\x0c' | '\x1c' | '\x1d' | '\x1e' | '\u{0085}' | '\u{2028}'
            | '\u{2029}' => ch.len_utf8(),
            _ => continue,
        };
        if idx >= start {
            let trimmed = trim_py_ws(&text[start..idx]);
            if !trimmed.is_empty() {
                let entry = counts
                    .entry(trimmed)
                    .or_insert_with(|| (0, trimmed.chars().count()));
                entry.0 += 1;
                if entry.0 >= MIN_REPEAT_COUNT && (entry.0 * entry.1) as f64 >= half_n {
                    return true;
                }
            }
            start = idx + sep_len;
        }
    }
    if start < text.len() {
        let trimmed = trim_py_ws(&text[start..]);
        if !trimmed.is_empty() {
            let entry = counts
                .entry(trimmed)
                .or_insert_with(|| (0, trimmed.chars().count()));
            entry.0 += 1;
            if entry.0 >= MIN_REPEAT_COUNT && (entry.0 * entry.1) as f64 >= half_n {
                return true;
            }
        }
    }
    false
}

fn window_count_ascii(b: &[u8], n: usize, half_n: f64) -> bool {
    let needed = MIN_REPEAT_COUNT.max((half_n / REPEAT_WINDOW as f64).ceil() as usize);
    if needed > 40 && n >= BLOCK_LEN {
        let min_hits = needed.div_ceil(BLOCK_STEP);
        let mut block_counts: std::collections::HashMap<&[u8], usize, FnvBuildHasher> =
            std::collections::HashMap::with_hasher(FnvBuildHasher);
        let mut max_hits = 0usize;
        for j in (0..=n - BLOCK_LEN).step_by(BLOCK_STEP) {
            let entry = block_counts.entry(&b[j..j + BLOCK_LEN]).or_insert(0);
            *entry += 1;
            if *entry > max_hits {
                max_hits = *entry;
            }
        }
        if max_hits < min_hits {
            return false;
        }
    }
    let mut counts: std::collections::HashMap<&[u8], usize, FnvBuildHasher> =
        std::collections::HashMap::with_hasher(FnvBuildHasher);
    for i in 0..=n - REPEAT_WINDOW {
        let key = &b[i..i + REPEAT_WINDOW];
        let entry = counts.entry(key).or_insert(0);
        *entry += 1;
        if *entry >= needed {
            return true;
        }
    }
    false
}

fn window_count_unicode(text: &str, offsets: &[usize], n: usize, half_n: f64) -> bool {
    let needed = MIN_REPEAT_COUNT.max((half_n / REPEAT_WINDOW as f64).ceil() as usize);
    if needed > 40 && n >= BLOCK_LEN {
        let min_hits = needed.div_ceil(BLOCK_STEP);
        let mut block_counts: std::collections::HashMap<&str, usize, FnvBuildHasher> =
            std::collections::HashMap::with_hasher(FnvBuildHasher);
        let mut max_hits = 0usize;
        for j in (0..=n - BLOCK_LEN).step_by(BLOCK_STEP) {
            let key = &text[offsets[j]..offsets[j + BLOCK_LEN]];
            let entry = block_counts.entry(key).or_insert(0);
            *entry += 1;
            if *entry > max_hits {
                max_hits = *entry;
            }
        }
        if max_hits < min_hits {
            return false;
        }
    }
    let mut counts: std::collections::HashMap<&str, usize, FnvBuildHasher> =
        std::collections::HashMap::with_hasher(FnvBuildHasher);
    for i in 0..=n - REPEAT_WINDOW {
        let key = &text[offsets[i]..offsets[i + REPEAT_WINDOW]];
        let entry = counts.entry(key).or_insert(0);
        *entry += 1;
        if *entry >= needed {
            return true;
        }
    }
    false
}

fn find_slice_byte(haystack: &[u8], needle: &[u8], from: usize) -> Option<usize> {
    haystack[from..]
        .windows(needle.len())
        .position(|w| w == needle)
        .map(|pos| from + pos)
}

fn periodic_run_ascii(b: &[u8], n: usize, half_n: f64) -> bool {
    let max_start = n.saturating_sub(REPEAT_WINDOW);
    if max_start < 1 {
        return false;
    }
    let sample_step = 1usize.max((max_start + MAX_ANCHOR_SAMPLES - 2) / (MAX_ANCHOR_SAMPLES - 1));
    let mut sample_starts: Vec<usize> = (0..=max_start).step_by(sample_step).collect();
    if sample_starts.last().copied() != Some(max_start) {
        sample_starts.push(max_start);
    }
    let mut rejected: Vec<(usize, usize, usize)> = Vec::new();
    for start in sample_starts {
        let anchor = &b[start..start + REPEAT_WINDOW];
        let mut search_from = start + 1;
        for _ in 0..MAX_ANCHOR_MATCHES {
            let Some(m) = find_slice_byte(b, anchor, search_from) else {
                break;
            };
            let period = m - start;
            search_from = m + 1;
            if rejected
                .iter()
                .any(|&(lo, hi, p)| lo <= start && start < hi && period.is_multiple_of(p))
            {
                continue;
            }
            let mut left = start;
            while left > 0 && b[left - 1] == b[left - 1 + period] {
                left -= 1;
            }
            let mut right = start + REPEAT_WINDOW;
            while right + period < n && b[right] == b[right + period] {
                right += 1;
            }
            right += period;
            if right - left >= MIN_REPEAT_COUNT * period && (right - left) as f64 >= half_n {
                return true;
            }
            rejected.push((left, right, period));
        }
    }
    false
}

fn periodic_run_unicode(text: &str, offsets: &[usize], n: usize, half_n: f64) -> bool {
    let max_start = n.saturating_sub(REPEAT_WINDOW);
    if max_start < 1 {
        return false;
    }
    let sample_step = 1usize.max((max_start + MAX_ANCHOR_SAMPLES - 2) / (MAX_ANCHOR_SAMPLES - 1));
    let mut sample_starts: Vec<usize> = (0..=max_start).step_by(sample_step).collect();
    if sample_starts.last().copied() != Some(max_start) {
        sample_starts.push(max_start);
    }
    let chars: Vec<char> = text.chars().collect();
    let mut rejected: Vec<(usize, usize, usize)> = Vec::new();
    for start in sample_starts {
        let anchor = &text[offsets[start]..offsets[start + REPEAT_WINDOW]];
        let mut search_char = start + 1;
        for _ in 0..MAX_ANCHOR_MATCHES {
            if search_char >= n {
                break;
            }
            let Some(rel_byte) = text[offsets[search_char]..].find(anchor) else {
                break;
            };
            let match_byte = offsets[search_char] + rel_byte;
            let Ok(m) = offsets[..n].binary_search(&match_byte) else {
                break;
            };
            let period = m - start;
            search_char = m + 1;
            if rejected
                .iter()
                .any(|&(lo, hi, p)| lo <= start && start < hi && period.is_multiple_of(p))
            {
                continue;
            }
            let mut left = start;
            while left > 0 && chars[left - 1] == chars[left - 1 + period] {
                left -= 1;
            }
            let mut right = start + REPEAT_WINDOW;
            while right + period < n && chars[right] == chars[right + period] {
                right += 1;
            }
            right += period;
            if right - left >= MIN_REPEAT_COUNT * period && (right - left) as f64 >= half_n {
                return true;
            }
            rejected.push((left, right, period));
        }
    }
    false
}

/// Exact Rust implementation of `agent.repetition_guard.is_repetition_dominated`.
pub fn is_repetition_dominated(text: &str) -> bool {
    if text.is_ascii() {
        let n = text.len();
        if n < MIN_FRAGMENT_LENGTH {
            return false;
        }
        let b = text.as_bytes();
        let half_n = (n as f64) * 0.5;
        return line_repetition_ascii(b, half_n)
            || window_count_ascii(b, n, half_n)
            || periodic_run_ascii(b, n, half_n);
    }
    let mut offsets: Vec<usize> = text.char_indices().map(|(i, _)| i).collect();
    let n = offsets.len();
    if n < MIN_FRAGMENT_LENGTH {
        return false;
    }
    offsets.push(text.len());
    let half_n = (n as f64) * 0.5;
    line_repetition_unicode(text, half_n)
        || window_count_unicode(text, &offsets, n, half_n)
        || periodic_run_unicode(text, &offsets, n, half_n)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn repetition_dominated_parity_cases() {
        assert!(!is_repetition_dominated(&"a".repeat(399)));
        assert!(is_repetition_dominated(&"a".repeat(600)));
        assert!(is_repetition_dominated(&"ab".repeat(300)));
        let non_rep: String = (0..1600)
            .map(|i| {
                format!(
                    "Line {i:04}: module_alpha_{}.fn_{i}(arg={})\n",
                    i % 97,
                    i * 3
                )
            })
            .collect();
        assert!(!is_repetition_dominated(&non_rep[..65_536]));
        let rep = "The quick brown fox jumps over the lazy dog in module alpha. ".repeat(300);
        assert!(is_repetition_dominated(&rep));
        let unicode_rep = "سلام دنیای کدنویسی مدرن هرمس ایجنت! ".repeat(40);
        assert!(is_repetition_dominated(&unicode_rep));
        let long_unit =
            format!("Header sentence. {} End.\n", "0123456789abcdef".repeat(25)).repeat(7);
        assert!(is_repetition_dominated(&long_unit));
    }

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
