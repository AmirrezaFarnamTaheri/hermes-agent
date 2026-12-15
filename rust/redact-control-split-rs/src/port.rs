//! The Rust port of `redact_control_split.py`.

#![forbid(unsafe_code)]

use mimalloc::MiMalloc;

#[global_allocator]
static GLOBAL: MiMalloc = MiMalloc;

const fn is_control_or_zero_width(ch: char) -> bool {
    matches!(
        ch,
        '\x00'..='\x1f'
            | '\x7f'
            | '\u{200b}'..='\u{200f}'
            | '\u{2028}'..='\u{202f}'
            | '\u{2060}'
            | '\u{feff}'
    )
}

/// Match `(?:\x1b\[|\x9b)[\x30-\x3f]*[\x20-\x2f]*[\x40-\x7e]` starting AFTER `\x1b[` or `\x9b`.
/// Returns number of bytes consumed after the introducer (equals code points because all matched
/// bytes are ASCII `0x20..=0x7e`), or `None` if incomplete.
fn match_csi_tail(rest: &[u8]) -> Option<usize> {
    let mut i = 0;
    while i < rest.len() && (0x30..=0x3f).contains(&rest[i]) {
        i += 1;
    }
    while i < rest.len() && (0x20..=0x2f).contains(&rest[i]) {
        i += 1;
    }
    if i < rest.len() && (0x40..=0x7e).contains(&rest[i]) {
        Some(i + 1)
    } else {
        None
    }
}

/// Match `_CSI_SEQ_RE` at the start of `rest_str`.
/// Returns `(bytes_consumed, code_points_consumed)` if matched.
fn match_escape_seq(rest_str: &str) -> Option<(usize, usize)> {
    let b = rest_str.as_bytes();
    if b.is_empty() {
        return None;
    }
    if b[0] == 0x1b {
        if b.len() < 2 {
            return None;
        }
        match b[1] {
            b'[' => {
                let tail = match_csi_tail(&b[2..])?;
                Some((2 + tail, 2 + tail))
            }
            0x20..=0x2f => {
                let mut i = 2;
                while i < b.len() && (0x20..=0x2f).contains(&b[i]) {
                    i += 1;
                }
                if i < b.len() && (0x30..=0x7e).contains(&b[i]) {
                    Some((i + 1, i + 1))
                } else {
                    None
                }
            }
            b'N' | b'O' => {
                let next_ch = rest_str[2..].chars().next()?;
                if matches!(next_ch, '\x00'..='\x1f' | '\x7f') {
                    None
                } else {
                    Some((2 + next_ch.len_utf8(), 3))
                }
            }
            b'7' | b'8' | b'=' | b'>' | b'M' => Some((2, 2)),
            _ => None,
        }
    } else if rest_str.starts_with('\u{009b}') {
        let intro_len = '\u{009b}'.len_utf8();
        let tail = match_csi_tail(&b[intro_len..])?;
        Some((intro_len + tail, 1 + tail))
    } else {
        None
    }
}

/// Zero-allocation single-pass multi-pattern byte dispatcher using a 256-bit first-byte filter.
#[derive(Clone, Debug)]
pub struct ByteDispatchMatcher {
    first_byte_bits: [u64; 4],
    buckets: Vec<Vec<Vec<u8>>>,
    min_len: usize,
    has_empty: bool,
    ascii_case_insensitive: bool,
}

