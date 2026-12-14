"""Optional compiled Rust PyO3 acceleration for ``agent.redact_control_split``."""

from . import _native

strip_shadow = _native.strip_shadow

__all__ = ["strip_shadow"]
