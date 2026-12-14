"""Tests for CredentialPool health scoring, circuit breaker, plural env seeding, and load balancing."""

from __future__ import annotations

import json
import time
from collections import Counter
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from agent.credential_pool import (
    AUTH_TYPE_API_KEY,
    AUTH_TYPE_OAUTH,
    SOURCE_MANUAL,
    STATUS_DEAD,
    STRATEGY_HEALTH_AWARE,
    STRATEGY_LEAST_INFLIGHT,
    STRATEGY_WEIGHTED_ROUND_ROBIN,
    CredentialPool,
    PooledCredential,
    load_pool,
)
from agent.credential_pool_health import (
    CIRCUIT_CLOSED,
    CIRCUIT_HALF_OPEN,
    CIRCUIT_OPEN,
    compute_health_score,
    effective_circuit_state,
    split_multi_api_keys,
)


def _api_entry(cred_id: str, label: str, *, weight: int = 1, priority: int = 0, token: str | None = None) -> PooledCredential:
    return PooledCredential(
        provider="openrouter",
        id=cred_id,
        label=label,
        auth_type=AUTH_TYPE_API_KEY,
        priority=priority,
        source=SOURCE_MANUAL,
        access_token=token or f"sk-or-{cred_id}",
        extra={"weight": weight} if weight != 1 else {},
    )


def test_split_multi_api_keys_deduplicates_and_trims():
    raw = "  sk-1 , sk-2;\nsk-3\r\n sk-1 ,, ; sk-4  "
    assert split_multi_api_keys(raw) == ["sk-1", "sk-2", "sk-3", "sk-4"]
    assert split_multi_api_keys("") == []


def test_smooth_weighted_round_robin_distribution():
    pool = CredentialPool(
        "openrouter",
        [
            _api_entry("a", "key-a", weight=5, priority=0),
            _api_entry("b", "key-b", weight=2, priority=1),
            _api_entry("c", "key-c", weight=1, priority=2),
        ],
    )
    pool.set_strategy(STRATEGY_WEIGHTED_ROUND_ROBIN)

    peeked = pool.choose()
    assert peeked is not None and peeked.id == "a"
    # choose() must not advance SWRR state before commit/select.
    assert pool.choose().id == "a"

    picks = [pool.select().id for _ in range(16)]
    counts = Counter(picks)
    assert counts == {"a": 10, "b": 4, "c": 2}
    # Smooth distribution avoids burning all weight-5 picks back-to-back first.
    assert picks[:4] != ["a", "a", "a", "a"]


def test_health_aware_prefers_healthy_fast_weighted_credential():
    pool = CredentialPool(
        "openrouter",
        [
            _api_entry("a", "key-a", weight=2, priority=0),
            _api_entry("b", "key-b", weight=2, priority=1),
        ],
    )
    pool.set_strategy(STRATEGY_HEALTH_AWARE)
    # Degrade entry 'a' with failures and high latency; reward entry 'b' with fast successes.
    pool.record_failure("a", status_code=503, trip_circuit=False)
    pool.record_failure("a", status_code=503, trip_circuit=False)
    pool.record_success("b", latency_ms=120.0)
    pool.record_success("b", latency_ms=110.0)

    picked = pool.select()
    assert picked is not None and picked.id == "b"


def test_least_inflight_balances_concurrent_leases_by_weight():
    pool = CredentialPool(
        "openrouter",
        [
            _api_entry("heavy", "heavy-key", weight=3, priority=0),
            _api_entry("light", "light-key", weight=1, priority=1),
        ],
    )
    pool.set_strategy(STRATEGY_LEAST_INFLIGHT)

    lease1 = pool.acquire_lease("heavy")
    lease2 = pool.acquire_lease("heavy")
    try:
        # heavy has 2/3 load, light has 0/1 -> light picked first
        assert pool.select().id == "light"
        lease3 = pool.acquire_lease("light")
        try:
            # heavy now 2/3 = 0.67, light now 1/1 = 1.0 -> heavy picked next
            assert pool.select().id == "heavy"
        finally:
            pool.release_lease(lease3)
    finally:
        pool.release_lease(lease2)
        pool.release_lease(lease1)