impl ByteDispatchMatcher {
    pub fn new<I, S>(patterns: I, ascii_case_insensitive: bool) -> Self
    where
        I: IntoIterator<Item = S>,
        S: AsRef<str>,
    {
        let mut first_byte_bits = [0u64; 4];
        let mut buckets: Vec<Vec<Vec<u8>>> = vec![Vec::new(); 256];
        let mut has_empty = false;
        let mut min_len = usize::MAX;

        for raw in patterns {
            let s = raw.as_ref();
            if s.is_empty() {
                has_empty = true;
                min_len = 0;
                continue;
            }
            let bytes: Vec<u8> = if ascii_case_insensitive {
                s.bytes().map(|b| b.to_ascii_lowercase()).collect()
            } else {
                s.as_bytes().to_vec()
            };
            let first = bytes[0];
            if !buckets[first as usize]
                .iter()
                .any(|existing| existing == &bytes)
            {
                min_len = min_len.min(bytes.len());
                first_byte_bits[(first >> 6) as usize] |= 1u64 << (first & 63);
                buckets[first as usize].push(bytes);
            }
        }

        if min_len == usize::MAX {
            min_len = 0;
        }

        Self {
            first_byte_bits,
            buckets,
            min_len,
            has_empty,
            ascii_case_insensitive,
        }
    }

    pub fn matches(&self, text: &str) -> bool {
        if self.has_empty {
            return true;
        }
        let hay = text.as_bytes();
        let n = hay.len();
        if n < self.min_len || self.min_len == 0 {
            return false;
        }
        let limit = n - self.min_len + 1;
        if self.ascii_case_insensitive {
            for (i, &raw_b) in hay[..limit].iter().enumerate() {
                let b = raw_b.to_ascii_lowercase();
                if (self.first_byte_bits[(b >> 6) as usize] & (1u64 << (b & 63))) == 0 {
                    continue;
                }
                for pat in &self.buckets[b as usize] {
                    let end = i + pat.len();
                    if end <= n && hay[i..end].eq_ignore_ascii_case(pat) {
                        return true;
                    }
                }
            }
        } else {
            for (i, &b) in hay[..limit].iter().enumerate() {
                if (self.first_byte_bits[(b >> 6) as usize] & (1u64 << (b & 63))) == 0 {
                    continue;
                }
                for pat in &self.buckets[b as usize] {
                    let end = i + pat.len();
                    if end <= n && &hay[i..end] == pat.as_slice() {
                        return true;
                    }
                }
            }
        }
        false
    }
}

/// Port of `strip_shadow` (`agent/redact_control_split.py`).
/// Returns `(shadow, noise_bytes, orig_idx)` matching Python `str` Unicode code-point indexing.
pub fn strip_shadow(text: String) -> Result<(String, Vec<u8>, Vec<i64>), String> {
    if text.is_ascii() {
        let bytes = text.as_bytes();
        let n = bytes.len();
        let mut noise = vec![0u8; n];
        let mut shadow = Vec::with_capacity(n);
        let mut orig_idx = Vec::with_capacity(n);
        let mut i = 0usize;
        while i < n {
            let b = bytes[i];
            if b == 0x1b {
                if let Some((consumed, _)) = match_escape_seq(&text[i..]) {
                    noise[i..i + consumed].fill(1);
                    i += consumed;
                    continue;
                }
                noise[i] = 1;
                i += 1;
                continue;
            }
            if b < 0x20 || b == 0x7f {
                noise[i] = 1;
                i += 1;
            } else {
                shadow.push(b);
                orig_idx.push(i as i64);
                i += 1;
            }
        }
        // SAFETY CHECK avoided via from_utf8 on guaranteed ASCII bytes; all pushed bytes < 0x80.
        let shadow_str = String::from_utf8(shadow)
            .map_err(|e| format!("ValueError: utf8 invariant violated: {e}"))?;
        return Ok((shadow_str, noise, orig_idx));
    }

    let n_chars = text.chars().count();
    let mut shadow = String::with_capacity(text.len());
    let mut noise = Vec::with_capacity(n_chars);
    let mut orig_idx = Vec::with_capacity(n_chars);
    let mut byte_pos = 0usize;
    let mut cp_pos = 0usize;
    let len = text.len();

    while byte_pos < len {
        let rest = &text[byte_pos..];
        let ch = match rest.chars().next() {
            Some(c) => c,
            None => break,
        };
        if (ch == '\x1b' || ch == '\u{009b}')
            && let Some((consumed_bytes, consumed_cps)) = match_escape_seq(rest)
        {
            noise.resize(noise.len() + consumed_cps, 1);
            byte_pos += consumed_bytes;
            cp_pos += consumed_cps;
            continue;
        }
        if is_control_or_zero_width(ch) {
            noise.push(1);
        } else {
            noise.push(0);
            shadow.push(ch);
            orig_idx.push(cp_pos as i64);
        }
        byte_pos += ch.len_utf8();
        cp_pos += 1;
    }

    Ok((shadow, noise, orig_idx))
}

