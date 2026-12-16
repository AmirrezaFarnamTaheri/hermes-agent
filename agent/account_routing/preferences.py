"""Explicit preference applies only after the pool's endpoint, health and admission filters."""
from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any, TYPE_CHECKING

from hermes_constants import get_hermes_home
from utils import atomic_json_write

if TYPE_CHECKING:
    from agent.credential_pool.entries import PooledCredential


class _PreferenceError(ValueError):
    """An error safe for callers to present without credential or path details."""


def _path(provider: str) -> Path:
    key = hashlib.sha256(provider.encode()).hexdigest()
    return get_hermes_home() / "account-routing" / f"{key}.json"


def _read(provider: str) -> dict[str, Any]:
    try:
        data = json.loads(_path(provider).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict) or not isinstance(data.get("history"), list):
        raise _PreferenceError("Invalid account preference.")
    for key in ("id", "previous_id"):
        value = data.get(key)
        if value is not None and (not isinstance(value, str) or not re.fullmatch("[a-f0-9]{32}", value)):
            raise _PreferenceError("Invalid account preference.")
    return data


def preferred_id(provider: str) -> str | None:
    try:
        return _read(provider).get("id")
    except (OSError, ValueError):
        return None


def preferred_entry(provider: str, available: list[PooledCredential]) -> PooledCredential | None:
    """Never select an unavailable account or follow a replaced provider identity."""
    try:
        route = _read(provider)
    except (OSError, ValueError):
        return None
    if not route.get("id"):
        return None
    from agent.account_health.identity import account_id

    for entry in available:
        if account_id(entry) == route["id"]:
            return entry
    return None


def _eligible(provider: str) -> list[PooledCredential]:
    from agent.credential_pool.pool import CredentialPool
    from agent.credential_pool.entries import PooledCredential
    from agent.credential_pool_timestamps import _parse_absolute_timestamp
    from hermes_cli.auth import _load_auth_store

    rows = _load_auth_store().get("credential_pool", {}).get(provider, [])
    entries = [PooledCredential.from_dict(provider, row) for row in rows if row.get("id")]
    pool = CredentialPool(provider, entries)
    candidates = pool._eligible(pool._available_entries(read_only=True)[0])
    now = time.time()
    return [
        e for e in candidates if e.runtime_api_key and (
            not (e.expires_at_ms or e.expires_at)
            or (_parse_absolute_timestamp(e.expires_at_ms or e.expires_at) or 0) > now
        )
    ]


def _change(provider: str, target: str | None, expected: str | None, *, rollback: bool) -> dict[str, Any]:
    from agent.account_health.identity import account_id

    old = _read(provider)
    previous = old.get("id")
    if previous != expected:
        raise _PreferenceError("Account preference changed. Refresh the account list.")
    if rollback:
        if not old.get("can_undo"):
            raise _PreferenceError("No account switch to undo.")
        target = old.get("previous_id")
    if target == previous:
        raise _PreferenceError("Account is already preferred.")
    if target is not None:
        candidates = [e for e in _eligible(provider) if account_id(e) == target]
        if len(candidates) != 1:
            raise _PreferenceError("Account is missing or unavailable.")
    action = "undo" if rollback else ("clear" if target is None else "switch")
    event = {"action": action, "id": target, "previous_id": previous, "at": time.time()}
    record = {
        **event,
        "can_undo": not rollback, "history": [*old.get("history", [])[-49:], event],
    }
    path = _path(provider)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    atomic_json_write(path, record, mode=0o600)
    try:
        if _read(provider) != record or (target is not None and preferred_entry(provider, _eligible(provider)) is None):
            raise _PreferenceError("Unable to confirm the new account preference.")
    except (OSError, TypeError, KeyError, AttributeError, ValueError, OverflowError):
        # The profile lock still excludes other switches and credential changes.
        if old:
            atomic_json_write(path, old, mode=0o600)
        else:
            path.unlink(missing_ok=True)
        raise
    message = ("Preference cleared. The configured strategy applies to new selections." if target is None else
               "Local credential preference verified for new eligible selections. Existing sessions are unchanged.")
    return {**event, "provider": provider, "scope": "next_selection", "verified": True, "message": message}


def _update(provider: str, target: str | None, expected: str | None, *, rollback: bool) -> dict[str, Any]:
    from hermes_cli.auth import _auth_store_lock

    if not isinstance(provider, str) or not re.fullmatch(r"[a-zA-Z0-9._:-]{1,128}", provider):
        raise _PreferenceError("Invalid provider.")
    try:
        with _auth_store_lock():
            return _change(provider, target, expected, rollback=rollback)
    except _PreferenceError:
        raise
    except (OSError, TypeError, KeyError, AttributeError, ValueError, OverflowError):
        raise _PreferenceError("Cannot access the account preference or credential store.") from None


def switch(provider: str, account_id: str, *, expected_id: str | None) -> dict[str, Any]:
    """Prefer a local account, conditional on the caller's last observed preference."""
    if not isinstance(account_id, str) or not account_id:
        raise _PreferenceError("An account ID is required.")
    return _update(provider, account_id, expected_id, rollback=False)


def clear(provider: str, *, expected_id: str | None) -> dict[str, Any]:
    """Resume normal routing without replacing or deleting any credential."""
    return _update(provider, None, expected_id, rollback=False)


def undo(provider: str, *, expected_id: str | None) -> dict[str, Any]:
    """Restore the preference before the last switch exactly once."""
    return _update(provider, None, expected_id, rollback=True)
