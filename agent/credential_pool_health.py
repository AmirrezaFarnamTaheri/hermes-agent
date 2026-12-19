"""Health scoring, circuit breaker, smooth weighted load balancing, and multi-key seeding helpers."""

from __future__ import annotations

import logging
import math
import re
import statistics
import threading
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from typing import Any, Callable, Iterator, Optional, TYPE_CHECKING

from agent.credential_persistence import fingerprint_secret_value
from agent.credential_pool_admission import (
    ADMISSION_CONFIG_KEYS,
    LATENCY_TELEMETRY_KEYS,
    PoolAdmissionState,
    effective_group_limits,
    entry_daily_budget_usd,
    entry_daily_spend_usd,
    entry_quota_group,
    get_pool_admission,
    group_active_leases,
    quota_group_cooldown_until,
    reconcile_daily_spend_extra,
    shared_pool_admission,
    updated_extra_on_usage,
)
from hermes_constants import get_hermes_home

if TYPE_CHECKING:
    from agent.credential_pool import CredentialPool

logger = logging.getLogger(__name__)

DEFAULT_CREDENTIAL_WEIGHT = 1
MIN_CREDENTIAL_WEIGHT = 1
MAX_CREDENTIAL_WEIGHT = 100

CIRCUIT_CLOSED = "closed"
CIRCUIT_OPEN = "open"
CIRCUIT_HALF_OPEN = "half_open"

CIRCUIT_FAILURE_THRESHOLD = 3
CIRCUIT_OPEN_BASE_SECONDS = 30.0
CIRCUIT_OPEN_MAX_SECONDS = 300.0
HALF_OPEN_PROBE_TTL_SECONDS = 60.0

EWMA_ALPHA = 0.25
EWMA_SUCCESS_ALPHA = 0.15
HEALTH_LATENCY_BASELINE_MS = 1500.0
HEALTH_PERSIST_INTERVAL_SECONDS = 15.0

HEALTH_EXTRA_KEYS = frozenset({
    "weight",
    "weight_updated_at",
    "success_count",
    "error_count",
    "consecutive_failures",
    "ewma_latency_ms",
    "ewma_success_rate",
    "last_success_at",
    "health_updated_at",
    "circuit_state",
    "circuit_opened_at",
    "circuit_open_until",
    "circuit_trips",
})

_CIRCUIT_TRANSIENT_KEYS = (
    "consecutive_failures",
    "circuit_state",
    "circuit_opened_at",
    "circuit_open_until",
    "circuit_trips",
    "failure_reason",
    "rate_limit_reset_at",
)

# F6: Latency/error metrics stay tied to credential generation; daily_spend_* persists across rotation.
HEALTH_TELEMETRY_KEYS = (
    (HEALTH_EXTRA_KEYS - {"weight", "weight_updated_at"})
    | {"failure_reason", "rate_limit_reset_at"}
    | LATENCY_TELEMETRY_KEYS
)

_RECONCILE_HEALTH_KEYS = (
    "circuit_state",
    "circuit_opened_at",
    "circuit_open_until",
    "circuit_trips",
    "consecutive_failures",
    "success_count",
    "error_count",
    "ewma_latency_ms",
    "ewma_success_rate",
    "ewma_ttft_ms",
    "ewma_tps",
    "rate_limit_reset_at",
    "last_success_at",
    "health_updated_at",
)

_MULTI_KEY_SPLIT_RE = re.compile(r"[,;\r\n]+")
_SHARED_SWRR_LOCK = threading.Lock()
_SHARED_SWRR: dict[tuple[str, str], SmoothWeightedRR] = {}


def bound_credential(agent: Any) -> tuple[Optional[CredentialPool], Optional[str]]:
    """Use only the issuing row, never the pool's changing current selection."""
    return getattr(agent, "_credential_pool", None), getattr(agent, "_credential_pool_entry_id", None)


class CredentialPoolAdmissionError(RuntimeError):
    """Raised before dispatch when no pooled credential passes circuit/quota admission."""

    def __init__(self, message: str, *, retry_after: Optional[float] = None) -> None:
        super().__init__(message)
        self.status_code = 429
        self.retry_after = retry_after


def entry_token_fingerprint(entry: Any) -> Optional[str]:
    """Return fingerprint for *entry*'s live runtime secret first, else persisted ``secret_fingerprint``."""
    tok = getattr(entry, "runtime_api_key", None)
    if tok:
        return fingerprint_secret_value(tok)
    extra = getattr(entry, "extra", None)
    fp = extra.get("secret_fingerprint") if isinstance(extra, dict) else None
    return str(fp) if fp else None


@dataclass(frozen=True)
class CredentialHealthSnapshot:
    """Secret-free health and load-balancing telemetry for one pooled credential."""

    credential_id: str
    label: str
    auth_type: str
    source: str
    priority: int
    weight: int
    health_score: float
    circuit_state: str
    ewma_latency_ms: Optional[float]
    success_count: int
    error_count: int
    consecutive_failures: int
    request_count: int
    active_leases: int
    last_status: Optional[str]
    last_success_at: Optional[float]
    cooldown_remaining_s: float
    is_available: bool
    quota_group: Optional[str] = None
    rpm_limit: Optional[int] = None
    tpm_limit: Optional[int] = None
    daily_budget_usd: Optional[float] = None
    daily_spend_usd: float = 0.0
    ewma_tps: Optional[float] = None
    ewma_ttft_ms: Optional[float] = None
    admission_blocked_reason: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def entry_weight(entry: Any) -> int:
    """Return clamped positive integer weight ``[1, 100]`` for *entry* (default 1)."""
    extra = getattr(entry, "extra", None)
    raw = extra.get("weight", DEFAULT_CREDENTIAL_WEIGHT) if isinstance(extra, dict) else DEFAULT_CREDENTIAL_WEIGHT
    try:
        weight = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_CREDENTIAL_WEIGHT
    return max(MIN_CREDENTIAL_WEIGHT, min(MAX_CREDENTIAL_WEIGHT, weight))


