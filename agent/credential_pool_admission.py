"""Quota-group capacity sharing, RPM/TPM/budget admission control, and usage telemetry."""

from __future__ import annotations

import math
import re
import threading
import time
from collections import deque
from datetime import UTC, datetime, timedelta
from typing import Any, Optional

QUOTA_GROUP_MAX_LEN = 64
ADMISSION_WINDOW_SECONDS = 60.0

ADMISSION_CONFIG_KEYS = frozenset({
    "quota_group",
    "rpm_limit",
    "tpm_limit",
    "daily_budget_usd",
    "limits_updated_at",
})
USAGE_TELEMETRY_KEYS = frozenset({
    "daily_spend_usd",
    "daily_spend_day",
    "ewma_ttft_ms",
    "ewma_tps",
})

_QUOTA_GROUP_RE = re.compile(r"^[A-Za-z0-9._:@/-]{1,64}$")
_SHARED_QUOTA_COOLDOWN_KINDS = frozenset({"throttle", "rate_limit", "quota", "billing", "overloaded"})
_SHARED_QUOTA_REASON_TOKENS = ("rate_limit", "quota", "billing", "credit", "overloaded", "throttle")


def normalize_quota_group(raw: Any) -> Optional[str]:
    """Validate and normalize an optional ``quota_group`` identifier."""
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    if len(text) > QUOTA_GROUP_MAX_LEN or not _QUOTA_GROUP_RE.match(text):
        raise ValueError(
            f"Invalid quota_group {raw!r}; use 1..{QUOTA_GROUP_MAX_LEN} chars from [A-Za-z0-9._:@/-]."
        )
    return text


def _entry_extra(entry: Any) -> dict[str, Any]:
    extra = getattr(entry, "extra", None)
    return extra if isinstance(extra, dict) else {}


def entry_quota_group(entry: Any) -> Optional[str]:
    """Return normalized ``quota_group`` from *entry.extra*, or ``None``."""
    raw = _entry_extra(entry).get("quota_group")
    if raw is None:
        return None
    text = str(raw).strip()
    return text or None


def entry_limit_int(entry: Any, key: str) -> Optional[int]:
    """Return positive integer admission limit (*rpm_limit* / *tpm_limit*) or ``None``."""
    val = _entry_extra(entry).get(key)
    if val is None or isinstance(val, bool):
        return None
    try:
        parsed = int(val)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def entry_daily_budget_usd(entry: Any) -> Optional[float]:
    """Return positive finite ``daily_budget_usd`` or ``None``."""
    val = _entry_extra(entry).get("daily_budget_usd")
    if val is None or isinstance(val, bool):
        return None
    try:
        parsed = float(val)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) and parsed > 0.0 else None


def utc_day_str(now: Optional[float] = None) -> str:
    """Return ``YYYY-MM-DD`` for *now* in UTC."""
    cur = time.time() if now is None else now
    return datetime.fromtimestamp(cur, tz=UTC).strftime("%Y-%m-%d")


def next_utc_midnight(now: Optional[float] = None) -> float:
    """Return epoch seconds of the next UTC ``00:00:00`` rollover after *now*."""
    cur = time.time() if now is None else now
    dt = datetime.fromtimestamp(cur, tz=UTC)
    nxt = datetime(dt.year, dt.month, dt.day, tzinfo=UTC) + timedelta(days=1)
    return nxt.timestamp()


def entry_daily_spend_usd(entry: Any, *, now: Optional[float] = None) -> float:
    """Return accumulated UTC today's spend in USD, resetting to ``0.0`` across UTC midnight."""
    extra = _entry_extra(entry)
    if str(extra.get("daily_spend_day") or "") != utc_day_str(now):
        return 0.0
    try:
        spend = float(extra.get("daily_spend_usd") or 0.0)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, spend) if math.isfinite(spend) else 0.0


def _is_shared_quota_cooldown(entry: Any) -> bool:
    """True when exhaustion reflects shared quota/rate-limit/billing rather than a key-specific auth fault."""
    from agent.credential_pool import STATUS_EXHAUSTED

    if getattr(entry, "last_status", None) != STATUS_EXHAUSTED:
        return False
    code = getattr(entry, "last_error_code", None)
    if code in (402, 429):
        return True
    extra = _entry_extra(entry)
    kind = str(extra.get("cooldown_kind") or "").strip().lower()
    if kind in _SHARED_QUOTA_COOLDOWN_KINDS:
        return True
    reason = str(
        extra.get("failure_reason")
        or getattr(entry, "failure_reason", None)
        or getattr(entry, "last_error_reason", None)
        or ""
    ).strip().lower()
    return any(tok in reason for tok in _SHARED_QUOTA_REASON_TOKENS)


