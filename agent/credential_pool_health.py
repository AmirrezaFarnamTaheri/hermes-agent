"""Health scoring, circuit breaker, smooth weighted load balancing, and multi-key seeding helpers."""

from __future__ import annotations

import logging
import re
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from typing import Any, Callable, Iterator, Optional, TYPE_CHECKING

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

EWMA_ALPHA = 0.25
HEALTH_LATENCY_BASELINE_MS = 1500.0

HEALTH_EXTRA_KEYS = frozenset({
    "weight",
    "success_count",
    "error_count",
    "consecutive_failures",
    "ewma_latency_ms",
    "last_success_at",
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
)

_MULTI_KEY_SPLIT_RE = re.compile(r"[,;\r\n]+")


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
        num = float(val)
    except (TypeError, ValueError):
        return None
    return num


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


def compute_health_score(entry: Any, *, now: Optional[float] = None) -> float:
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
    ewma_ms = _as_float(extra, "ewma_latency_ms")

    # Laplace smoothing keeps brand-new entries near 1.0 until errors accumulate.
    rate = (succ + 2.0) / (succ + err + 2.0)
    streak_factor = 0.7 ** min(consec, 6)
    latency_factor = 1.0
    if ewma_ms is not None and ewma_ms > HEALTH_LATENCY_BASELINE_MS:
        excess = (ewma_ms - HEALTH_LATENCY_BASELINE_MS) / (4.0 * HEALTH_LATENCY_BASELINE_MS)
        latency_factor = 1.0 / (1.0 + excess)
    score = rate * streak_factor * latency_factor
    return round(max(0.05, min(1.0, score)), 4)


def updated_extra_on_success(
    extra: Optional[dict[str, Any]],
    *,
    latency_ms: Optional[float] = None,
    now: Optional[float] = None,
) -> dict[str, Any]:
    """Return a copy of *extra* recording a successful request and closing any open circuit."""
    updated = dict(extra or {})
    cur_now = time.time() if now is None else now
    updated["success_count"] = _as_int(updated, "success_count") + 1
    updated["consecutive_failures"] = 0
    updated["last_success_at"] = cur_now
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


class SmoothWeightedRR:
    """Nginx-style Smooth Weighted Round-Robin selector over dynamic available pools."""

    def __init__(self) -> None:
        self._currents: dict[str, int] = {}

    def peek(self, available: list[Any]) -> Any:
        """Return the entry ``advance`` would pick next without mutating state."""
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
        stale = [key for key in self._currents if key not in present_ids]
        for key in stale:
            del self._currents[key]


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


def seed_plural_env_entries(
    seed: Any,
    env_vars: list[str],
    *,
    get_env: Callable[[str], str],
    base_url_for: Callable[[str, str], str],
    payload_for: Callable[[str, str, str], dict[str, Any]],
    on_seeded: Optional[Callable[[str], None]] = None,
) -> None:
    """Seed one pool entry per token found in plural ``*_API_KEYS`` env vars."""
    for plural_var in plural_env_var_names(env_vars):
        raw = get_env(plural_var)
        tokens = split_multi_api_keys(raw)
        for idx, token in enumerate(tokens, start=1):
            base_url = base_url_for(plural_var, token)
            payload = payload_for(plural_var, token, base_url)
            payload["label"] = f"{plural_var}#{idx}"
            changed = seed.upsert(f"env:{plural_var}[{idx}]", payload)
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


def filter_circuit_open(available: list[Any], *, now: Optional[float] = None) -> list[Any]:
    """Exclude open-circuit entries when closed or half-open alternatives exist."""
    if len(available) <= 1:
        return available
    cur_now = time.time() if now is None else now
    usable = [e for e in available if effective_circuit_state(e, now=cur_now) != CIRCUIT_OPEN]
    if usable:
        return usable
    # Never deadlock a pool when all non-exhausted entries are circuit-open: prefer earliest reopen.
    def _open_until(entry: Any) -> float:
        extra = getattr(entry, "extra", None)
        val = _as_float(extra, "circuit_open_until") if isinstance(extra, dict) else None
        return val if val is not None else float("inf")

    min_until = min(_open_until(e) for e in available)
    return [e for e in available if _open_until(e) == min_until]


def select_weighted_or_health(
    strategy: str,
    available: list[Any],
    swrr: SmoothWeightedRR,
    active_leases: dict[str, int],
) -> Any:
    """Select an entry for ``weighted_round_robin``, ``health_aware``, or ``least_inflight``."""
    from agent.credential_pool import (
        STRATEGY_HEALTH_AWARE,
        STRATEGY_LEAST_INFLIGHT,
        STRATEGY_WEIGHTED_ROUND_ROBIN,
    )

    if strategy == STRATEGY_WEIGHTED_ROUND_ROBIN:
        return swrr.peek(available)
    if strategy == STRATEGY_HEALTH_AWARE and len(available) > 1:
        now = time.time()
        return max(
            available,
            key=lambda e: (
                compute_health_score(e, now=now) * entry_weight(e) / (1.0 + active_leases.get(e.id, 0)),
                -(_as_float(e.extra, "ewma_latency_ms") or 0.0),
                -int(getattr(e, "request_count", 0) or 0),
                -int(getattr(e, "priority", 0) or 0),
            ),
        )
    if strategy == STRATEGY_LEAST_INFLIGHT and len(available) > 1:
        now = time.time()
        return min(
            available,
            key=lambda e: (
                active_leases.get(e.id, 0) / entry_weight(e),
                -compute_health_score(e, now=now),
                int(getattr(e, "request_count", 0) or 0),
                int(getattr(e, "priority", 0) or 0),
            ),
        )
    return None


def build_health_snapshots(
    entries: list[Any],
    *,
    available_ids: set[str],
    active_leases: dict[str, int],
    sole_credential: bool,
    now: Optional[float] = None,
) -> list[CredentialHealthSnapshot]:
    """Build secret-free :class:`CredentialHealthSnapshot` rows for every entry."""
    from agent.credential_pool import STATUS_EXHAUSTED, _exhausted_until

    cur_now = time.time() if now is None else now
    snapshots: list[CredentialHealthSnapshot] = []
    for entry in entries:
        extra = entry.extra if isinstance(getattr(entry, "extra", None), dict) else {}
        cooldown_left = 0.0
        if getattr(entry, "last_status", None) == STATUS_EXHAUSTED:
            until = _exhausted_until(entry, sole_credential=sole_credential)
            if until is not None and until > cur_now:
                cooldown_left = round(until - cur_now, 2)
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
            )
        )
    return snapshots