def _as_int(extra: dict[str, Any], key: str, default: int = 0) -> int:
    try:
        return max(0, int(extra.get(key, default) or 0))
    except (TypeError, ValueError):
        return default


def _as_float(extra: dict[str, Any], key: str) -> Optional[float]:
    val = extra.get(key)
    if val is None:
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def effective_circuit_state(entry: Any, *, now: Optional[float] = None) -> str:
    """Return current circuit-breaker state, promoting expired ``open`` entries to ``half_open``."""
    extra = getattr(entry, "extra", None)
    if not isinstance(extra, dict):
        return CIRCUIT_CLOSED
    raw_state = str(extra.get("circuit_state") or CIRCUIT_CLOSED).strip().lower()
    if raw_state == CIRCUIT_OPEN:
        open_until = _as_float(extra, "circuit_open_until")
        cur_now = time.time() if now is None else now
        if open_until is not None and cur_now >= open_until:
            return CIRCUIT_HALF_OPEN
        return CIRCUIT_OPEN
    if raw_state == CIRCUIT_HALF_OPEN:
        return CIRCUIT_HALF_OPEN
    return CIRCUIT_CLOSED


def has_circuit_failure_state(entry: Any, *, now: Optional[float] = None) -> bool:
    """True when *entry* carries open/half-open circuit state or failure streaks."""
    extra = getattr(entry, "extra", None)
    if not isinstance(extra, dict):
        return False
    return (
        effective_circuit_state(entry, now=now) != CIRCUIT_CLOSED
        or _as_int(extra, "consecutive_failures") > 0
        or _as_int(extra, "circuit_trips") > 0
    )


def circuit_next_available_at(entries: list[Any], *, now: Optional[float] = None) -> list[float]:
    """Return future ``circuit_open_until`` timestamps for currently circuit-open entries."""
    cur_now = time.time() if now is None else now
    deadlines: list[float] = []
    for entry in entries:
        if effective_circuit_state(entry, now=cur_now) != CIRCUIT_OPEN:
            continue
        extra = getattr(entry, "extra", None)
        until = _as_float(extra, "circuit_open_until") if isinstance(extra, dict) else None
        if until is not None and until > cur_now:
            deadlines.append(until)
    return deadlines


def compute_health_score(
    entry: Any, *, now: Optional[float] = None, latency_baseline_ms: Optional[float] = None,
) -> float:
    """Compute composite normalized health score in ``[0.0, 1.0]``."""
    from agent.credential_pool import STATUS_DEAD, STATUS_EXHAUSTED, _exhausted_until

    cur_now = time.time() if now is None else now
    if getattr(entry, "last_status", None) == STATUS_DEAD:
        return 0.0
    if getattr(entry, "last_status", None) == STATUS_EXHAUSTED:
        until = _exhausted_until(entry)
        if until is None or cur_now < until:
            return 0.08
    circuit = effective_circuit_state(entry, now=cur_now)
    if circuit == CIRCUIT_OPEN:
        return 0.10
    if circuit == CIRCUIT_HALF_OPEN:
        return 0.45

    extra = getattr(entry, "extra", None)
    extra = extra if isinstance(extra, dict) else {}
    succ = _as_int(extra, "success_count")
    err = _as_int(extra, "error_count")
    consec = _as_int(extra, "consecutive_failures")
    ewma_ms = _as_float(extra, "ewma_ttft_ms")
    if ewma_ms is None:
        ewma_ms = _as_float(extra, "ewma_latency_ms")
    ewma_rate = _as_float(extra, "ewma_success_rate")

    # Prefer exponentially decayed success rate so recovered keys shed legacy errors over time.
    rate = max(0.0, min(1.0, ewma_rate)) if ewma_rate is not None else (succ + 2.0) / (succ + err + 2.0)
    streak_factor = 0.7 ** min(consec, 6)
    baseline = max(200.0, float(latency_baseline_ms) if latency_baseline_ms is not None else HEALTH_LATENCY_BASELINE_MS)
    latency_factor = 1.0
    if ewma_ms is not None and ewma_ms > baseline:
        excess = (ewma_ms - baseline) / (4.0 * baseline)
        latency_factor = 1.0 / (1.0 + excess)
    score = rate * streak_factor * latency_factor
    return round(max(0.05, min(1.0, score)), 4)


