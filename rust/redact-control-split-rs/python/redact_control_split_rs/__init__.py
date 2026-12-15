"""Optional compiled Rust PyO3 acceleration for ``agent.redact_control_split``."""

from . import _native

strip_shadow = _native.strip_shadow
PrefixMatcher = getattr(_native, "PrefixMatcher", None)
AsciiKeywordMatcher = getattr(_native, "AsciiKeywordMatcher", None)

__all__ = ["AsciiKeywordMatcher", "PrefixMatcher", "strip_shadow"]