#[cfg(test)]
mod tests {
    use super::{ByteDispatchMatcher, strip_shadow};

    #[test]
    fn clean_ascii() {
        let (s, noise, idx) = strip_shadow("abc".to_string()).expect("strip clean ascii");
        assert_eq!(s, "abc");
        assert_eq!(noise, vec![0, 0, 0]);
        assert_eq!(idx, vec![0, 1, 2]);
    }

    #[test]
    fn csi_and_orphan_esc_and_9b() {
        let input = "\x1b[32msk-\u{009b}12\x1bOR\x1bXabc\u{200b}d\u{009b}31m!".to_string();
        let (s, noise, idx) = strip_shadow(input).expect("strip mixed sequences");
        // \x1b[32m -> 5 noise (0..5)
        // s(5), k(6), -(7) -> live
        // \u{009b}(8, orphan because '1','2' have no final byte before \x1b), '1'(9), '2'(10) -> live
        // \x1bOR -> 3 noise (11..14)
        // \x1b -> 1 noise (14), 'X'(15), 'a'(16), 'b'(17), 'c'(18) -> live
        // \u{200b} -> 1 noise (19), 'd'(20) -> live
        // \u{009b}31m -> 4 noise (21..25), '!'(25) -> live
        assert_eq!(s, "sk-\u{009b}12Xabcd!");
        assert_eq!(noise.len(), 26);
        assert_eq!(idx, vec![5, 6, 7, 8, 9, 10, 15, 16, 17, 18, 20, 25]);
    }

    #[test]
    fn ss3_with_multibyte_char() {
        let input = "\x1bO\u{00e9}sk".to_string();
        let (s, noise, idx) = strip_shadow(input).expect("strip ss3 multibyte");
        assert_eq!(s, "sk");
        assert_eq!(noise, vec![1, 1, 1, 0, 0]);
        assert_eq!(idx, vec![3, 4]);
    }

    #[test]
    fn non_ascii_live_chars_zero_noise() {
        let input = "\u{feff}boma".to_string();
        let (s, noise, idx) = strip_shadow(input).expect("strip bom");
        assert_eq!(s, "boma");
        assert_eq!(noise, vec![1, 0, 0, 0, 0]);
        assert_eq!(idx, vec![1, 2, 3, 4]);
    }

    #[test]
    fn byte_dispatch_matcher_exact_and_ascii_ci() {
        let exact = ByteDispatchMatcher::new(["sk-", "ghp_", "AIza"], false);
        assert!(exact.matches("Authorization: Bearer sk-1234"));
        assert!(!exact.matches("Authorization: Bearer SK-1234"));
        assert!(!exact.matches("ordinary text with no secrets"));
        assert!(!exact.matches(""));

        let ci = ByteDispatchMatcher::new(["secret", "cookie", "Authorization"], true);
        assert!(ci.matches("HEADER authorization: x"));
        assert!(ci.matches("my_SeCrEt=1"));
        assert!(!ci.matches("ordinary safe text"));

        let with_empty = ByteDispatchMatcher::new([""], false);
        assert!(with_empty.matches(""));

        let empty_set = ByteDispatchMatcher::new(Vec::<&str>::new(), false);
        assert!(!empty_set.matches("sk-1234"));
    }
}