def updated_extra_on_success(
    extra: Optional[dict[str, Any]],
    *,
    latency_ms: Optional[float] = None,
    now: Optional[float] = None,
    started_at: Optional[float] = None,
) -> dict[str, Any]:
    """Return a copy of *extra* recording a successful request, guarding against stale completions."""
    updated = dict(extra or {})
    cur_now = time.time() if now is None else now
    updated["success_count"] = _as_int(updated, "success_count") + 1
    prev_rate = _as_float(updated, "ewma_success_rate")
    updated["ewma_success_rate"] = round(
        1.0 if prev_rate is None else (EWMA_SUCCESS_ALPHA + (1.0 - EWMA_SUCCESS_ALPHA) * prev_rate),
        4,
    )
    updated["last_success_at"] = cur_now
    updated["health_updated_at"] = cur_now
    opened_at = _as_float(updated, "circuit_opened_at")
    stale_against_circuit = started_at is not None and opened_at is not None and started_at < opened_at
    if not stale_against_circuit:
        updated["consecutive_failures"] = 0
        updated["circuit_state"] = CIRCUIT_CLOSED
        updated["circuit_trips"] = 0
        updated.pop("circuit_opened_at", None)
        updated.pop("circuit_open_until", None)
    if latency_ms is not None and latency_ms >= 0.0:
        prev = _as_float(updated, "ewma_latency_ms")
        updated["ewma_latency_ms"] = round(
            float(latency_ms) if prev is None else (EWMA_ALPHA * float(latency_ms) + (1.0 - EWMA_ALPHA) * prev),
            2,
        )
    return updated


def updated_extra_on_failure(
    extra: Optional[dict[str, Any]],
    *,
    now: Optional[float] = None,
    trip_circuit: bool = True,
) -> dict[str, Any]:
    """Return a copy of *extra* recording a request failure and tripping circuit when warranted."""
    updated = dict(extra or {})
    cur_now = time.time() if now is None else now
    updated["error_count"] = _as_int(updated, "error_count") + 1
    consec = _as_int(updated, "consecutive_failures") + 1
    updated["consecutive_failures"] = consec
    prev_rate = _as_float(updated, "ewma_success_rate")
    base_rate = 1.0 if prev_rate is None else prev_rate
    updated["ewma_success_rate"] = round((1.0 - EWMA_SUCCESS_ALPHA) * base_rate, 4)
    updated["health_updated_at"] = cur_now
    cur_state = str(updated.get("circuit_state") or CIRCUIT_CLOSED).strip().lower()
    open_until = _as_float(updated, "circuit_open_until")
    probing_half_open = cur_state == CIRCUIT_HALF_OPEN or (
        cur_state == CIRCUIT_OPEN and open_until is not None and cur_now >= open_until
    )
    if trip_circuit and (consec >= CIRCUIT_FAILURE_THRESHOLD or probing_half_open):
        trips = _as_int(updated, "circuit_trips") + 1
        backoff = min(CIRCUIT_OPEN_MAX_SECONDS, CIRCUIT_OPEN_BASE_SECONDS * (2 ** min(trips - 1, 4)))
        updated["circuit_trips"] = trips
        updated["circuit_state"] = CIRCUIT_OPEN
        updated["circuit_opened_at"] = cur_now
        updated["circuit_open_until"] = cur_now + backoff
    return updated


def cleared_circuit_extra(extra: Optional[dict[str, Any]]) -> dict[str, Any]:
    """Return *extra* cleared of circuit-breaker / failure-reason state while preserving weight."""
    return {k: v for k, v in (extra or {}).items() if k not in _CIRCUIT_TRANSIENT_KEYS}


def cleared_health_telemetry_extra(extra: Optional[dict[str, Any]]) -> dict[str, Any]:
    """Strip health/circuit telemetry on token rotation while keeping weight and identity metadata."""
    return {k: v for k, v in (extra or {}).items() if k not in HEALTH_TELEMETRY_KEYS}


def reconcile_health_extra(entry_extra: dict[str, Any], row: dict[str, Any]) -> dict[str, Any]:
    """Merge newer cross-process weight and health telemetry from disk *row* into *entry_extra*."""
    merged = dict(entry_extra)
    disk_w = row.get("weight")
    local_w_ts = _as_float(merged, "weight_updated_at") or 0.0
    disk_w_ts = _as_float(row, "weight_updated_at") or 0.0
    if disk_w is not None and (
        disk_w_ts > local_w_ts or (disk_w_ts == local_w_ts == 0.0 and "weight" not in merged)
    ):
        merged["weight"] = disk_w
        if "weight_updated_at" in row:
            merged["weight_updated_at"] = row["weight_updated_at"]

    local_l_ts = _as_float(merged, "limits_updated_at") or 0.0
    disk_l_ts = _as_float(row, "limits_updated_at") or 0.0
    limit_fields = ADMISSION_CONFIG_KEYS - {"limits_updated_at"}
    has_missing_limit = disk_l_ts == local_l_ts == 0.0 and any(k in row and k not in merged for k in limit_fields)
    if disk_l_ts > local_l_ts or has_missing_limit:
        for key in limit_fields:
            if key in row:
                merged[key] = row[key]
            elif disk_l_ts > local_l_ts:
                merged.pop(key, None)
        if "limits_updated_at" in row:
            merged["limits_updated_at"] = row["limits_updated_at"]

    cleared_ts = _as_float(row, "status_cleared_at") or 0.0
    local_h_ts = _as_float(merged, "health_updated_at") or 0.0
    disk_h_ts = _as_float(row, "health_updated_at") or 0.0
    if cleared_ts > local_h_ts and cleared_ts >= disk_h_ts:
        merged = cleared_circuit_extra(merged)
    local_ops = _as_int(merged, "success_count") + _as_int(merged, "error_count")
    disk_ops = _as_int(row, "success_count") + _as_int(row, "error_count")
    take_health = disk_h_ts > local_h_ts or (disk_h_ts == local_h_ts == 0.0 and disk_ops > local_ops)
    if take_health:
        for key in _RECONCILE_HEALTH_KEYS:
            if key in row:
                merged[key] = row[key]
            elif key in ("circuit_opened_at", "circuit_open_until", "rate_limit_reset_at"):
                merged.pop(key, None)
    reconcile_daily_spend_extra(merged, row)
    return merged