def quota_group_cooldown_until(
    entries: list[Any], *, sole_credential: bool, now: Optional[float] = None,
) -> dict[str, float]:
    """Map each exhausted ``quota_group`` to its latest shared-quota cooldown deadline."""
    from agent.credential_pool import _exhausted_until

    cur_now = time.time() if now is None else now
    deadlines: dict[str, float] = {}
    for entry in entries:
        group = entry_quota_group(entry)
        if not group or not _is_shared_quota_cooldown(entry):
            continue
        until = _exhausted_until(entry, sole_credential=sole_credential)
        if until is not None and until > cur_now and until > deadlines.get(group, 0.0):
            deadlines[group] = until
    return deadlines


def group_active_leases(entries: list[Any], active_leases: dict[str, int]) -> dict[str, int]:
    """Return effective active-lease count per entry id, summing across siblings in each ``quota_group``."""
    group_totals: dict[str, int] = {}
    for entry in entries:
        group = entry_quota_group(entry)
        if group:
            group_totals[group] = group_totals.get(group, 0) + int(active_leases.get(entry.id, 0) or 0)
    eff: dict[str, int] = {}
    for entry in entries:
        group = entry_quota_group(entry)
        eff[entry.id] = group_totals[group] if group else int(active_leases.get(entry.id, 0) or 0)
    return eff


def updated_extra_on_usage(
    extra: Optional[dict[str, Any]],
    *,
    cost_usd: float = 0.0,
    output_tokens: int = 0,
    duration_s: Optional[float] = None,
    ttft_ms: Optional[float] = None,
    now: Optional[float] = None,
    ewma_alpha: float = 0.25,
) -> dict[str, Any]:
    """Return a copy of *extra* folding UTC daily spend, TTFT, and decode throughput EWMA."""
    updated = dict(extra or {})
    cur_now = time.time() if now is None else now
    today = utc_day_str(cur_now)
    if str(updated.get("daily_spend_day") or "") != today:
        prev_spend = 0.0
    else:
        try:
            prev_spend = max(0.0, float(updated.get("daily_spend_usd") or 0.0))
        except (TypeError, ValueError):
            prev_spend = 0.0
        if not math.isfinite(prev_spend):
            prev_spend = 0.0

    if isinstance(cost_usd, (int, float)) and not isinstance(cost_usd, bool):
        delta_cost = float(cost_usd)
        if math.isfinite(delta_cost) and delta_cost > 0.0:
            updated["daily_spend_day"] = today
            updated["daily_spend_usd"] = round(prev_spend + delta_cost, 6)

    if ttft_ms is not None and not isinstance(ttft_ms, bool) and math.isfinite(float(ttft_ms)) and float(ttft_ms) >= 0.0:
        prev_ttft = updated.get("ewma_ttft_ms")
        cur_ttft = float(ttft_ms)
        if isinstance(prev_ttft, (int, float)) and not isinstance(prev_ttft, bool) and prev_ttft >= 0.0:
            cur_ttft = ewma_alpha * cur_ttft + (1.0 - ewma_alpha) * float(prev_ttft)
        updated["ewma_ttft_ms"] = round(cur_ttft, 2)

    if output_tokens > 0 and duration_s is not None and duration_s > 0.05 and math.isfinite(float(duration_s)):
        tps = float(output_tokens) / float(duration_s)
        prev_tps = updated.get("ewma_tps")
        if isinstance(prev_tps, (int, float)) and not isinstance(prev_tps, bool) and prev_tps > 0.0:
            tps = ewma_alpha * tps + (1.0 - ewma_alpha) * float(prev_tps)
        updated["ewma_tps"] = round(tps, 2)

    updated["health_updated_at"] = cur_now
    return updated


