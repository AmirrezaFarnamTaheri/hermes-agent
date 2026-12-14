"""CLI commands and batch helpers for pooled multi-auth health, weights, and load balancing."""

from __future__ import annotations

import json
import math
import sys
import time
import uuid
from typing import Any

from agent.credential_persistence import fingerprint_secret_value
from agent.credential_pool_admin import _UNSET
from agent.credential_pool_admission import normalize_quota_group
from agent.credential_pool import (
    AUTH_TYPE_API_KEY,
    AUTH_TYPE_OAUTH,
    SOURCE_MANUAL,
    STATUS_DEAD,
    STRATEGY_FILL_FIRST,
    STRATEGY_HEALTH_AWARE,
    STRATEGY_LEAST_INFLIGHT,
    STRATEGY_LEAST_USED,
    STRATEGY_RANDOM,
    STRATEGY_ROUND_ROBIN,
    STRATEGY_WEIGHTED_ROUND_ROBIN,
    SUPPORTED_POOL_STRATEGIES,
    PooledCredential,
    get_pool_strategy,
    load_pool,
)
from agent.credential_pool_health import (
    DEFAULT_CREDENTIAL_WEIGHT,
    MAX_CREDENTIAL_WEIGHT,
    MIN_CREDENTIAL_WEIGHT,
    entry_weight,
    split_multi_api_keys,
)

STRATEGY_DESCRIPTIONS: dict[str, str] = {
    STRATEGY_FILL_FIRST: "Use first key until exhausted, then next",
    STRATEGY_ROUND_ROBIN: "Cycle through keys evenly",
    STRATEGY_LEAST_USED: "Always pick the least-used key",
    STRATEGY_RANDOM: "Random selection",
    STRATEGY_WEIGHTED_ROUND_ROBIN: "Smooth weighted round-robin proportional to key weight",
    STRATEGY_HEALTH_AWARE: "Score keys by live health, error rate, EWMA latency, weight, and leases",
    STRATEGY_LEAST_INFLIGHT: "Route to the healthy key with lowest active in-flight load per weight",
}


def validate_weight_arg(raw_weight: Any) -> int | None:
    """Validate optional ``--weight`` integer in ``[1, 100]`` before mutating the store."""
    if raw_weight is None:
        return None
    if isinstance(raw_weight, bool):
        raise SystemExit(
            f"Invalid weight {raw_weight!r}; expected integer {MIN_CREDENTIAL_WEIGHT}..{MAX_CREDENTIAL_WEIGHT}."
        )
    try:
        weight = int(raw_weight)
    except (TypeError, ValueError) as exc:
        raise SystemExit(
            f"Invalid weight {raw_weight!r}; expected integer {MIN_CREDENTIAL_WEIGHT}..{MAX_CREDENTIAL_WEIGHT}."
        ) from exc
    if weight < MIN_CREDENTIAL_WEIGHT or weight > MAX_CREDENTIAL_WEIGHT:
        raise SystemExit(
            f"Weight must be between {MIN_CREDENTIAL_WEIGHT} and {MAX_CREDENTIAL_WEIGHT} (got {weight})."
        )
    return weight


def validate_quota_group_arg(raw_group: Any) -> str | None:
    """Validate optional ``--quota-group`` identifier before mutating the store."""
    try:
        return normalize_quota_group(raw_group)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc


def weight_extra_for_add(raw_weight: Any, raw_quota_group: Any = None) -> dict[str, Any]:
    """Build persisted ``extra`` weight/quota-group fields after upfront validation."""
    weight = validate_weight_arg(raw_weight)
    quota_group = validate_quota_group_arg(raw_quota_group)
    extra: dict[str, Any] = {}
    if weight is not None and weight != DEFAULT_CREDENTIAL_WEIGHT:
        extra["weight"] = weight
        extra["weight_updated_at"] = time.time()
    if quota_group is not None:
        extra["quota_group"] = quota_group
        extra["limits_updated_at"] = time.time()
    return extra