class SmoothWeightedRR:
    """Thread-safe Nginx-style Smooth Weighted Round-Robin selector over dynamic pools."""

    def __init__(self) -> None:
        self._currents: dict[str, int] = {}
        self._lock = threading.RLock()

    def peek(self, available: list[Any]) -> Any:
        """Return the entry ``advance`` would pick next without mutating state."""
        with self._lock:
            if len(available) <= 1:
                return available[0]
            best = available[0]
            best_score = self._currents.get(best.id, 0) + entry_weight(best)
            for entry in available[1:]:
                score = self._currents.get(entry.id, 0) + entry_weight(entry)
                if score > best_score:
                    best = entry
                    best_score = score
            return best

    def advance(self, available: list[Any], chosen_id: str) -> None:
        """Advance running SWRR weights for *available* after selecting *chosen_id*."""
        with self._lock:
            if not available:
                return
            total_weight = 0
            present_ids: set[str] = set()
            for entry in available:
                weight = entry_weight(entry)
                total_weight += weight
                present_ids.add(entry.id)
                self._currents[entry.id] = self._currents.get(entry.id, 0) + weight
            if chosen_id in present_ids:
                self._currents[chosen_id] -= total_weight
            for key in [k for k in self._currents if k not in present_ids]:
                del self._currents[key]


def shared_swrr(home_key: str, provider: str) -> SmoothWeightedRR:
    """Return process-shared SWRR state scoped by ``(hermes_home, provider)``."""
    key = (home_key, provider)
    with _SHARED_SWRR_LOCK:
        inst = _SHARED_SWRR.get(key)
        if inst is None:
            inst = SmoothWeightedRR()
            _SHARED_SWRR[key] = inst
        return inst


def reset_shared_swrr() -> None:
    """Clear shared SWRR cursors (for isolated tests)."""
    with _SHARED_SWRR_LOCK:
        _SHARED_SWRR.clear()


def _configured_circuit_fail_open(provider: str) -> bool:
    """Read optional ``config.yaml:credential_pool_circuit_fail_open`` setting."""
    try:
        from hermes_cli.config import load_config
        raw = load_config().get("credential_pool_circuit_fail_open")
    except (ImportError, OSError, ValueError, TypeError):
        return False
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, dict):
        return bool(raw.get(provider, raw.get("default", False)))
    return False


def init_pool_health_state(pool: Any, provider: str) -> None:
    """Initialize load-balancing, shared admission, circuit fail-open, and probe reservation fields."""
    home_key = str(get_hermes_home())
    pool._swrr = shared_swrr(home_key, provider)
    pool._half_open_probes = {}
    pool._last_health_persist_at = 0.0
    pool._allow_circuit_fail_open = _configured_circuit_fail_open(provider)
    pool._admission = shared_pool_admission(home_key, provider)


def split_multi_api_keys(raw: Optional[str]) -> list[str]:
    """Split comma/semicolon/newline-separated API keys, trimming blanks and exact duplicates."""
    if not raw or not isinstance(raw, str):
        return []
    seen: set[str] = set()
    keys: list[str] = []
    for part in _MULTI_KEY_SPLIT_RE.split(raw):
        token = part.strip()
        if token and token not in seen:
            seen.add(token)
            keys.append(token)
    return keys


def plural_env_var_names(env_vars: list[str]) -> list[str]:
    """Return plural ``*_API_KEYS`` candidate env var names derived from single ``*_API_KEY`` vars."""
    names: list[str] = []
    seen: set[str] = set()
    for base in env_vars:
        if base.endswith("_KEY"):
            plural = f"{base}S"
            if plural not in seen:
                seen.add(plural)
                names.append(plural)
    return names


def _migrate_positional_env_row(seed: Any, plural_var: str, full_fp: str, target_source: str) -> None:
    """Re-key legacy positional ``env:VAR[idx]`` rows to stable fingerprint sources on upgrade."""
    from dataclasses import replace

    if not full_fp or any(getattr(e, "source", "") == target_source for e in seed.entries):
        return
    legacy_prefix = f"env:{plural_var}["
    for idx, entry in enumerate(seed.entries):
        if entry.source.startswith(legacy_prefix) and entry.extra.get("secret_fingerprint") == full_fp:
            seed.entries[idx] = replace(entry, source=target_source)
            seed.changed = True
            return


def seed_plural_env_entries(
    seed: Any,
    env_vars: list[str],
    *,
    get_env: Callable[[str], str],
    base_url_for: Callable[[str, str], str],
    payload_for: Callable[[str, str, str], dict[str, Any]],
    on_seeded: Optional[Callable[[str], None]] = None,
) -> None:
    """Seed one pool entry per token in ``*_API_KEYS`` env vars keyed by stable secret fingerprint."""
    for plural_var in plural_env_var_names(env_vars):
        raw = get_env(plural_var)
        for token in split_multi_api_keys(raw):
            full_fp = fingerprint_secret_value(token) or ""
            short_fp = full_fp[:12] if full_fp else str(abs(hash(token)))[:12]
            source = f"env:{plural_var}:{short_fp}"
            _migrate_positional_env_row(seed, plural_var, full_fp, source)
            payload = payload_for(plural_var, token, base_url_for(plural_var, token))
            payload["label"] = f"{plural_var}#{short_fp[:6]}"
            changed = seed.upsert(source, payload)
            if changed and on_seeded is not None:
                on_seeded(plural_var)


