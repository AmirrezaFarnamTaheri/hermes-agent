"""Optional compiled Rust PyO3 acceleration for ``agent.redact_control_split``."""

from . import _native

strip_shadow = _native.strip_shadow
PrefixMatcher = _native.PrefixMatcher
AsciiKeywordMatcher = _native.AsciiKeywordMatcher

__all__ = ["AsciiKeywordMatcher", "PrefixMatcher", "strip_shadow"]
