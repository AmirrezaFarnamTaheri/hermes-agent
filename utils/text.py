"""Strip ANSI escape sequences from subprocess output so they never reach the
model's context (models otherwise copy them into file writes). Covers full
ECMA-48: CSI, OSC (BEL/ST), DCS/SOS/PM/APC, nF, Fp/Fe/Fs and 8-bit C1 controls."""

import importlib
import importlib.util
import os
import re
import sys

_ANSI_ESCAPE_RE = re.compile(
    r"\x1b"
    r"(?:"
        r"\[[\x30-\x3f]*[\x20-\x2f]*[\x40-\x7e]"     # CSI sequence
        r"|\][\s\S]*?(?:\x07|\x1b\\)"                  # OSC (BEL or ST terminator)
        r"|[PX^_][\s\S]*?(?:\x1b\\)"                   # DCS/SOS/PM/APC strings
        r"|[\x20-\x2f]+[\x30-\x7e]"                    # nF escape sequences
        r"|[\x30-\x7e]"                                 # Fp/Fe/Fs single-byte
    r")"
    r"|\x9b[\x30-\x3f]*[\x20-\x2f]*[\x40-\x7e]"       # 8-bit CSI
    r"|\x9d[\s\S]*?(?:\x07|\x9c)"                       # 8-bit OSC
    r"|[\x80-\x9f]",                                    # Other 8-bit C1 controls
    re.DOTALL,
)
# Linear-time ECMA-48 regexes when string terminators are absent (prevents O(n^2) scans).
_ANSI_ESCAPE_NO_STR_RE = re.compile(
    r"\x1b(?:\[[\x30-\x3f]*[\x20-\x2f]*[\x40-\x7e]|[\x20-\x2f]+[\x30-\x7e]|[\x30-\x7e])"
    r"|\x9b[\x30-\x3f]*[\x20-\x2f]*[\x40-\x7e]"
    r"|[\x80-\x9f]"
)
_ANSI_ESCAPE_OSC_ONLY_RE = re.compile(
    r"\x1b"
    r"(?:"
        r"\[[\x30-\x3f]*[\x20-\x2f]*[\x40-\x7e]"
        r"|\][\s\S]*?(?:\x07|\x1b\\)"
        r"|[\x20-\x2f]+[\x30-\x7e]"
        r"|[\x30-\x7e]"
    r")"
    r"|\x9b[\x30-\x3f]*[\x20-\x2f]*[\x40-\x7e]"
    r"|\x9d[\s\S]*?(?:\x07|\x9c)"
    r"|[\x80-\x9f]",
    re.DOTALL,
)
# Fast-path checks: skip the full regex when no candidate bytes are present.
_HAS_ESCAPE = re.compile(r"[\x1b\x80-\x9f]")
_HAS_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_HAS_UNICODE_TAG = re.compile(r"[\U000E0000-\U000E007F]")

# C0 controls (minus tab/newline/CR) plus DEL: they survive strip_ansi() (which only
# removes *sequences*) but are dangerous echoed to a terminal (BEL, backspace, NUL).
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

_UNICODE_TAG_SUB_RE = re.compile(
    r"(\U0001F3F4[\U000E0020-\U000E007E]+\U000E007F)"  # valid emoji tag seq (kept)
    r"|[\U000E0000-\U000E007F]"                        # any other tag char (stripped)
)

# Bidi embedding/override (U+202A-202E) and isolate (U+2066-2069) controls reorder how text renders.
_BIDI_CONTROL_RE = re.compile(r"[\u202a-\u202e\u2066-\u2069]")


_REQUIRED_NATIVE_FNS = (
    "strip_ansi",
    "sanitize_display_text",
    "strip_unicode_tags",
    "strip_tool_metadata_text",
)


def _validated_rust_module(mod):
    if mod is not None and all(callable(getattr(mod, name, None)) for name in _REQUIRED_NATIVE_FNS):
        return mod
    return None


def _load_rust_text_utils():
    """Load compiled ``text_utils_rs`` when present, returning None on clean Python checkouts."""
    try:
        if (mod := _validated_rust_module(importlib.import_module("text_utils_rs"))) is not None:
            return mod
    except (ImportError, OSError):
        pass
    for base in sys.path:
        root_dir = base or os.curdir
        candidate_self = os.path.join(root_dir, "utils", "text.py")
        pkg_dir = os.path.join(root_dir, "rust", "text-utils-rs", "python", "text_utils_rs")
        init_py = os.path.join(pkg_dir, "__init__.py")
        if not (os.path.isfile(init_py) and os.path.isfile(candidate_self)):
            continue
        try:
            if not os.path.samefile(candidate_self, __file__):
                continue
        except OSError:
            continue
        spec = importlib.util.spec_from_file_location(
            "text_utils_rs", init_py, submodule_search_locations=[pkg_dir],
        )
        if spec is None or spec.loader is None:
            return None
        mod = importlib.util.module_from_spec(spec)
        sys.modules["text_utils_rs"] = mod
        try:
            spec.loader.exec_module(mod)
        except (ImportError, OSError):
            sys.modules.pop("text_utils_rs", None)
            return None
        return _validated_rust_module(mod)
    return None