def seed_single_and_plural_env(
    seed: Any,
    env_vars: list[str],
    *,
    get_env: Callable[[str], str],
    base_url_for: Callable[[str, str], str],
    payload_for: Callable[[str, str, str], dict[str, Any]],
    on_seeded: Optional[Callable[[str], None]] = None,
) -> None:
    """Seed single/numbered ``*env_vars*`` and any plural ``*_API_KEYS`` siblings."""
    for env_var in env_vars:
        token = get_env(env_var)
        if token:
            changed = seed.upsert(f"env:{env_var}", payload_for(env_var, token, base_url_for(env_var, token)))
            if changed and on_seeded is not None:
                on_seeded(env_var)
    seed_plural_env_entries(
        seed,
        env_vars,
        get_env=get_env,
        base_url_for=base_url_for,
        payload_for=payload_for,
        on_seeded=on_seeded,
    )


def filter_circuit_open(
    available: list[Any],
    *,
    now: Optional[float] = None,
    allow_fail_open: bool = False,
    half_open_probes: Optional[dict[str, float]] = None,
) -> list[Any]:
    """Exclude open circuits and already-probing half-open entries; fail open only when opted in."""
    if not available:
        return available
    cur_now = time.time() if now is None else now
    if half_open_probes is not None:
        expired = [cid for cid, ts in half_open_probes.items() if (cur_now - ts) > HALF_OPEN_PROBE_TTL_SECONDS]
        for cid in expired:
            half_open_probes.pop(cid, None)

    usable: list[Any] = []
    half_open_all: list[Any] = []
    for entry in available:
        state = effective_circuit_state(entry, now=cur_now)
        if state == CIRCUIT_CLOSED:
            usable.append(entry)
        elif state == CIRCUIT_HALF_OPEN:
            half_open_all.append(entry)
            if half_open_probes is None or entry.id not in half_open_probes:
                usable.append(entry)
    if usable:
        return usable
    if not allow_fail_open:
        return []
    if half_open_all:
        return half_open_all

    def _open_until(entry: Any) -> float:
        extra = getattr(entry, "extra", None)
        val = _as_float(extra, "circuit_open_until") if isinstance(extra, dict) else None
        return val if val is not None else float("inf")

    min_until = min(_open_until(e) for e in available)
    return [e for e in available if _open_until(e) == min_until]


def reserve_probe_if_half_open(
    half_open_probes: dict[str, float], entry: Any, *, now: Optional[float] = None,
) -> None:
    """Record an exclusive half-open recovery probe lease when selecting a half-open entry."""
    cur_now = time.time() if now is None else now
    if effective_circuit_state(entry, now=cur_now) == CIRCUIT_HALF_OPEN:
        half_open_probes[entry.id] = cur_now


def _budget_pressure(entries: list[Any], now: float) -> dict[str, float]:
    """Compare UTC spend fractions only when every group has an explicit limit."""
    spent: dict[tuple[str, str], float] = {}
    limits: dict[tuple[str, str], float] = {}
    groups = {}
    for entry in entries:
        group = entry_quota_group(entry)
        limit = entry_daily_budget_usd(entry)
        if not group and limit is None:
            return {}  # Only grouped credentials can inherit a sibling's limit.
        key = ("group", group) if group else ("entry", entry.id)
        groups[entry.id] = key
        spent[key] = spent.get(key, 0.0) + entry_daily_spend_usd(entry, now=now)
        if limit is not None:
            limits[key] = min(limits.get(key, limit), limit)
    if len(limits) != len(spent):
        return {}
    return {entry_id: spent[key] / limits[key] for entry_id, key in groups.items()}


def _health_aware_sort_key(
    entry: Any, *, now: float, peer_baseline: float, eff_leases: dict[str, int], pressure: float,
) -> tuple[float, float, float, float, int, int]:
    """Composite routing key: squared health times capped weight boost over shared active leases."""
    health = compute_health_score(entry, now=now, latency_baseline_ms=peer_baseline)
    weight_boost = 1.0 + math.log2(entry_weight(entry))
    routing_score = (health * health) * weight_boost / (1.0 + eff_leases.get(entry.id, 0))
    extra = entry.extra if isinstance(getattr(entry, "extra", None), dict) else {}
    eff_lat = _as_float(extra, "ewma_ttft_ms") or _as_float(extra, "ewma_latency_ms") or 0.0
    eff_tps = _as_float(extra, "ewma_tps") or 0.0
    return (
        routing_score,
        -pressure,
        -eff_lat,
        eff_tps,
        -int(getattr(entry, "request_count", 0) or 0),
        -int(getattr(entry, "priority", 0) or 0),
    )