def apply_weight_arg(pool: Any, entry_id: str, raw_weight: Any) -> int | None:
    """Validate and apply ``--weight`` if supplied; returns clamped int weight or None."""
    weight = validate_weight_arg(raw_weight)
    if weight is not None and weight != DEFAULT_CREDENTIAL_WEIGHT:
        pool.set_weight(entry_id, weight)
    return weight


def add_api_keys_batch(args: Any, provider: str, pool: Any, base_url: str) -> list[PooledCredential]:
    """Import multiple API keys from ``--api-keys`` with deduplication and optional ``--weight``."""
    raw_keys = getattr(args, "api_keys", None) or ""
    tokens = split_multi_api_keys(raw_keys)
    if not tokens:
        raise SystemExit("No usable API keys found in --api-keys.")
    weight_extra = weight_extra_for_add(getattr(args, "weight", None), getattr(args, "quota_group", None))

    existing_tokens = {e.runtime_api_key for e in pool.entries() if e.runtime_api_key}
    existing_fps = {
        e.extra.get("secret_fingerprint") or fingerprint_secret_value(e.runtime_api_key)
        for e in pool.entries()
    }
    base_label = (getattr(args, "label", None) or "").strip() or "api-key"
    added: list[PooledCredential] = []
    skipped = 0
    for token in tokens:
        fp = fingerprint_secret_value(token)
        if token in existing_tokens or (fp and fp in existing_fps):
            skipped += 1
            continue
        idx = len(pool.entries()) + 1
        label = f"{base_label}-{idx}"
        entry = PooledCredential(
            provider=provider,
            id=uuid.uuid4().hex[:6],
            label=label,
            auth_type=AUTH_TYPE_API_KEY,
            priority=0,
            source=SOURCE_MANUAL,
            access_token=token,
            base_url=base_url,
            extra=dict(weight_extra),
        )
        added_entry = pool.add_entry(entry)
        added.append(added_entry)
        existing_tokens.add(token)
        if fp:
            existing_fps.add(fp)
    print(f"Added {len(added)} {provider} API key credential(s)" + (f" ({skipped} duplicate(s) skipped)" if skipped else "") + ".")
    return added


def save_pool_strategy(provider: str, strategy: str) -> None:
    """Persist *strategy* under ``config.yaml:credential_pool_strategies.<provider>``."""
    from hermes_cli.config import load_config, save_config

    normalized = str(strategy or "").strip().lower()
    if normalized not in SUPPORTED_POOL_STRATEGIES:
        choices = ", ".join(sorted(STRATEGY_DESCRIPTIONS))
        raise SystemExit(f"Unsupported strategy '{strategy}'. Choose one of: {choices}")
    cfg = load_config()
    strategies = cfg.get("credential_pool_strategies")
    if not isinstance(strategies, dict):
        strategies = {}
    strategies[provider] = normalized
    cfg["credential_pool_strategies"] = strategies
    save_config(cfg)


def auth_strategy_command(args: Any) -> None:
    """``hermes auth strategy <provider> [strategy]``: inspect or set pool rotation strategy."""
    from hermes_cli.auth_commands import _typed_provider

    provider = _typed_provider(getattr(args, "provider", ""), listed=True)
    requested = getattr(args, "strategy", None)
    if not requested:
        current = get_pool_strategy(provider)
        desc = STRATEGY_DESCRIPTIONS.get(current, "")
        print(f"{provider} strategy: {current}" + (f" — {desc}" if desc else ""))
        return
    normalized = str(requested).strip().lower()
    save_pool_strategy(provider, normalized)
    print(f"Set {provider} strategy to: {normalized}")


def auth_weight_command(args: Any) -> None:
    """``hermes auth weight <provider> <target> <weight>``: set load-balancing weight."""
    from hermes_cli.auth_commands import _typed_provider

    provider = _typed_provider(getattr(args, "provider", ""), listed=True)
    pool = load_pool(provider)
    index, matched, error = pool.resolve_target(getattr(args, "target", None))
    if matched is None or index is None:
        raise SystemExit(f"{error} Provider: {provider}.")
    try:
        updated = pool.set_weight(matched.id, int(args.weight))
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    if updated is None:
        raise SystemExit(f'No credential matching "{getattr(args, "target", None)}" for provider {provider}.')
    print(f'Set {provider} credential #{index} ("{updated.label}") weight to {entry_weight(updated)}')
    strategy = get_pool_strategy(provider)
    if strategy not in (STRATEGY_WEIGHTED_ROUND_ROBIN, STRATEGY_HEALTH_AWARE, STRATEGY_LEAST_INFLIGHT):
        print(
            f"note: {provider} currently uses '{strategy}'; switch to weighted_round_robin, "
            f"health_aware, or least_inflight (`hermes auth strategy {provider} health_aware`) to use weights.",
            file=sys.stderr,
        )


