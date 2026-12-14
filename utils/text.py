"""Strip ANSI escape sequences, control characters, and hidden Unicode smuggling controls."""

import importlib.util
import os
import sys

from hermes_cli._startup_fast import project_root_str

try:
    import text_utils_rs as _rust_text_utils
except ImportError:
    _pkg_dir = os.path.join(project_root_str(), "rust", "text-utils-rs", "python", "text_utils_rs")
    _spec = importlib.util.spec_from_file_location(
        "text_utils_rs",
        os.path.join(_pkg_dir, "__init__.py"),
        submodule_search_locations=[_pkg_dir],
    )
    if _spec is None or _spec.loader is None:
        raise ImportError(f"Could not load text_utils_rs from {_pkg_dir}")
    _rust_text_utils = importlib.util.module_from_spec(_spec)
    sys.modules["text_utils_rs"] = _rust_text_utils
    _spec.loader.exec_module(_rust_text_utils)

_rust_strip_unicode_tags = _rust_text_utils.strip_unicode_tags
_rust_strip_tool_metadata_text = _rust_text_utils.strip_tool_metadata_text

strip_ansi = _rust_text_utils.strip_ansi
sanitize_display_text = _rust_text_utils.sanitize_display_text


def strip_unicode_tags(text: str) -> str:
    """Remove invisible plane-14 Unicode TAG characters while preserving valid emoji flag tag sequences."""
    if not text or text.isascii():
        return text
    out = _rust_strip_unicode_tags(text)
    return text if out == text else out


def strip_tool_metadata_text(text: str) -> str:
    """``strip_unicode_tags`` plus bidi override/isolate controls, for MCP tool metadata."""
    if not text or text.isascii():
        return text
    return _rust_strip_tool_metadata_text(text)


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