def select_weighted_or_health(
    strategy: str,
    available: list[Any],
    swrr: SmoothWeightedRR,
    active_leases: dict[str, int],
    *,
    all_entries: Optional[list[Any]] = None,
) -> Any:
    """Select an entry for ``weighted_round_robin``, ``health_aware``, or ``least_inflight``."""
    from agent.credential_pool import (
        STRATEGY_HEALTH_AWARE,
        STRATEGY_LEAST_INFLIGHT,
        STRATEGY_WEIGHTED_ROUND_ROBIN,
    )

    if strategy == STRATEGY_WEIGHTED_ROUND_ROBIN:
        return swrr.peek(available)
    if len(available) <= 1:
        return None
    eff_leases = group_active_leases(all_entries or available, active_leases)
    if strategy == STRATEGY_HEALTH_AWARE:
        now = time.time()
        pressure = _budget_pressure(all_entries or available, now)
        peer_latencies = [
            lat for e in available
            if (lat := (_as_float(e.extra, "ewma_ttft_ms") or _as_float(e.extra, "ewma_latency_ms"))) is not None
            and lat > 0
        ]
        peer_baseline = statistics.median(peer_latencies) if len(peer_latencies) >= 2 else HEALTH_LATENCY_BASELINE_MS
        return max(
            available,
            key=lambda e: _health_aware_sort_key(
                e, now=now, peer_baseline=peer_baseline, eff_leases=eff_leases,
                pressure=pressure.get(e.id, 0.0),
            ),
        )
    if strategy == STRATEGY_LEAST_INFLIGHT:
        now = time.time()
        return min(
            available,
            key=lambda e: (
                eff_leases.get(e.id, 0) / entry_weight(e),
                -compute_health_score(e, now=now),
                int(getattr(e, "request_count", 0) or 0),
                int(getattr(e, "priority", 0) or 0),
            ),
        )
    return None


def reserve_pool_admission(pool: Any, entry: Any, *, estimated_tokens: int = 0) -> str:
    """Atomically reserve pre-dispatch admission capacity and remember it for this thread."""
    res_id = get_pool_admission(pool).reserve(
        entry.id,
        estimated_tokens=estimated_tokens,
        quota_group=entry_quota_group(entry),
    )
    pool.__dict__.setdefault("_last_reservations", {})[threading.get_ident()] = (entry.id, res_id)
    return res_id


def pool_next_available_at(
    pool: Any, scoped_entries: list[Any], *, model: Optional[str] = None, now: Optional[float] = None,
) -> Optional[float]:
    """Return earliest recovery timestamp across *scoped_entries* using max active block per entry."""
    from agent.credential_pool import STATUS_DEAD, STATUS_EXHAUSTED, _exhausted_until
    from agent.credential_pool_model_cooldowns import model_cooldown_until

    cur_now = time.time() if now is None else now
    all_entries = list(pool._entries)
    sole = pool._is_sole_credential()
    admission = get_pool_admission(pool)
    group_cooldowns = quota_group_cooldown_until(all_entries, sole_credential=sole, now=cur_now)
    per_entry_ready: list[float] = []
    for entry in scoped_entries:
        if entry.last_status == STATUS_DEAD:
            continue
        deadlines: list[float] = []
        if entry.last_status == STATUS_EXHAUSTED:
            until = _exhausted_until(entry, sole_credential=sole)
            if until is not None and until > cur_now:
                deadlines.append(until)
        if (mc := model_cooldown_until(entry, model)) is not None and mc > cur_now:
            deadlines.append(mc)
        if effective_circuit_state(entry, now=cur_now) == CIRCUIT_OPEN:
            co = _as_float(entry.extra, "circuit_open_until") if isinstance(entry.extra, dict) else None
            if co is not None and co > cur_now:
                deadlines.append(co)
        _reason, adm_until = admission.blocked_reason_and_until(
            entry, group_cooldowns=group_cooldowns, all_entries=all_entries, now=cur_now,
        )
        if adm_until is not None and adm_until > cur_now:
            deadlines.append(adm_until)
        if deadlines:
            per_entry_ready.append(max(deadlines))
    return min(per_entry_ready) if per_entry_ready else None


def build_health_snapshots(
    entries: list[Any],
    *,
    available_ids: set[str],
    active_leases: dict[str, int],
    sole_credential: bool,
    admission: Optional[PoolAdmissionState] = None,
    now: Optional[float] = None,
) -> list[CredentialHealthSnapshot]:
    """Build secret-free :class:`CredentialHealthSnapshot` rows for every entry."""
    from agent.credential_pool import STATUS_EXHAUSTED, _exhausted_until

    cur_now = time.time() if now is None else now
    group_cooldowns = (
        quota_group_cooldown_until(entries, sole_credential=sole_credential, now=cur_now)
        if admission is not None else {}
    )
    snapshots: list[CredentialHealthSnapshot] = []
    for entry in entries:
        extra = entry.extra if isinstance(getattr(entry, "extra", None), dict) else {}
        cooldown_left = 0.0
        if getattr(entry, "last_status", None) == STATUS_EXHAUSTED:
            until = _exhausted_until(entry, sole_credential=sole_credential)
            if until is not None and until > cur_now:
                cooldown_left = round(until - cur_now, 2)
        blocked_reason = (
            admission.blocked_reason_and_until(
                entry, group_cooldowns=group_cooldowns, all_entries=entries, now=cur_now
            )[0]
            if admission is not None else None
        )
        rpm_lim, tpm_lim, bud_usd = effective_group_limits(entry, entries)
        snapshots.append(
            CredentialHealthSnapshot(
                credential_id=entry.id,
                label=entry.label,
                auth_type=entry.auth_type,
                source=entry.source,
                priority=entry.priority,
                weight=entry_weight(entry),
                health_score=compute_health_score(entry, now=cur_now),
                circuit_state=effective_circuit_state(entry, now=cur_now),
                ewma_latency_ms=_as_float(extra, "ewma_latency_ms"),
                success_count=_as_int(extra, "success_count"),
                error_count=_as_int(extra, "error_count"),
                consecutive_failures=_as_int(extra, "consecutive_failures"),
                request_count=int(getattr(entry, "request_count", 0) or 0),
                active_leases=int(active_leases.get(entry.id, 0)),
                last_status=getattr(entry, "last_status", None),
                last_success_at=_as_float(extra, "last_success_at"),
                cooldown_remaining_s=cooldown_left,
                is_available=entry.id in available_ids,
                quota_group=entry_quota_group(entry),
                rpm_limit=rpm_lim,
                tpm_limit=tpm_lim,
                daily_budget_usd=bud_usd,
                daily_spend_usd=round(entry_daily_spend_usd(entry, now=cur_now), 6),
                ewma_tps=_as_float(extra, "ewma_tps"),
                ewma_ttft_ms=_as_float(extra, "ewma_ttft_ms"),
                admission_blocked_reason=blocked_reason,
            )
        )
    return snapshots