def _all_pool_providers() -> list[str]:
    import hermes_cli.auth as auth_mod
    from hermes_cli.auth_commands import _get_custom_provider_entries
    from hermes_cli.auth_plugin_providers import canonical_registry_rows
    from agent.credential_pool import list_custom_pool_providers

    credential_pool = auth_mod._load_auth_store().get("credential_pool")
    return sorted({
        *(pid for pid, _ in canonical_registry_rows()),
        "openrouter",
        *list_custom_pool_providers(),
        *(e["provider_key"] for e in _get_custom_provider_entries() if e["provider_key"]),
        *(credential_pool.keys() if isinstance(credential_pool, dict) else ()),
    })


def auth_health_command(args: Any) -> None:
    """``hermes auth health [provider] [--json]``: show health, circuit, latency, and load metrics."""
    from hermes_cli.auth_commands import _typed_provider

    raw_provider = getattr(args, "provider", None) or ""
    provider_filter = _typed_provider(raw_provider, listed=True) if raw_provider.strip() else ""
    providers = [provider_filter] if provider_filter else _all_pool_providers()
    as_json = bool(getattr(args, "json", False))

    report: dict[str, Any] = {}
    for provider in providers:
        pool = load_pool(provider)
        snaps = pool.health_snapshots()
        if not snaps:
            continue
        report[provider] = {
            "strategy": get_pool_strategy(provider),
            "credentials": [snap.to_dict() for snap in snaps],
        }
        if as_json:
            continue
        print(f"{provider} (strategy={report[provider]['strategy']}, {len(snaps)} credentials):")
        for idx, snap in enumerate(snaps, start=1):
            lat = f"{snap.ewma_latency_ms:.0f}ms" if snap.ewma_latency_ms is not None else "-"
            cool = f" cooldown={snap.cooldown_remaining_s:.0f}s" if snap.cooldown_remaining_s > 0 else ""
            state = "ready" if snap.is_available else (snap.admission_blocked_reason or snap.last_status or "unavailable")
            extras = ""
            if snap.quota_group:
                extras += f" group={snap.quota_group}"
            if snap.daily_budget_usd is not None:
                extras += f" spend=${snap.daily_spend_usd:.2f}/${snap.daily_budget_usd:.2f}"
            elif snap.daily_spend_usd > 0:
                extras += f" spend=${snap.daily_spend_usd:.2f}"
            if snap.ewma_tps is not None:
                extras += f" tps={snap.ewma_tps:.1f}"
            print(
                f"  #{idx}  {snap.label:<20} {snap.auth_type:<7} w={snap.weight:<3} "
                f"health={snap.health_score:.2f} circuit={snap.circuit_state:<9} "
                f"lat={lat:<6} ok/err={snap.success_count}/{snap.error_count} "
                f"inflight={snap.active_leases} req={snap.request_count}{extras} [{state}{cool}]"
            )
        print()

    if as_json:
        print(json.dumps(report, indent=2))
    elif not report:
        print("No pooled credentials configured.")


def _probe_single_entry(pool: Any, entry: PooledCredential, index: int) -> tuple[bool, str]:
    """Local credential readiness check (does not contact upstream APIs or reveal secrets)."""
    if entry.last_status == STATUS_DEAD:
        return False, f"dead ({entry.last_error_reason or 're-auth required'})"
    has_secret = bool(entry.runtime_api_key or (entry.access_token or "").strip())
    if not has_secret:
        return False, "missing runtime token (unhydrated or empty)"
    if entry.auth_type == AUTH_TYPE_OAUTH and pool._entry_needs_refresh(entry):
        return True, "expiring oauth token (refresh eligible)"
    snap = next((s for s in pool.health_snapshots() if s.credential_id == entry.id), None)
    if snap and not snap.is_available:
        reason = f"cooldown {snap.cooldown_remaining_s:.0f}s" if snap.cooldown_remaining_s > 0 else snap.circuit_state
        return False, f"benched ({reason})"
    score = f"{snap.health_score:.2f}" if snap else "1.00"
    return True, f"ready locally (health={score}, circuit={snap.circuit_state if snap else 'closed'})"