class CredentialPoolHealthMixin:
    """Health telemetry, circuit-breaker recording, runtime strategy control, and context-managed leases."""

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

    def record_success(
        self: CredentialPool,
        credential_id: Optional[str] = None,
        *,
        latency_ms: Optional[float] = None,
        persist: bool = False,
    ) -> Any:
        """Record a successful upstream response (latency EWMA + reset consecutive failures/circuit)."""
        with self._lock:
            target_id = credential_id or self._current_id
            entry = self._find(lambda e: e.id == target_id) if target_id else None
            if entry is None:
                return None
            updated_extra = updated_extra_on_success(entry.extra, latency_ms=latency_ms)
            return self._adopt(entry, persist=persist, extra=updated_extra)

    def record_failure(
        self: CredentialPool,
        credential_id: Optional[str] = None,
        *,
        status_code: Optional[int] = None,
        error_reason: Optional[str] = None,
        persist: bool = False,
        trip_circuit: bool = True,
    ) -> Any:
        """Record a request failure without necessarily benching cooldown TTL (trips circuit after threshold)."""
        with self._lock:
            target_id = credential_id or self._current_id
            entry = self._find(lambda e: e.id == target_id) if target_id else None
            if entry is None:
                return None
            updated_extra = updated_extra_on_failure(entry.extra, trip_circuit=trip_circuit)
            fields_to_set: dict[str, Any] = {"extra": updated_extra}
            if status_code is not None:
                fields_to_set["last_error_code"] = status_code
            if error_reason is not None:
                fields_to_set["last_error_reason"] = error_reason
            return self._adopt(entry, persist=persist, **fields_to_set)

    def health_snapshots(self: CredentialPool, *, model: Optional[str] = None) -> list[CredentialHealthSnapshot]:
        """Return secret-free health telemetry snapshots for all credentials in this pool."""
        with self._lock:
            available, _ = self._available_entries(clear_expired=False, refresh=False, model=model)
            return build_health_snapshots(
                list(self._entries),
                available_ids={e.id for e in available},
                active_leases=dict(self._active_leases),
                sole_credential=self._is_sole_credential(),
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