class CredentialPoolHealthMixin:
    """Health telemetry, circuit-breaker recording, runtime strategy control, and atomic leases."""

    def set_strategy(self: CredentialPool, strategy: str) -> str:
        """Validate and update the pool's active selection strategy in memory."""
        from agent.credential_pool import SUPPORTED_POOL_STRATEGIES

        normalized = str(strategy or "").strip().lower()
        if normalized not in SUPPORTED_POOL_STRATEGIES:
            supported = ", ".join(sorted(SUPPORTED_POOL_STRATEGIES))
            raise ValueError(f"Unsupported pool strategy {strategy!r}; expected one of: {supported}")
        with self._lock:
            self._strategy = normalized
            return self._strategy

    def set_circuit_fail_open(self: CredentialPool, enabled: bool) -> bool:
        """Configure whether open circuits fall open when no closed/half-open credential remains."""
        with self._lock:
            self._allow_circuit_fail_open = bool(enabled)
            return self._allow_circuit_fail_open

    def record_success(
        self: CredentialPool,
        credential_id: Optional[str] = None,
        *,
        latency_ms: Optional[float] = None,
        persist: Optional[bool] = None,
        started_at: Optional[float] = None,
        token_fingerprint: Optional[str] = None,
    ) -> Any:
        """Record a successful response, closing circuits unless a newer failure superseded it."""
        with self._lock:
            target_id = credential_id or self._current_id
            entry = self._find(lambda e: e.id == target_id) if target_id else None
            if entry is None:
                return None
            if token_fingerprint is not None:
                cur_fp = entry_token_fingerprint(entry)
                if cur_fp and cur_fp != token_fingerprint:
                    return entry
            prev_extra = entry.extra if isinstance(entry.extra, dict) else {}
            prev_circuit = effective_circuit_state(entry)
            prev_consec = _as_int(prev_extra, "consecutive_failures")
            prev_succ = _as_int(prev_extra, "success_count")
            updated_extra = updated_extra_on_success(prev_extra, latency_ms=latency_ms, started_at=started_at)
            if updated_extra.get("circuit_state") == CIRCUIT_CLOSED and isinstance(
                probes := getattr(self, "_half_open_probes", None), dict
            ):
                probes.pop(entry.id, None)
            should_persist = persist
            if should_persist is None:
                mono_now = time.monotonic()
                last_persist = getattr(self, "_last_health_persist_at", 0.0)
                recovered = prev_circuit != CIRCUIT_CLOSED or prev_consec > 0 or prev_succ == 0
                should_persist = recovered or (mono_now - last_persist) >= HEALTH_PERSIST_INTERVAL_SECONDS
            adopted = self._adopt(entry, persist=bool(should_persist), extra=updated_extra)
            if should_persist:
                self._last_health_persist_at = time.monotonic()
            return adopted

    def record_failure(
        self: CredentialPool,
        credential_id: Optional[str] = None,
        *,
        status_code: Optional[int] = None,
        error_reason: Optional[str] = None,
        persist: bool = False,
        trip_circuit: bool = True,
        started_at: Optional[float] = None,
        token_fingerprint: Optional[str] = None,
    ) -> Any:
        """Record a request failure, ignoring stale pre-rotation or pre-reset completions."""
        with self._lock:
            target_id = credential_id or self._current_id
            entry = self._find(lambda e: e.id == target_id) if target_id else None
            if entry is None:
                return None
            if token_fingerprint is not None:
                cur_fp = entry_token_fingerprint(entry)
                if cur_fp and cur_fp != token_fingerprint:
                    return entry
            if started_at is not None and entry.status_cleared_at and started_at < entry.status_cleared_at:
                return entry
            if isinstance(probes := getattr(self, "_half_open_probes", None), dict):
                probes.pop(entry.id, None)
            updated_extra = updated_extra_on_failure(entry.extra, trip_circuit=trip_circuit)
            fields_to_set: dict[str, Any] = {"extra": updated_extra}
            if status_code is not None:
                fields_to_set["last_error_code"] = status_code
            if error_reason is not None:
                fields_to_set["last_error_reason"] = error_reason
            return self._adopt(entry, persist=persist, **fields_to_set)

    def select_and_lease(
        self: CredentialPool, *, model: Optional[str] = None, endpoint_url: Optional[str] = None,
    ) -> tuple[Any, Optional[str]]:
        """Atomically select a credential, advance its counter, and reserve an active concurrency lease."""
        entry, pending_refresh = self._select_under_lock(model=model, endpoint_url=endpoint_url, acquire_lease=True)
        if pending_refresh:
            self._refresh_pending_entries(pending_refresh)
            if entry is None:
                entry, _ = self._select_under_lock(model=model, endpoint_url=endpoint_url, acquire_lease=True)
        if entry is not None:
            self._unmatched_rotation_streak = 0
        return entry, (entry.id if entry is not None else None)

    @contextmanager
    def leased_select(
        self: CredentialPool, *, model: Optional[str] = None, endpoint_url: Optional[str] = None,
    ) -> Iterator[Any]:
        """Context manager atomically selecting a credential with an active lease released on exit."""
        entry, lease_id = self.select_and_lease(model=model, endpoint_url=endpoint_url)
        try:
            yield entry
        finally:
            if lease_id is not None:
                self.release_lease(lease_id)

    def consume_last_reservation(self: CredentialPool, credential_id: Optional[str] = None) -> Optional[str]:
        """Pop the current thread's latest pre-dispatch admission reservation id if it matches."""
        with self._lock:
            table = getattr(self, "_last_reservations", None)
            if not isinstance(table, dict):
                return None
            rec = table.get(threading.get_ident())
            if rec is None or (credential_id is not None and rec[0] != credential_id):
                return None
            table.pop(threading.get_ident(), None)
            return rec[1]

    def record_usage(
        self: CredentialPool,
        credential_id: Optional[str] = None,
        *,
        tokens: int = 0,
        output_tokens: int = 0,
        cost_usd: float = 0.0,
        duration_s: Optional[float] = None,
        ttft_ms: Optional[float] = None,
        rate_limit_state: Any = None,
        reservation_id: Optional[str] = None,
        persist: Optional[bool] = None,
    ) -> Any:
        """Reconcile admission usage/header resets and persist UTC daily spend, TTFT, and TPS EWMA."""
        with self._lock:
            target_id = credential_id or self._current_id
            entry = self._find(lambda e: e.id == target_id) if target_id else None
            if entry is None:
                return None
            cur_now = time.time()
            group = entry_quota_group(entry)
            hdr_reset = get_pool_admission(self).reconcile(
                entry.id,
                reservation_id=reservation_id,
                actual_tokens=tokens,
                quota_group=group,
                rate_limit_state=rate_limit_state,
                now=cur_now,
            )
            has_usage_metrics = cost_usd > 0.0 or output_tokens > 0 or ttft_ms is not None
            if not has_usage_metrics and hdr_reset is None:
                return entry
            eff_budget = effective_group_limits(entry, list(self._entries))[2]
            updated_extra = (
                updated_extra_on_usage(
                    entry.extra,
                    cost_usd=cost_usd,
                    output_tokens=output_tokens,
                    duration_s=duration_s,
                    ttft_ms=ttft_ms,
                    now=cur_now,
                )
                if has_usage_metrics else dict(entry.extra)
            )
            hdr_persisted = False
            if hdr_reset is not None and hdr_reset > (_as_float(updated_extra, "rate_limit_reset_at") or 0.0):
                updated_extra["rate_limit_reset_at"] = round(hdr_reset, 3)
                updated_extra["health_updated_at"] = cur_now
                hdr_persisted = True
            if persist is None:
                # Short-lived workers may exit before the next telemetry flush.
                budget_charge = eff_budget is not None and cost_usd > 0.0
                last_persist = getattr(self, "_last_health_persist_at", 0.0)
                should_persist = (
                    hdr_persisted
                    or budget_charge
                    or (time.monotonic() - last_persist) >= HEALTH_PERSIST_INTERVAL_SECONDS
                )
            else:
                should_persist = bool(persist)
            adopted = self._adopt(entry, persist=should_persist, extra=updated_extra)
            if should_persist:
                self._last_health_persist_at = time.monotonic()
            return adopted

    def health_snapshots(self: CredentialPool, *, model: Optional[str] = None) -> list[CredentialHealthSnapshot]:
        """Return secret-free health telemetry snapshots without mutating or persisting pool state."""
        with self._lock:
            sole = self._is_sole_credential()
            available, _ = self._available_entries(clear_expired=False, refresh=False, model=model, read_only=True)
            usable = filter_circuit_open(
                available,
                allow_fail_open=bool(getattr(self, "_allow_circuit_fail_open", False)),
                half_open_probes=self.__dict__.setdefault("_half_open_probes", {}),
            )
            admission = get_pool_admission(self)
            usable = admission.filter_admitted(usable, all_entries=list(self._entries), sole_credential=sole)
            return build_health_snapshots(
                list(self._entries),
                available_ids={e.id for e in usable},
                active_leases=dict(self._active_leases),
                sole_credential=sole,
                admission=admission,
            )

    @contextmanager
    def lease(self: CredentialPool, credential_id: Optional[str] = None) -> Iterator[Optional[str]]:
        """Context manager acquiring and always releasing a soft concurrency lease."""
        leased_id = self.acquire_lease(credential_id)
        try:
            yield leased_id
        finally:
            if leased_id is not None:
                self.release_lease(leased_id)