def auth_probe_command(args: Any) -> None:
    """``hermes auth probe <provider> [target]``: run local readiness check without upstream API calls."""
    from hermes_cli.auth_commands import _typed_provider

    provider = _typed_provider(getattr(args, "provider", ""), listed=True)
    pool = load_pool(provider)
    entries = pool.entries()
    if not entries:
        raise SystemExit(f"No {provider} credentials in the pool.")
    target = getattr(args, "target", None)
    if target is not None and str(target).strip():
        idx, matched, err = pool.resolve_target(target)
        if matched is None or idx is None:
            raise SystemExit(f"{err} Provider: {provider}.")
        pairs = [(idx, matched)]
    else:
        pairs = list(enumerate(entries, start=1))

    any_unhealthy = False
    for idx, entry in pairs:
        ok, detail = _probe_single_entry(pool, entry, idx)
        if not ok:
            any_unhealthy = True
        mark = "OK" if ok else "WARN"
        print(f"  #{idx}  {entry.label:<20} {entry.auth_type:<7} [{mark}] {detail}")
    if any_unhealthy:
        raise SystemExit(1)


def auth_limits_command(args: Any) -> None:
    """``hermes auth limits <provider> <target>``: configure quota group and admission caps."""
    from hermes_cli.auth_commands import _typed_provider

    clear = bool(getattr(args, "clear", False))
    raw_group = getattr(args, "quota_group", None)
    raw_rpm = getattr(args, "rpm", None)
    raw_tpm = getattr(args, "tpm", None)
    raw_budget = getattr(args, "daily_budget", None)
    group_arg: Any = _UNSET if raw_group is None else raw_group
    rpm_arg: Any = _UNSET if raw_rpm is None else raw_rpm
    tpm_arg: Any = _UNSET if raw_tpm is None else raw_tpm
    budget_arg: Any = _UNSET if raw_budget is None else raw_budget
    if not clear and all(v is _UNSET for v in (group_arg, rpm_arg, tpm_arg, budget_arg)):
        raise SystemExit("Pass at least one of --quota-group, --rpm, --tpm, --daily-budget, or --clear.")
    if raw_group is not None:
        validate_quota_group_arg(raw_group)
    if raw_budget is not None:
        try:
            if isinstance(raw_budget, bool) or not math.isfinite(float(raw_budget)):
                raise ValueError("non-finite")
        except (TypeError, ValueError) as exc:
            raise SystemExit(f"Invalid --daily-budget {raw_budget!r}.") from exc

    provider = _typed_provider(getattr(args, "provider", ""), listed=True)
    pool = load_pool(provider)
    index, matched, error = pool.resolve_target(getattr(args, "target", None))
    if matched is None or index is None:
        raise SystemExit(f"{error} Provider: {provider}.")
    try:
        updated = pool.set_limits(
            matched.id,
            quota_group=group_arg,
            rpm_limit=rpm_arg,
            tpm_limit=tpm_arg,
            daily_budget_usd=budget_arg,
            clear=clear,
        )
    except (TypeError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
    if updated is None:
        raise SystemExit(f'No credential matching "{getattr(args, "target", None)}" for provider {provider}.')
    parts = [
        f"group={updated.extra.get('quota_group') or '-'}",
        f"rpm={updated.extra.get('rpm_limit') or '-'}",
        f"tpm={updated.extra.get('tpm_limit') or '-'}",
        f"daily_budget=${updated.extra['daily_budget_usd']:.2f}" if "daily_budget_usd" in updated.extra else "daily_budget=-",
    ]
    print(f'Set {provider} credential #{index} ("{updated.label}") limits: ' + ", ".join(parts))