class PoolAdmissionState:
    """Thread-safe in-memory 60s RPM/TPM sliding windows and provider header exhaustion fences."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._events: dict[str, deque[tuple[float, int]]] = {}
        self._header_reset_until: dict[str, float] = {}

    def _pruned_events(self, key: str, cur_now: float) -> deque[tuple[float, int]]:
        q = self._events.get(key)
        if q is None:
            return deque()
        cutoff = cur_now - ADMISSION_WINDOW_SECONDS
        while q and q[0][0] <= cutoff:
            q.popleft()
        if not q:
            self._events.pop(key, None)
        return q

    def record(
        self,
        cred_id: str,
        *,
        tokens: int = 0,
        quota_group: Optional[str] = None,
        rate_limit_state: Any = None,
        now: Optional[float] = None,
    ) -> None:
        """Record one completed request and any exhausted 1m provider rate-limit header buckets."""
        cur_now = time.time() if now is None else now
        tok = max(0, int(tokens or 0))
        keys = (cred_id, f"group:{quota_group}") if quota_group else (cred_id,)
        with self._lock:
            for key in keys:
                q = self._events.setdefault(key, deque())
                q.append((cur_now, tok))
                self._pruned_events(key, cur_now)
            if rate_limit_state is None:
                return
            for attr in ("requests_min", "tokens_min"):
                bucket = getattr(rate_limit_state, attr, None)
                if bucket is None:
                    continue
                limit = int(getattr(bucket, "limit", 0) or 0)
                remaining = int(getattr(bucket, "remaining", 0) or 0)
                if limit <= 0 or remaining > 0:
                    continue
                rem_s = getattr(bucket, "remaining_seconds_now", None)
                if rem_s is None:
                    rem_s = getattr(bucket, "reset_seconds", 0.0)
                try:
                    wait_s = float(rem_s or 0.0)
                except (TypeError, ValueError):
                    wait_s = 0.0
                if wait_s > 0.0:
                    until = cur_now + wait_s
                    for key in keys:
                        if until > self._header_reset_until.get(key, 0.0):
                            self._header_reset_until[key] = until

    def clear(self, cred_id: Optional[str] = None, *, quota_group: Optional[str] = None) -> None:
        """Clear admission windows and header fences for *cred_id* (or all entries when None)."""
        with self._lock:
            if cred_id is None:
                self._events.clear()
                self._header_reset_until.clear()
                return
            for key in (cred_id, f"group:{quota_group}") if quota_group else (cred_id,):
                self._events.pop(key, None)
                self._header_reset_until.pop(key, None)

    def _window_stats(self, key: str, cur_now: float) -> tuple[int, int, Optional[float]]:
        q = self._pruned_events(key, cur_now)
        if not q:
            return 0, 0, None
        return len(q), sum(t for _, t in q), q[0][0]

    def blocked_reason_and_until(
        self,
        entry: Any,
        *,
        group_cooldowns: dict[str, float],
        all_entries: list[Any],
        now: Optional[float] = None,
    ) -> tuple[Optional[str], Optional[float]]:
        """Return ``(reason, retry_at_epoch)`` if *entry* is admission-blocked right now."""
        cur_now = time.time() if now is None else now
        group = entry_quota_group(entry)
        if group and (gcd := group_cooldowns.get(group)) is not None and gcd > cur_now:
            return "quota_group_cooldown", gcd

        scope_keys = (entry.id, f"group:{group}") if group else (entry.id,)
        with self._lock:
            hdr_until = max((self._header_reset_until.get(k, 0.0) for k in scope_keys), default=0.0)
            if hdr_until > cur_now:
                return "rate_limit_header", hdr_until

            win_key = f"group:{group}" if group else entry.id
            req_count, tok_sum, oldest_ts = self._window_stats(win_key, cur_now)

        rpm_limit = entry_limit_int(entry, "rpm_limit")
        if rpm_limit is not None and req_count >= rpm_limit and oldest_ts is not None:
            return "rpm_limit", oldest_ts + ADMISSION_WINDOW_SECONDS

        tpm_limit = entry_limit_int(entry, "tpm_limit")
        if tpm_limit is not None and tok_sum >= tpm_limit and oldest_ts is not None:
            return "tpm_limit", oldest_ts + ADMISSION_WINDOW_SECONDS

        budget = entry_daily_budget_usd(entry)
        if budget is not None:
            if group:
                spend = sum(entry_daily_spend_usd(e, now=cur_now) for e in all_entries if entry_quota_group(e) == group)
            else:
                spend = entry_daily_spend_usd(entry, now=cur_now)
            if spend >= budget:
                return "daily_budget", next_utc_midnight(cur_now)

        return None, None

    def filter_admitted(
        self,
        entries: list[Any],
        *,
        all_entries: list[Any],
        sole_credential: bool,
        now: Optional[float] = None,
    ) -> list[Any]:
        """Return subset of *entries* passing quota-group cooldown, RPM/TPM windows, headers, and budget."""
        if not entries:
            return entries
        cur_now = time.time() if now is None else now
        group_cooldowns = quota_group_cooldown_until(all_entries, sole_credential=sole_credential, now=cur_now)
        return [
            e for e in entries
            if self.blocked_reason_and_until(
                e, group_cooldowns=group_cooldowns, all_entries=all_entries, now=cur_now
            )[0] is None
        ]

    def admission_next_available_at(
        self,
        entries: list[Any],
        *,
        all_entries: list[Any],
        sole_credential: bool,
        now: Optional[float] = None,
    ) -> list[float]:
        """Return future recovery timestamps for admission-blocked entries."""
        if not entries:
            return []
        cur_now = time.time() if now is None else now
        group_cooldowns = quota_group_cooldown_until(all_entries, sole_credential=sole_credential, now=cur_now)
        deadlines: list[float] = []
        for entry in entries:
            _reason, until = self.blocked_reason_and_until(
                entry, group_cooldowns=group_cooldowns, all_entries=all_entries, now=cur_now
            )
            if until is not None and until > cur_now:
                deadlines.append(until)
        return deadlines


def get_pool_admission(pool: Any) -> PoolAdmissionState:
    """Lazily obtain *pool*'s :class:`PoolAdmissionState` (safe on ``__new__``-constructed pools)."""
    state = getattr(pool, "_admission", None)
    if isinstance(state, PoolAdmissionState):
        return state
    state = PoolAdmissionState()
    pool.__dict__["_admission"] = state
    return state
