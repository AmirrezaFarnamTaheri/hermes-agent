"""Control/CSI-split prefix-token masking for agent.redact.

A credential split by control or zero-width chars (``sk-abc\\x1bdef…``, ``ghp_abc\\n123…``) or
wrapped in ANSI colour codes (``\\x1b[32msk-…\\x1b[0m``) escapes the contiguous prefix matcher.
Match on a shadow copy with that noise removed, then mask the corresponding span of the original.
"""

import importlib
import importlib.util
import os
import re
import sys
from bisect import bisect_left

from hermes_cli._startup_fast import project_root_str

# Control / zero-width characters that can split a token body (``sk-abc\x1bdef``,
# ``ghp_abc\n123``) and escape the contiguous prefix regexes.
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f\u200b-\u200f\u2028-\u202f\u2060\ufeff]")
_LINE_BREAK_RE = re.compile(r"[\t\n\r]")
_NON_TOKEN_BODY_RE = re.compile(r"[^A-Za-z0-9_.\-+/]")

# A complete escape sequence, in the utils/text.py shapes: 7-/8-bit CSI, nF (``ESC ( B`` from
# ``tput sgr0``), SS2/SS3 + one char (``ESC O A``), and the cursor escapes ``ESC 7/8/=/>/M``.
_CSI_SEQ_RE = re.compile(
    r"(?:\x1b\[|\x9b)[\x30-\x3f]*[\x20-\x2f]*[\x40-\x7e]"
    r"|\x1b(?:[\x20-\x2f]+[\x30-\x7e]|[NO][^\x00-\x1f\x7f]|[78=>M])"
)
_NOISE_SPAN_RE = re.compile(f"{_CSI_SEQ_RE.pattern}|{_CONTROL_CHARS_RE.pattern}")

# Union of every _PREFIX_PATTERNS body class (incl. the ``/`` of Google's ``1//0``): a shadow match
# may only span token-body chars or stripped noise. ``=`` is excluded so a KEY=value separator never
# lets a match span unrelated text; only trailing base64 padding (``glc_…==``) may hold it.
_TOKEN_BODY_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-.+/")


def _validated_strip_shadow(mod):
    fn = getattr(mod, "strip_shadow", None)
    return fn if callable(fn) else None


def _load_rust_module():
    """Load compiled ``redact_control_split_rs`` module when present, else None."""
    try:
        mod = importlib.import_module("redact_control_split_rs")
        if _validated_strip_shadow(mod) is not None:
            return mod
    except (ImportError, OSError):
        pass
    pkg_dir = os.path.join(
        project_root_str(), "rust", "redact-control-split-rs", "python", "redact_control_split_rs",
    )
    init_py = os.path.join(pkg_dir, "__init__.py")
    if not os.path.isfile(init_py):
        return None
    spec = importlib.util.spec_from_file_location(
        "redact_control_split_rs", init_py, submodule_search_locations=[pkg_dir],
    )
    if spec is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["redact_control_split_rs"] = mod
    try:
        spec.loader.exec_module(mod)
    except (ImportError, OSError):
        sys.modules.pop("redact_control_split_rs", None)
        return None
    return mod if _validated_strip_shadow(mod) is not None else None


_RUST_MOD = _load_rust_module()
_RUST_STRIP_SHADOW = _validated_strip_shadow(_RUST_MOD) if _RUST_MOD is not None else None
_RUST_PREFIX_MATCHER_CLS = getattr(_RUST_MOD, "PrefixMatcher", None) if _RUST_MOD is not None else None
_RUST_ASCII_MATCHER_CLS = getattr(_RUST_MOD, "AsciiKeywordMatcher", None) if _RUST_MOD is not None else None


def make_prefix_matcher(prefixes):
    """Build a compiled Rust ``PrefixMatcher`` when available, else None."""
    cls = _RUST_PREFIX_MATCHER_CLS
    if cls is None:
        return None
    try:
        return cls(list(prefixes))
    except (TypeError, ValueError, RuntimeError):
        return None


def make_ascii_keyword_matcher(keywords):
    """Build a compiled Rust ``AsciiKeywordMatcher`` when available, else None."""
    cls = _RUST_ASCII_MATCHER_CLS
    if cls is None:
        return None
    try:
        return cls(list(keywords))
    except (TypeError, ValueError, RuntimeError):
        return None


def match_prefix_substring(text: str, matcher, prefixes: tuple[str, ...]) -> bool:
    """Fast substring gate delegating to Rust ``PrefixMatcher`` when available, else Python."""
    if matcher is not None:
        try:
            return matcher.matches(text)
        except UnicodeEncodeError:
            pass
    return any(p in text for p in prefixes)


def build_prefix_screen(patterns, extract_literal_prefix):
    """Return ``(substrings_tuple, compiled_rust_matcher)`` for redaction prefix pre-screening."""
    substrings = tuple(extract_literal_prefix(p) for p in patterns)
    return substrings, make_prefix_matcher(substrings)


def _py_strip_shadow(text: str) -> tuple[str, bytearray, list[int]]:
    """``(shadow, noise, orig_idx)``: pure-Python fallback for clean checkouts or lone surrogates."""
    n = len(text)
    noise = bytearray(n)
    shadow: list[str] = []
    orig_idx: list[int] = []
    pos = 0
    for match in _NOISE_SPAN_RE.finditer(text):
        start, end = match.span()
        if start > pos:
            shadow.append(text[pos:start])
            orig_idx.extend(range(pos, start))
        noise[start:end] = b"\x01" * (end - start)
        pos = end
    if pos == 0:
        return text, noise, list(range(n))
    if pos < n:
        shadow.append(text[pos:])
        orig_idx.extend(range(pos, n))
    return "".join(shadow), noise, orig_idx


