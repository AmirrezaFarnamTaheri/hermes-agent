"""Profile-local identifiers for account inventory and routing."""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING

from hermes_constants import hermes_home_key

if TYPE_CHECKING:
    from agent.credential_pool.entries import PooledCredential


def account_id(entry: PooledCredential) -> str:
    """Bind the confirmation to the profile, endpoint and observed credential owner."""
    from agent.credential_pool.entries import _codex_principal_identity

    # A stable Codex principal survives rotation. Opaque keys require renewed consent.
    principal = _codex_principal_identity(entry.access_token) if entry.provider == "openai-codex" else None
    binding = (hermes_home_key(), entry.provider, entry.id, entry.base_url, entry.inference_base_url,
               principal or entry.runtime_api_key)
    return hashlib.sha256(json.dumps(binding).encode()).hexdigest()[:32]
