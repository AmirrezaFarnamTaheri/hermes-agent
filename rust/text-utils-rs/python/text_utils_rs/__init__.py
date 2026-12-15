"""Optional compiled Rust PyO3 acceleration for ``utils.text``."""

from . import _native

is_repetition_dominated = getattr(_native, "is_repetition_dominated", None)
strip_ansi = _native.strip_ansi
sanitize_display_text = _native.sanitize_display_text
strip_unicode_tags = _native.strip_unicode_tags
strip_tool_metadata_text = _native.strip_tool_metadata_text

__all__ = [
    "is_repetition_dominated",
    "sanitize_display_text",
    "strip_ansi",
    "strip_tool_metadata_text",
    "strip_unicode_tags",
]