def strip_shadow(text: str) -> tuple[str, bytes | bytearray, list[int]]:
    """``(shadow, noise, orig_idx)`` delegating to Rust when built, with pure-Python fallback."""
    rust_fn = _RUST_STRIP_SHADOW
    if rust_fn is not None:
        try:
            return rust_fn(text)
        except UnicodeEncodeError:
            return _py_strip_shadow(text)
    return _py_strip_shadow(text)


_strip_shadow = strip_shadow


def mask_control_split_tokens(text: str, mask_fn, prefix_re: re.Pattern,
                              sub_re: re.Pattern | None = None, skip=None,
                              has_inner_prefix=None) -> str:
    """Mask ``prefix_re`` tokens split by control chars or CSI sequences.

    The original span is replaced only when its live chars are all token-body chars and it does
    not run into a ``KEY=`` name, so a match never swallows prose. ``sub_re`` (default
    ``prefix_re``) finds the candidates, so a key glued to an identifier (``log-1//0…``) is found
    too; ``skip(m, field)`` drops the candidates the contiguous pass would keep (``scikit-learn``),
    judged on ``field``: the live text up to the first tab or line break, which the contiguous
    pass never reads across (``task_sk-learn<TAB>Installed2024Version`` stays whole).
    """
    if _CONTROL_CHARS_RE.search(text) is None and "\x9b" not in text:
        return text
    shadow, noise, orig_idx = _strip_shadow(text)
    if len(shadow) == len(text):
        return text
    spans = []
    for pattern, skip_fn in ((prefix_re, None), (sub_re, skip)) if sub_re is not None else ((prefix_re, None),):
        spans.extend(_candidate_spans(text, shadow, noise, orig_idx, pattern, prefix_re, skip_fn, has_inner_prefix))
    if not spans:
        return text
    if sub_re is not None:
        spans.extend((m.start(1), m.end(1), True)
                     for m in _iter_with_swallowed(sub_re, text, has_inner_prefix)
                     if skip is None or not skip(m, m.group(1)))
    out, pos = [], 0
    for start, end, plain in _union(spans):
        if not plain:
            out.append(text[pos:start])
            raw_span = text[start:end]
            clean_span = "".join(c for k, c in enumerate(raw_span) if not noise[start + k]) if b"\x01" in noise[start:end] else raw_span
            out.append(mask_fn(clean_span))
            pos = end
    out.append(text[pos:])
    return "".join(out)


def _candidate_spans(text, shadow, noise, orig_idx, pattern, prefix_re, skip, has_inner_prefix=None):
    """``(start, end, False)`` spans of ``text`` to mask for each ``pattern`` match on ``shadow``."""
    for m in _iter_with_swallowed(pattern, shadow, has_inner_prefix):
        body, body_start = m.group(1), m.start(1)
        start = orig_idx[body_start]
        end = orig_idx[m.end(1) - 1] + 1
        span = text[start:end]
        if skip is not None:
            head = _LINE_BREAK_RE.split(span, maxsplit=1)[0]
            field = "".join(c for k, c in enumerate(head) if not noise[start + k]) if b"\x01" in noise[start:start + len(head)] else head
            if skip(m, field):
                continue
        if ("\n" in span or "\r" in span) and prefix_re.search(span):
            line_end = bisect_left(orig_idx, start + min(i for i in (span.find("\n"), span.find("\r")) if i >= 0))
            body = body[:line_end - body_start]
            end = orig_idx[line_end - 1] + 1
            span = text[start:end]
            glued_left = start > 0 and noise[start - 1]
            if not (glued_left or (b"\x01" in noise[start:end])) or not prefix_re.fullmatch(body):
                continue
        trimmed = span.rstrip("=")
        if b"\x01" not in noise[start:start + len(trimmed)]:
            body_ok = _NON_TOKEN_BODY_RE.search(trimmed) is None
        else:
            body_ok = all(noise[start + k] or c in _TOKEN_BODY_CHARS for k, c in enumerate(trimmed))
        if body_ok and (end >= len(text) or text[end] != "="):
            yield start, end, False


def _iter_with_swallowed(pattern: re.Pattern, text: str, has_inner_prefix=None):
    """``pattern.finditer(text)`` plus each match that starts inside a yielded one and runs past
    its end."""
    for m in pattern.finditer(text):
        yield m
        pos = m.start(1) + 1
        end = m.end(1)
        if has_inner_prefix is not None and not has_inner_prefix(text, pos, end):
            continue
        while (inner := pattern.search(text, pos)) is not None and inner.start(1) < end:
            if inner.end(1) > end:
                yield inner
                break
            pos = inner.end(1)


def _union(spans) -> list:
    """Sorted ``(start, end, flag)`` spans with overlaps merged; a merged flag is ``all`` of its parts."""
    merged = []
    for start, end, flag in sorted(spans):
        if merged and start < merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]), merged[-1][2] and flag)
        else:
            merged.append((start, end, flag))
    return merged


def mask_prefix_matches(text: str, mask_fn, sub_re: re.Pattern, skip, has_inner_prefix=None) -> str:
    """Mask every ``sub_re`` match (and swallowed one, see ``_iter_with_swallowed``) that ``skip``
    keeps out; overlapping matches are masked as one span."""
    out, pos = [], 0
    for start, end, _ in _union(
        (m.start(1), m.end(1), True)
        for m in _iter_with_swallowed(sub_re, text, has_inner_prefix)
        if not skip(m)
    ):
        out += [text[pos:start], mask_fn(text[start:end])]
        pos = end
    out.append(text[pos:])
    return "".join(out)
