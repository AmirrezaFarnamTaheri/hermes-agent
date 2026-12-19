"""Tests for CredentialPool health scoring, circuit breaker, plural env seeding, and load balancing."""

from __future__ import annotations

import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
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
    reset_shared_swrr,
    split_multi_api_keys,
)


@pytest.fixture(autouse=True)
def _isolate_shared_swrr():
    reset_shared_swrr()
    yield
    reset_shared_swrr()


def _api_entry(
    cred_id: str,
    label: str,
    *,
    weight: int = 1,
    priority: int = 0,
    token: str | None = None,
    base_url: str | None = None,
) -> PooledCredential:
    return PooledCredential(
        provider="openrouter",
        id=cred_id,
        label=label,
        auth_type=AUTH_TYPE_API_KEY,
        priority=priority,
        source=SOURCE_MANUAL,
        access_token=token or f"sk-or-{cred_id}",
        base_url=base_url,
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


def test_shared_swrr_persists_cursor_across_fresh_load_pool_calls(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes"))
    monkeypatch.setenv("OPENROUTER_API_KEYS", "sk-or-heavy-111, sk-or-light-222")
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)

    p0 = load_pool("openrouter")
    p0.set_weight(p0.entries()[0].id, 3)
    p0.set_weight(p0.entries()[1].id, 1)

    picks = []
    for _ in range(8):
        fresh = load_pool("openrouter")
        fresh.set_strategy(STRATEGY_WEIGHTED_ROUND_ROBIN)
        picks.append(fresh.select().runtime_api_key)
    assert Counter(picks) == {"sk-or-heavy-111": 6, "sk-or-light-222": 2}


def test_health_aware_prefers_healthy_fast_weighted_credential():
    pool = CredentialPool(
        "openrouter",
        [
            _api_entry("a", "key-a", weight=2, priority=0),
            _api_entry("b", "key-b", weight=2, priority=1),
        ],
    )
    pool.set_strategy(STRATEGY_HEALTH_AWARE)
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
        assert pool.select().id == "light"
        lease3 = pool.acquire_lease("light")
        try:
            assert pool.select().id == "heavy"
        finally:
            pool.release_lease(lease3)
    finally:
        pool.release_lease(lease2)
        pool.release_lease(lease1)


def test_atomic_select_and_lease_avoids_concurrent_collision():
    pool = CredentialPool(
        "openrouter",
        [
            _api_entry("a", "key-a", weight=1, priority=0),
            _api_entry("b", "key-b", weight=1, priority=1),
            _api_entry("c", "key-c", weight=1, priority=2),
        ],
    )
    pool.set_strategy(STRATEGY_LEAST_INFLIGHT)

    with ThreadPoolExecutor(max_workers=3) as executor:
        leases = list(executor.map(lambda _i: pool.select_and_lease(), range(3)))

    try:
        picked_ids = {entry.id for entry, _lid in leases if entry is not None}
        assert picked_ids == {"a", "b", "c"}
    finally:
        for _entry, lease_id in leases:
            if lease_id:
                pool.release_lease(lease_id)


def test_circuit_breaker_open_half_open_single_probe_and_strict_enforcement(monkeypatch):
    now = 1_700_000_000.0
    monkeypatch.setattr("agent.credential_pool_health.time.time", lambda: now)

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
    assert pool.select().id == "b"

    # Past circuit_open_until (30s): promotes to half_open and admits ONE probe at a time.
    now += 31.0
    assert effective_circuit_state(entry_a, now=now) == CIRCUIT_HALF_OPEN
    first_probe = pool.select()
    assert first_probe is not None and first_probe.id == "a"
    # Second concurrent selection skips busy half-open 'a' and routes to 'b'.
    second_call = pool.select()
    assert second_call is not None and second_call.id == "b"

    # Failure during half_open re-opens immediately with doubled backoff (60s).
    pool.record_failure("a", status_code=502)
    entry_a = next(e for e in pool.entries() if e.id == "a")
    assert effective_circuit_state(entry_a, now=now) == CIRCUIT_OPEN
    assert entry_a.extra["circuit_open_until"] == pytest.approx(now + 60.0)

    # Another reopen -> probe succeeds -> circuit closes cleanly.
    now += 61.0
    pool.record_success("a", latency_ms=200.0, persist=False)
    entry_a = next(e for e in pool.entries() if e.id == "a")
    assert effective_circuit_state(entry_a, now=now) == CIRCUIT_CLOSED
    assert entry_a.extra["consecutive_failures"] == 0


def test_circuit_breaker_blocks_sole_open_unless_fail_open_enabled(monkeypatch):
    now = 1_700_000_000.0
    monkeypatch.setattr("agent.credential_pool_health.time.time", lambda: now)

    pool = CredentialPool("openrouter", [_api_entry("solo", "only-key", priority=0)])
    for _ in range(3):
        pool.record_failure("solo")
    assert effective_circuit_state(pool.entries()[0], now=now) == CIRCUIT_OPEN
    assert pool.has_available() is False
    assert pool.select() is None
    assert pool.next_available_at() == pytest.approx(now + 30.0)

    # Explicit opt-in enables emergency fail-open fallback.
    pool.set_circuit_fail_open(True)
    assert pool.has_available() is True
    assert pool.select().id == "solo"


def test_delayed_success_and_stale_token_do_not_close_newer_open_circuit(monkeypatch):
    now = 1_700_000_000.0
    monkeypatch.setattr("agent.credential_pool_health.time.time", lambda: now)
    pool = CredentialPool("openrouter", [_api_entry("a", "key-a")])

    old_request_start = now
    now += 5.0
    for _ in range(3):
        pool.record_failure("a", status_code=503)
    assert effective_circuit_state(pool.entries()[0], now=now) == CIRCUIT_OPEN

    # Delayed completion from before circuit_opened_at must keep circuit OPEN.
    pool.record_success("a", latency_ms=50.0, started_at=old_request_start, persist=False)
    assert effective_circuit_state(pool.entries()[0], now=now) == CIRCUIT_OPEN

    # Stale token fingerprint mismatch must also be ignored.
    now += 35.0
    pool.record_success("a", latency_ms=50.0, token_fingerprint="wrong-fp", persist=False)
    assert effective_circuit_state(pool.entries()[0], now=now) == CIRCUIT_HALF_OPEN


def test_endpoint_filter_runs_before_circuit_filter(monkeypatch):
    now = 1_700_000_000.0
    monkeypatch.setattr("agent.credential_pool_health.time.time", lambda: now)
    pool = CredentialPool(
        "openrouter",
        [
            _api_entry("a", "ep1-key", base_url="https://ep1.example/v1"),
            _api_entry("b", "ep2-key", base_url="https://ep2.example/v1"),
        ],
    )
    for _ in range(3):
        pool.record_failure("a")
    assert pool.select(endpoint_url="https://ep1.example/v1") is None
    assert pool.select(endpoint_url="https://ep2.example/v1").id == "b"


def test_reset_status_and_reset_statuses_clear_circuit_only_state(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes"))
    pool = load_pool("openrouter")
    added = pool.add_entry(_api_entry("weighted", "weighted-key", weight=7))
    for _ in range(3):
        pool.record_failure(added.id, persist=True)
    assert effective_circuit_state(pool.entries()[0]) == CIRCUIT_OPEN

    assert pool.reset_statuses() == 1
    refreshed = pool.entries()[0]
    assert refreshed.extra.get("weight") == 7
    assert effective_circuit_state(refreshed) == CIRCUIT_CLOSED


def test_plural_env_api_keys_use_stable_fingerprints_and_preserve_identity_on_reorder(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes"))
    monkeypatch.setenv("OPENROUTER_API_KEYS", "sk-or-alpha-111111, sk-or-beta-222222\nsk-or-alpha-111111")
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)

    pool = load_pool("openrouter")
    entries = pool.entries()
    assert [e.runtime_api_key for e in entries] == ["sk-or-alpha-111111", "sk-or-beta-222222"]
    assert all(e.source.startswith("env:OPENROUTER_API_KEYS:") for e in entries)

    alpha_id = entries[0].id
    pool.set_weight(alpha_id, 5)
    raw_store = (tmp_path / "hermes" / "auth.json").read_text(encoding="utf-8")
    assert "sk-or-alpha-111111" not in raw_store
    assert "sk-or-beta-222222" not in raw_store

    # Reorder env keys: metadata and weight follow alpha's key, not array slot 1.
    monkeypatch.setenv("OPENROUTER_API_KEYS", "sk-or-beta-222222, sk-or-alpha-111111")
    reordered = load_pool("openrouter")
    alpha_after = next(e for e in reordered.entries() if e.runtime_api_key == "sk-or-alpha-111111")
    beta_after = next(e for e in reordered.entries() if e.runtime_api_key == "sk-or-beta-222222")
    assert alpha_after.id == alpha_id
    assert alpha_after.extra.get("weight") == 5
    assert beta_after.extra.get("weight") is None


def test_single_env_key_rotation_resets_circuit_while_keeping_weight(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes"))
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-old-111")
    monkeypatch.delenv("OPENROUTER_API_KEYS", raising=False)

    pool = load_pool("openrouter")
    eid = pool.entries()[0].id
    pool.set_weight(eid, 6)
    for _ in range(3):
        pool.record_failure(eid, persist=True)
    assert effective_circuit_state(pool.entries()[0]) == CIRCUIT_OPEN

    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-new-222")
    rotated = load_pool("openrouter").entries()[0]
    assert effective_circuit_state(rotated) == CIRCUIT_CLOSED
    assert rotated.extra.get("weight") == 6


def test_cross_process_health_and_weight_reconcile_on_store_sync(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes"))
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEYS", raising=False)

    p1 = load_pool("openrouter")
    added = p1.add_entry(_api_entry("k1", "shared"))
    p2 = load_pool("openrouter")
    p2.set_weight(added.id, 9)
    p2.record_success(added.id, latency_ms=150.0)

    # First pool writes or syncs -> adopts newer cross-process weight and health telemetry.
    with p1._store_synced():
        pass
    synced = p1.entries()[0]
    assert synced.extra.get("weight") == 9
    assert synced.extra.get("success_count") == 1


def test_health_snapshots_are_read_only_and_do_not_prune_dead_entries(tmp_path, monkeypatch):
    now = 1_700_100_000.0
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes"))
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEYS", raising=False)

    pool = load_pool("openrouter")
    pool.add_entry(
        PooledCredential(
            provider="openrouter",
            id="dead1",
            label="expired-dead",
            auth_type=AUTH_TYPE_API_KEY,
            priority=0,
            source=SOURCE_MANUAL,
            access_token="sk-dead",
            last_status=STATUS_DEAD,
            last_status_at=now - (48 * 3600),
            last_error_reason="revoked",
        )
    )
    auth_path = tmp_path / "hermes" / "auth.json"
    before = auth_path.read_text(encoding="utf-8")
    snaps = pool.health_snapshots()
    assert len(snaps) == 1 and snaps[0].credential_id == "dead1"
    assert auth_path.read_text(encoding="utf-8") == before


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


def _stub_agent(pool: CredentialPool):
    return SimpleNamespace(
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


@pytest.mark.parametrize("failure", ["acquire", "rotate", "reservation"])
def test_pool_error_never_dispatches_or_leaks_a_lease(monkeypatch, failure):
    from agent.turn_api_call import perform_api_call

    pool = CredentialPool("openrouter", [_api_entry("k1", "primary"), _api_entry("k2", "backup")])
    agent = _stub_agent(pool)
    broken = MagicMock(side_effect=RuntimeError("pool unavailable"))
    if failure == "rotate":
        for _ in range(3):
            pool.record_failure("k1", status_code=503)
        agent._apply_rotated_credential = broken
    elif failure == "acquire":
        monkeypatch.setattr(pool, "acquire_lease", broken)
    else:
        monkeypatch.setattr(pool, "consume_last_reservation", broken)
    dispatch = MagicMock()
    monkeypatch.setattr("hermes_cli.middleware.run_llm_execution_middleware", dispatch)
    with pytest.raises(RuntimeError, match="pool unavailable"):
        perform_api_call(
            agent, api_kwargs={}, _original_api_kwargs={}, _llm_middleware_trace=[],
            _moa_prepared_request=None, _retry=SimpleNamespace(restart_with_redirected_messages=False),
            thinking_spinner=None, retry_count=0, api_call_count=1, api_request_id="req",
            effective_task_id="task", turn_id="turn", interrupted=False,
        )
    dispatch.assert_not_called()
    assert all(entry.active_leases == 0 for entry in pool.health_snapshots())


def test_perform_api_call_records_lease_latency_and_persists_first_success(tmp_path, monkeypatch):
    from agent.turn_api_call import perform_api_call

    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes"))
    pool = load_pool("openrouter")
    pool.add_entry(_api_entry("k1", "primary"))
    pool.record_failure("k1", trip_circuit=False)
    agent = _stub_agent(pool)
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
    # Bound auto-persist saves first success/recovery immediately so a fresh load_pool sees it.
    reloaded_snap = load_pool("openrouter").health_snapshots()[0]
    assert reloaded_snap.active_leases == 0
    assert reloaded_snap.success_count == 1
    assert reloaded_snap.consecutive_failures == 0
    assert reloaded_snap.ewma_latency_ms is not None and reloaded_snap.ewma_latency_ms >= 5.0


def test_perform_api_call_trips_circuit_on_5xx_but_ignores_400_client_error(monkeypatch):
    from agent.turn_api_call import perform_api_call

    class _StatusErr(RuntimeError):
        def __init__(self, code: int):
            super().__init__(f"status {code}")
            self.status_code = code

    pool = CredentialPool("openrouter", [_api_entry("k1", "primary")])
    agent = _stub_agent(pool)

    def _call_with(exc):
        monkeypatch.setattr(
            "hermes_cli.middleware.run_llm_execution_middleware",
            lambda *_a, **_kw: (_ for _ in ()).throw(exc),
        )
        with pytest.raises(_StatusErr):
            perform_api_call(
                agent,
                api_kwargs={"model": "x"},
                _original_api_kwargs={"model": "x"},
                _llm_middleware_trace=[],
                _moa_prepared_request=None,
                _retry=SimpleNamespace(restart_with_redirected_messages=False),
                thinking_spinner=None,
                retry_count=0,
                api_call_count=1,
                api_request_id="req-err",
                effective_task_id="task-1",
                turn_id="turn-1",
                interrupted=False,
            )

    _call_with(_StatusErr(400))
    assert pool.health_snapshots()[0].error_count == 0

    for _ in range(3):
        _call_with(_StatusErr(503))
    snap = pool.health_snapshots()[0]
    assert snap.error_count == 3
    assert snap.circuit_state == CIRCUIT_OPEN


def test_mark_exhausted_trips_circuit_for_transient_failures():
    pool = CredentialPool("openrouter", [_api_entry("k1", "primary")])
    for _ in range(3):
        pool._mark_exhausted(pool.entries()[0], 429, persist=False)
    assert effective_circuit_state(pool.entries()[0]) == CIRCUIT_OPEN


def test_pre_dispatch_admission_blocks_or_rotates_and_reclaim_checks_circuit(monkeypatch):
    import time as time_mod
    from agent.credential_pool_health import CIRCUIT_HALF_OPEN, CredentialPoolAdmissionError
    from agent.turn_api_call import perform_api_call

    now = [1_700_000_000.0]
    monkeypatch.setattr(time_mod, "time", lambda: now[0])

    pool = CredentialPool("openrouter", [_api_entry("k1", "primary", priority=0), _api_entry("k2", "backup", priority=1)])
    for _ in range(3):
        pool.record_failure("k1", status_code=503)
    assert effective_circuit_state(pool.entries()[0]) == CIRCUIT_OPEN
    # Explicit acquire_lease and reclaim/peek must reject circuit-open k1.
    assert pool.acquire_lease("k1") is None
    assert pool.reclaim("k1") is None
    pool._current_id = "k1"
    assert pool.peek().id == "k2"

    # perform_api_call rotates cleanly from circuit-open k1 to healthy k2 before dispatching.
    dispatched = []
    agent = _stub_agent(pool)

    def _apply_rotated(entry):
        agent._credential_pool_entry_id = entry.id
        agent.api_key = entry.runtime_api_key
        return True

    agent._apply_rotated_credential = _apply_rotated
    monkeypatch.setattr(
        "hermes_cli.middleware.run_llm_execution_middleware",
        lambda *_a, **_kw: dispatched.append(agent.api_key) or SimpleNamespace(id="resp-ok"),
    )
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
        api_request_id="req-rot",
        effective_task_id="task-1",
        turn_id="turn-1",
        interrupted=False,
    )
    assert verdict.action == "fallthrough"
    assert dispatched == ["sk-or-k2"]

    # When all credentials are open, perform_api_call raises CredentialPoolAdmissionError without dispatching.
    for _ in range(3):
        pool.record_failure("k2", status_code=503)
    calls_before = len(dispatched)
    with pytest.raises(CredentialPoolAdmissionError) as exc:
        perform_api_call(
            agent,
            api_kwargs={"model": "x"},
            _original_api_kwargs={"model": "x"},
            _llm_middleware_trace=[],
            _moa_prepared_request=None,
            _retry=SimpleNamespace(restart_with_redirected_messages=False),
            thinking_spinner=None,
            retry_count=0,
            api_call_count=1,
            api_request_id="req-blocked",
            effective_task_id="task-1",
            turn_id="turn-1",
            interrupted=False,
        )
    assert exc.value.status_code == 429
    assert exc.value.retry_after is not None and exc.value.retry_after > 0
    assert len(dispatched) == calls_before

    # Advance into half-open window: first lease succeeds, second concurrent lease is rejected.
    now[0] += 35.0
    assert effective_circuit_state(pool.entries()[0], now=now[0]) == CIRCUIT_HALF_OPEN
    probe_lease = pool.acquire_lease("k1")
    assert probe_lease == "k1"
    assert pool.acquire_lease("k1") is None
    pool.release_lease(probe_lease)


def test_stale_failure_after_rotation_or_reset_is_ignored(tmp_path, monkeypatch):
    from agent.credential_persistence import fingerprint_secret_value

    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes"))
    monkeypatch.delenv("OPENROUTER_API_KEYS", raising=False)
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-old-token")
    (tmp_path / "hermes").mkdir(parents=True, exist_ok=True)
    pool = load_pool("openrouter")
    old_fp = fingerprint_secret_value("sk-old-token")
    t_before = 1_700_000_000.0
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-new-token")
    pool = load_pool("openrouter")
    cur_entry = pool.entries()[0]

    # Delayed failure carrying old key fingerprint must not poison the new key.
    pool.record_failure(cur_entry.id, status_code=503, token_fingerprint=old_fp)
    assert pool.health_snapshots()[0].error_count == 0

    # Failure whose request started before a manual reset must also be ignored.
    pool.record_failure(cur_entry.id, status_code=503)
    pool.reset_status(cur_entry.id)
    pool.record_failure(cur_entry.id, status_code=503, started_at=t_before)
    assert pool.health_snapshots()[0].consecutive_failures == 0


def test_usage_attributes_measured_first_delta_and_consumes_reservation_once():
    from agent.turn_usage import _record_credential_pool_usage

    pool = MagicMock()
    agent = _stub_agent(pool)
    agent._credential_pool_reservation_id = "held"
    agent._rate_limit_state = None
    agent._api_timing = {"send": 10.0, "first_delta": 10.25}
    _record_credential_pool_usage(agent, total_tokens=12, output_tokens=4, cost_usd=0, duration_s=1)
    assert pool.record_usage.call_args.kwargs["ttft_ms"] == 250
    assert pool.record_usage.call_args.kwargs["reservation_id"] == "held"
    agent._api_timing = {"send": 20.0}
    _record_credential_pool_usage(agent, total_tokens=8, output_tokens=2, cost_usd=0, duration_s=1)
    assert pool.record_usage.call_args.kwargs["ttft_ms"] is None
    assert pool.record_usage.call_args.kwargs["reservation_id"] is None
