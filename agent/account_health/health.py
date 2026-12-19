"""Profile-local account health, independent of session selection and rotation."""

from __future__ import annotations

import math
import re
import time
from collections import Counter
from typing import Any

from agent.account_health.identity import account_id
from agent.account_usage import AccountUsageSnapshot, account_usage_policy
from agent.account_usage_cache import (
    _identity_id_for,
    cached_account_usage,
    has_account_usage,
    refresh_account_usage_entries_async,
    snapshot_is_stale,
)
from agent.allowance.route import destination_bound
from agent.credential_pool.entries import STATUS_DEAD, PooledCredential, _exhausted_until
from agent.credential_pool_timestamps import _parse_absolute_timestamp


def _safe(value: object, entry: PooledCredential) -> str:
    if not isinstance(value, str) or not value.isprintable() or len(value) > 96:
        return ""
    if any(secret and secret in value for secret in (
        entry.access_token, entry.refresh_token, entry.agent_key, entry.base_url
    ) if isinstance(secret, str)):
        return ""
    if re.search(r"https?://|bearer |sk-|[a-zA-Z0-9_-]{32,}", value, re.IGNORECASE):
        return ""
    return value.strip()


def _epoch(value: object) -> float | None:
    result = _parse_absolute_timestamp(value)
    return result if result and math.isfinite(result) and result < 253402300800 else None


def _usage(entry: PooledCredential, requests: list[dict] | None) -> AccountUsageSnapshot | None:
    from hermes_cli.inventory import _pool_entry_route_base_url

    provider = entry.provider
    if not has_account_usage(provider) or account_usage_policy(provider)["fetch_mode"] == "on_demand":
        return None
    token = entry.runtime_api_key
    base = _pool_entry_route_base_url(provider, entry)
    identity = _identity_id_for(provider, entry)
    if provider in ("openai-codex", "openrouter") and not destination_bound(provider, base, token):
        return None
    if provider == "anthropic":
        from agent.allowance.anthropic import anthropic_usage_token

        if token != anthropic_usage_token():
            return None
    if requests is not None:
        requests.append(dict(provider=provider, identity_id=identity, base_url=base, api_key=token))
    return cached_account_usage(provider, identity_id=identity, base_url=base)


def _windows(reading: AccountUsageSnapshot, entry: PooledCredential) -> list[dict]:
    return [
        dict(label=_safe(w.label, entry) or "Quota", used_percent=w.used_percent,
             reset_at=_epoch(w.reset_at.timestamp()) if w.reset_at else None,
             scope="account" if w.scope == "account" else "model")
        for w in reading.windows if w.used_percent is not None and math.isfinite(w.used_percent)
    ]