def test_circuit_breaker_open_half_open_recovery_and_escalation(monkeypatch):
    now = 1_700_000_000.0
    monkeypatch.setattr("agent.credential_pool_health.time.time", lambda: now)
    monkeypatch.setattr("agent.credential_pool.time.time", lambda: now)

    pool = CredentialPool(
        "openrouter",
        [
            _api_entry("a", "flaky", priority=0),
            _api_entry("b", "steady", priority=1),
        ],
    )
    for _ in range(3):
        pool.record_failure("a", status_code=502, error_reason="bad_gateway")

    entry_a = next(e for e in pool.entries() if e.id == "a")
    assert effective_circuit_state(entry_a, now=now) == CIRCUIT_OPEN
    assert compute_health_score(entry_a, now=now) < 0.2
    # While circuit is open, fill_first routes around 'a' to 'b'.
    assert pool.select().id == "b"

    # Past circuit_open_until (30s): promotes to half_open and admits a probe.
    now += 31.0
    assert effective_circuit_state(entry_a, now=now) == CIRCUIT_HALF_OPEN
    assert pool.select().id == "a"

    # Failure during half_open re-opens immediately with doubled backoff (60s).
    pool.record_failure("a", status_code=502)
    entry_a = next(e for e in pool.entries() if e.id == "a")
    assert effective_circuit_state(entry_a, now=now) == CIRCUIT_OPEN
    assert entry_a.extra["circuit_open_until"] == pytest.approx(now + 60.0)

    # Another reopen -> probe succeeds -> circuit closes cleanly.
    now += 61.0
    pool.record_success("a", latency_ms=200.0)
    entry_a = next(e for e in pool.entries() if e.id == "a")
    assert effective_circuit_state(entry_a, now=now) == CIRCUIT_CLOSED
    assert entry_a.extra["consecutive_failures"] == 0


def test_circuit_breaker_does_not_deadlock_sole_or_all_open_pool(monkeypatch):
    now = 1_700_000_000.0
    monkeypatch.setattr("agent.credential_pool_health.time.time", lambda: now)
    pool = CredentialPool("openrouter", [_api_entry("solo", "only-key", priority=0)])
    for _ in range(3):
        pool.record_failure("solo")
    assert effective_circuit_state(pool.entries()[0], now=now) == CIRCUIT_OPEN
    assert pool.select().id == "solo"