_rust_text_utils = _load_rust_text_utils()


def _py_strip_ansi(text: str) -> str:
    if not text or not _HAS_ESCAPE.search(text):
        return text
    st_idx = text.rfind("\x1b\\")
    bel_idx = text.rfind("\x07")
    c1st_idx = text.rfind("\x9c")
    if st_idx >= 0:
        cut = max(st_idx + 2, bel_idx + 1, c1st_idx + 1)
        head_re = _ANSI_ESCAPE_RE
    elif bel_idx >= 0 or c1st_idx >= 0:
        cut = max(bel_idx + 1, c1st_idx + 1)
        head_re = _ANSI_ESCAPE_OSC_ONLY_RE
    else:
        return _ANSI_ESCAPE_NO_STR_RE.sub("", text)
    tail = text[cut:]
    return head_re.sub("", text[:cut]) + (_ANSI_ESCAPE_NO_STR_RE.sub("", tail) if tail else "")


def _py_sanitize_display_text(text: str) -> str:
    if not text or not _HAS_CONTROL.search(text):
        return text
    text = _py_strip_ansi(text)
    if "\r" in text:
        text = text.replace("\r\n", "\n").replace("\r", "\n")
    return _CONTROL_CHARS_RE.sub("", text)


def _py_strip_unicode_tags(text: str) -> str:
    if not text or not _HAS_UNICODE_TAG.search(text):
        return text
    return _UNICODE_TAG_SUB_RE.sub(lambda m: m.group(1) or "", text)


def _py_strip_tool_metadata_text(text: str) -> str:
    text = _py_strip_unicode_tags(text)
    if not text or not _BIDI_CONTROL_RE.search(text):
        return text
    return _BIDI_CONTROL_RE.sub("", text)


def strip_ansi(text: str) -> str:
    """Remove ANSI escape sequences; clean text passes through unchanged (fast path)."""
    if not text:
        return text
    rust = _rust_text_utils
    if rust is not None:
        try:
            return rust.strip_ansi(text)
        except UnicodeEncodeError:
            # Paired Rust UTF-8 Strings cannot hold lone surrogates (e.g. surrogateescape paths).
            return _py_strip_ansi(text)
    return _py_strip_ansi(text)


def sanitize_display_text(text: str) -> str:
    """Sanitize stored/untrusted text before echoing it to a terminal."""
    if not text:
        return text
    rust = _rust_text_utils
    if rust is not None:
        try:
            return rust.sanitize_display_text(text)
        except UnicodeEncodeError:
            return _py_sanitize_display_text(text)
    return _py_sanitize_display_text(text)


def strip_unicode_tags(text: str) -> str:
    """Remove invisible plane-14 Unicode TAG chars while keeping valid emoji flag tag sequences."""
    if not text or text.isascii():
        return text
    rust = _rust_text_utils
    if rust is not None:
        try:
            out = rust.strip_unicode_tags(text)
        except UnicodeEncodeError:
            return _py_strip_unicode_tags(text)
        return text if out == text else out
    return _py_strip_unicode_tags(text)


def strip_tool_metadata_text(text: str) -> str:
    """``strip_unicode_tags`` plus bidi override/isolate controls, for MCP tool metadata."""
    if not text or text.isascii():
        return text
    rust = _rust_text_utils
    if rust is not None:
        try:
            return rust.strip_tool_metadata_text(text)
        except UnicodeEncodeError:
            return _py_strip_tool_metadata_text(text)
    return _py_strip_tool_metadata_text(text)


def strip_unicode_tags_deep(value):
    """``strip_unicode_tags`` applied to every string in a nested dict/list/tuple structure —
    server-controlled JSON payloads (MCP structuredContent, _meta) can smuggle invisible TAG
    chars in nested strings, which a flat strip of the outer text never reaches."""
    if isinstance(value, str):
        return strip_unicode_tags(value)
    if isinstance(value, dict):
        return {strip_unicode_tags_deep(k) if isinstance(k, str) else k: strip_unicode_tags_deep(v)
                for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(strip_unicode_tags_deep(v) for v in value)
    return value