def _row(entry: PooledCredential, preferred_id: str | None, now: float,
         sole: bool, requests: list[dict] | None) -> dict[str, Any]:
    key = account_id(entry)
    expires = _epoch(entry.expires_at_ms) or _epoch(entry.expires_at)
    cooldown = _epoch(_exhausted_until(entry, sole_credential=sole))
    unavailable = entry.last_status == STATUS_DEAD or not entry.runtime_api_key
    expired = expires is not None and expires <= now
    reading = None if unavailable or expired else _usage(entry, requests)
    stale = snapshot_is_stale(reading)
    windows = _windows(reading, entry) if reading else []
    limited = not stale and any(
        window["scope"] == "account" and window["used_percent"] >= 100 for window in windows
    )
    if unavailable:
        state = "unavailable"
    elif expired:
        state = "expired"
    elif limited or (cooldown and cooldown > now):
        state = "limited"
    else:
        state = "ready" if windows and not stale else "unknown"
    from agent.credential_pool_admission import entry_daily_budget_usd, entry_limit_int, entry_quota_group
    from agent.credential_pool_health import entry_weight

    performance = {
        key: value for key in ("ewma_ttft_ms", "ewma_latency_ms", "ewma_tps")
        if type(value := entry.extra.get(key)) in (int, float) and 0 <= value < math.inf
    }
    models = entry.model_cooldowns
    return dict(
        removable_key=entry.source == "manual" and entry.auth_type == "api_key" and not entry.extra.get("login_dir"),
        performance=performance, weight=entry_weight(entry), rpm_limit=entry_limit_int(entry, "rpm_limit"),
        tpm_limit=entry_limit_int(entry, "tpm_limit"), daily_budget_usd=entry_daily_budget_usd(entry),
        quota_group=_safe(entry_quota_group(entry) or "", entry) or None,
        provider=entry.provider, id=key, label=_safe(entry.label, entry) or f"Account {key[:6]}",
        preferred=key == preferred_id, active=key == preferred_id and state in ("unknown", "ready"),
        state=state, expires_at=expires, plan=_safe(reading.plan, entry) or None if reading else None,
        checked_at=_epoch(reading.fetched_at.timestamp()) if reading else None,
        stale=stale, windows=windows, cooldown_until=cooldown if cooldown and cooldown > now else None,
        model_cooldowns={name: stamp for name, value in models.items()
                         if _safe(name, entry) and (stamp := _epoch(value)) and stamp > now}
        if isinstance(models, dict) else {},
    )


def snapshot(refresh: bool = False, *, wait_seconds: float = 0) -> dict[str, Any]:
    """List persisted credentials only. Never seed, rotate, repair or import a global pool."""
    from agent.account_routing.preferences import _read
    from hermes_cli.auth import _load_auth_store

    pool = _load_auth_store().get("credential_pool")
    now = time.time()
    requests: list[dict] = []
    accounts = []
    history = []
    for provider, rows in pool.items() if isinstance(pool, dict) else ():
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,127}", provider) or not isinstance(rows, list):
            continue
        entries = [PooledCredential.from_dict(provider, row) for row in rows
                   if isinstance(row, dict) and isinstance(row.get("id"), str) and row["id"]]
        sole = sum(entry.last_status != STATUS_DEAD for entry in entries) <= 1
        try:
            preference = _read(provider)
        except (OSError, ValueError):
            preference = {}
        preferred = preference.get("id")
        for event in preference.get("history", [])[-50:]:
            if not isinstance(event, dict) or event.get("action") not in ("switch", "undo", "clear"):
                continue
            stamp = _epoch(event.get("at"))
            if stamp and isinstance(event.get("at"), (float, int)):
                history.append({"provider": provider, "action": event["action"], "at": stamp})
        rows_for_provider = [_row(entry, preferred, now, sole, requests if refresh else None) for entry in entries]
        labels = Counter(row["label"] for row in rows_for_provider) if provider == "openai-codex" else {}
        previous = preference.get("previous_id")
        # Clearing returns to automatic routing. Offer undo on the account it would restore.
        undo_row = preferred or previous
        can_undo = preference.get("can_undo") is True and (
            previous is None or any(row["id"] == previous and row["state"] in ("unknown", "ready")
                                    for row in rows_for_provider)
        )
        for account in rows_for_provider:
            if labels.get(account["label"], 0) > 1:
                # The same email can own a personal workspace and several managed workspaces.
                account["label"] += f" · {account['id'][:6]}"
            account.update(preferred_id=preferred, can_undo=can_undo and account["id"] == undo_row)
            accounts.append(account)
    workers = refresh_account_usage_entries_async(requests) if requests else []
    if workers and wait_seconds > 0:
        # CLI callers are short-lived. Read back the current pool after the bounded wait
        # so a concurrent account replacement cannot inherit the old reading.
        deadline = time.monotonic() + wait_seconds
        for worker in workers:
            worker.join(max(0, deadline - time.monotonic()))
        accounts = snapshot()["accounts"]
    history.sort(key=lambda event: event["at"], reverse=True)
    return {"accounts": accounts, "refresh_started": bool(workers), "history": history[:50]}