def test_reset_status_clears_circuit_while_preserving_weight(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes"))
    pool = load_pool("openrouter")
    added = pool.add_entry(_api_entry("weighted", "weighted-key", weight=7))
    for _ in range(3):
        pool.record_failure(added.id, persist=True)
    assert effective_circuit_state(pool.entries()[0]) == CIRCUIT_OPEN

    cleared = pool.reset_status(added.id)
    assert cleared is not None
    assert cleared.extra.get("weight") == 7
    assert effective_circuit_state(cleared) == CIRCUIT_CLOSED


def test_plural_env_api_keys_seed_and_stay_secret_free_on_disk(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes"))
    monkeypatch.setenv("OPENROUTER_API_KEYS", "sk-or-alpha-111111, sk-or-beta-222222\nsk-or-alpha-111111")
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)

    pool = load_pool("openrouter")
    entries = pool.entries()
    tokens = [e.runtime_api_key for e in entries]
    assert tokens == ["sk-or-alpha-111111", "sk-or-beta-222222"]
    assert [e.source for e in entries] == ["env:OPENROUTER_API_KEYS[1]", "env:OPENROUTER_API_KEYS[2]"]

    # Force auth.json persist by updating weight on a borrowed env row -> raw tokens must NEVER hit disk!
    pool.set_weight(entries[0].id, 5)
    raw_store = (tmp_path / "hermes" / "auth.json").read_text(encoding="utf-8")
    assert "sk-or-alpha-111111" not in raw_store
    assert "sk-or-beta-222222" not in raw_store

    reloaded = load_pool("openrouter")
    assert [e.runtime_api_key for e in reloaded.entries()] == ["sk-or-alpha-111111", "sk-or-beta-222222"]
    assert reloaded.entries()[0].extra.get("weight") == 5


def test_mixed_oauth_and_api_key_health_snapshots_hide_secrets():
    entries = [
        PooledCredential(
            provider="anthropic",
            id="oauth1",
            label="work@example.com",
            auth_type=AUTH_TYPE_OAUTH,
            priority=0,
            source="manual:hermes_pkce",
            access_token="sk-ant-oat-secret-token",
            refresh_token="rt-secret-refresh",
            extra={"weight": 4},
        ),
        PooledCredential(
            provider="anthropic",
            id="key2",
            label="fallback-key",
            auth_type=AUTH_TYPE_API_KEY,
            priority=1,
            source=SOURCE_MANUAL,
            access_token="sk-ant-api03-secret-key",
            last_status=STATUS_DEAD,
            last_error_reason="revoked",
        ),
    ]
    pool = CredentialPool("anthropic", entries)
    snaps = pool.health_snapshots()
    assert len(snaps) == 2
    assert snaps[0].weight == 4 and snaps[0].is_available is True
    assert snaps[1].health_score == 0.0 and snaps[1].is_available is False
    dumped = json.dumps([s.to_dict() for s in snaps])
    assert "sk-ant-oat-secret-token" not in dumped
    assert "rt-secret-refresh" not in dumped
    assert "sk-ant-api03-secret-key" not in dumped


def test_perform_api_call_records_lease_and_latency_telemetry(monkeypatch):
    from agent.turn_api_call import perform_api_call

    pool = CredentialPool("openrouter", [_api_entry("k1", "primary")])
    pool.record_failure("k1", trip_circuit=False)
    agent = SimpleNamespace(
        _credential_pool=pool,
        _credential_pool_entry_id="k1",
        _disable_streaming=True,
        base_url="https://openrouter.ai/api/v1",
        provider="openrouter",
        model="openai/gpt-4o-mini",
        api_mode="chat_completions",
        session_id="sess-1",
        platform="cli",
        thinking_callback=None,
        _model_request_active=None,
        _pending_redirect_lock=None,
        _pending_redirect=None,
        _has_pending_redirect=lambda: False,
        _get_transport=lambda: MagicMock(),
        _interruptible_api_call=MagicMock(),
    )
    seen_active_during_call = {}

    now = [100.0]
    monkeypatch.setattr("agent.turn_api_call.time.monotonic", lambda: now[0])

    def _fake_middleware(api_kwargs, _fn, **_kw):
        seen_active_during_call["count"] = pool.health_snapshots()[0].active_leases
        now[0] += 0.025
        return {"id": "ok"}

    monkeypatch.setattr("hermes_cli.middleware.run_llm_execution_middleware", _fake_middleware)
    verdict = perform_api_call(
        agent,
        api_kwargs={"model": "x"},
        _original_api_kwargs={"model": "x"},
        _llm_middleware_trace=[],
        _moa_prepared_request=None,
        _retry=SimpleNamespace(restart_with_redirected_messages=False),
        thinking_spinner=None,
        retry_count=0,
        api_call_count=1,
        api_request_id="req-1",
        effective_task_id="task-1",
        turn_id="turn-1",
        interrupted=False,
    )
    assert verdict.action == "fallthrough"
    assert seen_active_during_call["count"] == 1
    snap = pool.health_snapshots()[0]
    assert snap.active_leases == 0
    assert snap.success_count == 1
    assert snap.consecutive_failures == 0
    assert snap.ewma_latency_ms is not None and snap.ewma_latency_ms >= 5.0
