"""Tests for quota-group capacity sharing, RPM/TPM/budget admission, and adaptive health routing."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from agent.credential_pool import (
    AUTH_TYPE_API_KEY,
    SOURCE_MANUAL,
    STRATEGY_HEALTH_AWARE,
    STRATEGY_LEAST_INFLIGHT,
    CredentialPool,
    PooledCredential,
    load_pool,
)
from agent.credential_pool_admission import (
    get_pool_admission,
    next_utc_midnight,
    reset_shared_pool_admission,
    utc_day_str,
)
from agent.credential_pool_health import reset_shared_swrr
from agent.rate_limit_tracker import RateLimitBucket, RateLimitState


@pytest.fixture(autouse=True)
def _isolate_shared_swrr():
    reset_shared_swrr()
    reset_shared_pool_admission()
    yield
    reset_shared_swrr()
    reset_shared_pool_admission()


def _entry(
    cred_id: str,
    label: str,
    *,
    weight: int = 1,
    priority: int = 0,
    extra: dict | None = None,
) -> PooledCredential:
    merged = {"weight": weight} if weight != 1 else {}
    if extra:
        merged.update(extra)
    return PooledCredential(
        provider="openrouter",
        id=cred_id,
        label=label,
        auth_type=AUTH_TYPE_API_KEY,
        priority=priority,
        source=SOURCE_MANUAL,
        access_token=f"sk-or-{cred_id}",
        extra=merged,
    )


def test_quota_group_cooldown_propagates_only_for_shared_quota_faults():
    pool = CredentialPool(
        "openrouter",
        [
            _entry("a1", "org-a-key1", priority=0, extra={"quota_group": "org-a"}),
            _entry("a2", "org-a-key2", priority=1, extra={"quota_group": "org-a"}),
            _entry("b1", "org-b-key1", priority=2, extra={"quota_group": "org-b"}),
        ],
    )
    a1 = pool.select()
    assert a1 is not None and a1.id == "a1"
    # Sibling a2 in org-a must be skipped because org-a shares the 429 cooldown.
    picked = pool.mark_exhausted_and_rotate(
        status_code=429, credential_id=a1.id, error_context={"reason": "rate_limit_exceeded"},
    )
    assert picked is not None and picked.id == "b1"
    snaps = {s.credential_id: s for s in pool.health_snapshots()}
    assert snaps["a2"].is_available is False
    assert snaps["a2"].admission_blocked_reason == "quota_group_cooldown"
    assert pool.next_available_at() is None  # b1 is still available

    # If b1 also hits a 402 billing exhaustion, pool exposes next_available_at().
    assert pool.mark_exhausted_and_rotate(
        status_code=402, credential_id=picked.id, error_context={"reason": "insufficient_credits"},
    ) is None
    assert pool.next_available_at() is not None

    # Key-specific 401 auth fault must NOT block a sibling in the same quota_group.
    pool2 = CredentialPool(
        "openrouter",
        [
            _entry("k1", "org-k1", priority=0, extra={"quota_group": "org-shared"}),
            _entry("k2", "org-k2", priority=1, extra={"quota_group": "org-shared"}),
        ],
    )
    k1 = pool2.select()
    assert k1 is not None and k1.id == "k1"
    picked2 = pool2.mark_exhausted_and_rotate(
        status_code=401, credential_id=k1.id, error_context={"reason": "invalid_api_key"},
    )
    assert picked2 is not None and picked2.id == "k2"


def test_quota_group_shares_active_leases_across_strategies():
    pool = CredentialPool(
        "openrouter",
        [
            _entry("a1", "org-a-1", priority=0, extra={"quota_group": "org-a"}),
            _entry("a2", "org-a-2", priority=1, extra={"quota_group": "org-a"}),
            _entry("b1", "org-b-1", priority=2, extra={"quota_group": "org-b"}),
        ],
    )
    pool.acquire_lease("a1")
    pool.acquire_lease("a1")

    for strategy in (STRATEGY_LEAST_INFLIGHT, STRATEGY_HEALTH_AWARE):
        pool.set_strategy(strategy)
        # Although a2 itself has 0 direct leases, org-a has 2 leases while org-b has 0.
        picked = pool.select()
        assert picked is not None and picked.id == "b1"


def test_rpm_and_tpm_sliding_windows_block_recover_and_clear(monkeypatch):
    now = [1_700_000_000.0]
    monkeypatch.setattr(time, "time", lambda: now[0])

    pool = CredentialPool(
        "openrouter",
        [
            _entry("a", "key-a", priority=0, extra={"rpm_limit": 2, "tpm_limit": 1000}),
            _entry("b", "key-b", priority=1, extra={"tpm_limit": 500}),
        ],
    )
    pool.record_usage("a", tokens=100, output_tokens=50, duration_s=1.0, persist=False)
    pool.record_usage("a", tokens=100, output_tokens=50, duration_s=1.0, persist=False)
    # key-a reached rpm_limit=2, so selection routes to key-b.
    assert pool.select().id == "b"

    # key-b hits tpm_limit=500 -> both blocked until oldest entry in a/b ages out at +60s.
    pool.record_usage("b", tokens=500, output_tokens=100, duration_s=1.0, persist=False)
    assert pool.select() is None
    retry_at = pool.next_available_at()
    assert retry_at == pytest.approx(now[0] + 60.0)

    now[0] += 61.0
    recovered = pool.select()
    assert recovered is not None and recovered.id == "a"

    # reset_status clears the in-memory sliding window immediately.
    pool.record_usage("a", tokens=100, output_tokens=10, duration_s=1.0, persist=False)
    pool.record_usage("a", tokens=100, output_tokens=10, duration_s=1.0, persist=False)
    assert pool.select().id == "b"
    pool.reset_status("a")
    assert pool.select().id == "a"


def test_rate_limit_header_exhaustion_blocks_single_and_group(monkeypatch):
    now = [1_700_000_100.0]
    monkeypatch.setattr(time, "time", lambda: now[0])

    pool = CredentialPool(
        "openrouter",
        [
            _entry("a1", "org-a-1", priority=0, extra={"quota_group": "org-a"}),
            _entry("a2", "org-a-2", priority=1, extra={"quota_group": "org-a"}),
            _entry("b1", "org-b-1", priority=2),
        ],
    )
    rl_state = RateLimitState(
        requests_min=RateLimitBucket(limit=60, remaining=0, reset_seconds=25.0, captured_at=now[0]),
        captured_at=now[0],
        provider="openrouter",
    )
    pool.record_usage("a1", tokens=50, rate_limit_state=rl_state, persist=False)
    assert pool.select().id == "b1"
    snaps = {s.credential_id: s for s in pool.health_snapshots()}
    assert snaps["a1"].admission_blocked_reason == "rate_limit_header"
    assert snaps["a2"].admission_blocked_reason == "rate_limit_header"

    now[0] += 26.0
    assert pool.select().id == "a1"


def test_daily_budget_blocks_across_group_rolls_over_utc_and_reconciles(tmp_path, monkeypatch):
    now = [1_700_000_000.0]
    monkeypatch.setattr(time, "time", lambda: now[0])
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes"))
    for env in ("OPENROUTER_API_KEY", "OPENROUTER_API_KEYS"):
        monkeypatch.delenv(env, raising=False)

    (tmp_path / "hermes").mkdir(parents=True, exist_ok=True)
    p0 = load_pool("openrouter")
    e1 = p0.add_entry(_entry("k1", "org-k1"))
    e2 = p0.add_entry(_entry("k2", "org-k2"))
    e3 = p0.add_entry(_entry("k3", "fallback"))

    p0.set_limits(e1.id, quota_group="org-prod", daily_budget_usd=1.0)
    p0.set_limits(e2.id, quota_group="org-prod", daily_budget_usd=1.0)

    # Fresh pool sees persisted limits and picks up budget exhaustion when crossed.
    p1 = load_pool("openrouter")
    p1.record_usage(e1.id, tokens=1000, output_tokens=200, cost_usd=0.60, duration_s=2.0)
    p1.record_usage(e2.id, tokens=1000, output_tokens=200, cost_usd=0.45, duration_s=2.0)
    # Cross-process pool p2 observes budget exceedance & group total spend ($1.05 >= $1.00).
    p2 = load_pool("openrouter")
    picked = p2.select()
    assert picked is not None and picked.id == e3.id
    snaps = {s.credential_id: s for s in p2.health_snapshots()}
    assert snaps[e1.id].admission_blocked_reason == "daily_budget"
    assert snaps[e2.id].admission_blocked_reason == "daily_budget"
    assert snaps[e1.id].daily_spend_usd == pytest.approx(0.60)
    assert snaps[e2.id].daily_spend_usd == pytest.approx(0.45)

    # Advance past UTC midnight -> spend resets automatically and e1 becomes eligible again.
    now[0] = next_utc_midnight(now[0]) + 5.0
    assert p2.select().id == e1.id


def test_budgeted_charges_survive_reload_before_cap(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    for key in ("OPENROUTER_API_KEY", "OPENROUTER_API_KEYS"):
        monkeypatch.delenv(key, raising=False)
    pool = load_pool("openrouter")
    entry = pool.add_entry(_entry("k", "budgeted"))
    pool.set_limits(entry.id, daily_budget_usd=1.0)
    pool.record_usage(entry.id, cost_usd=0.25)
    pool.record_usage(entry.id, cost_usd=0.30)
    fresh = load_pool("openrouter")
    snap = next(row for row in fresh.health_snapshots() if row.credential_id == entry.id)
    assert snap.daily_spend_usd == pytest.approx(0.55)


def test_equal_health_routes_away_from_pressured_quota_group():
    pool = CredentialPool("openrouter", [
        _entry("first", "first", extra={"quota_group": "team", "daily_budget_usd": 2.0}),
        _entry("peer", "peer", extra={"quota_group": "team"}),
        _entry("other", "other", extra={"daily_budget_usd": 1.0}),
    ])
    pool.set_strategy(STRATEGY_HEALTH_AWARE)
    pool.record_usage("peer", cost_usd=1.80, persist=False)
    pool.record_usage("other", cost_usd=0.20, persist=False)
    assert pool.select().id == "other"


def test_peer_relative_latency_and_capped_weight_dominance():
    # Healthy baseline weights [1, 100]: degraded key w=100 must NOT dominate healthy w=1.
    pool = CredentialPool(
        "openrouter",
        [
            _entry("heavy", "heavy-flaky", weight=100, priority=0),
            _entry("light", "light-healthy", weight=1, priority=1),
        ],
    )
    pool.set_strategy(STRATEGY_HEALTH_AWARE)
    pool.record_failure("heavy", status_code=503, trip_circuit=False)
    pool.record_failure("heavy", status_code=503, trip_circuit=False)
    pool.record_success("light", latency_ms=500.0)
    assert pool.select().id == "light"

    # Peer-normalized latency: slow reasoning model peers (~8000ms median) shouldn't crush healthy 8500ms keys
    # relative to a genuinely slow 28000ms key.
    pool2 = CredentialPool(
        "openrouter",
        [
            _entry("slow", "reasoning-slow", priority=0),
            _entry("fast1", "reasoning-p1", priority=1),
            _entry("fast2", "reasoning-p2", priority=2),
        ],
    )
    pool2.set_strategy(STRATEGY_HEALTH_AWARE)
    pool2.record_usage("slow", output_tokens=400, duration_s=28.0, ttft_ms=28_000.0, persist=False)
    pool2.record_usage("fast1", output_tokens=400, duration_s=8.0, ttft_ms=8_000.0, persist=False)
    pool2.record_usage("fast2", output_tokens=400, duration_s=8.0, ttft_ms=8_200.0, persist=False)
    assert pool2.select().id == "fast1"
    snaps = {s.credential_id: s for s in pool2.health_snapshots()}
    assert snaps["fast1"].ewma_tps == pytest.approx(50.0)
    assert snaps["fast1"].ewma_ttft_ms == pytest.approx(8000.0)


def test_turn_usage_feeds_credential_pool_record_usage():
    from agent.turn_usage import record_response_usage

    pool = CredentialPool(
        "openai",
        [_entry("c1", "openai-1", extra={"rpm_limit": 5, "daily_budget_usd": 10.0})],
    )
    pool._current_id = "c1"
    now = time.time()
    rl_state = RateLimitState(
        requests_min=RateLimitBucket(limit=5, remaining=0, reset_seconds=12.0, captured_at=now),
        captured_at=now,
        provider="openai",
    )
    agent = SimpleNamespace(
        provider="openai",
        model="gpt-4o",
        base_url="https://api.openai.com/v1",
        api_mode="chat_completions",
        api_key="sk-test",
        platform="cli",
        session_id=None,
        _session_db=None,
        _session_db_created=True,
        verbose_logging=False,
        quiet_mode=True,
        log_prefix="",
        session_api_calls=0,
        session_prompt_tokens=0,
        session_completion_tokens=0,
        session_total_tokens=0,
        session_input_tokens=0,
        session_output_tokens=0,
        session_cache_read_tokens=0,
        session_cache_write_tokens=0,
        session_reasoning_tokens=0,
        session_estimated_cost_usd=0.0,
        _credential_pool=pool,
        _credential_pool_entry_id="c1",
        _credential_pool_reservation_id=None,
        _rate_limit_state=rl_state,
        _api_timing={"send": 1.0, "first_delta": 1.32},
        _vprint=lambda *a, **k: None,
        _safe_print=lambda *a, **k: None,
    )
    compressor = SimpleNamespace(
        threshold_tokens=100_000,
        update_from_response=lambda *_a, **_k: None,
        _verify_compaction_cleared_threshold=False,
        _context_probed=False,
    )
    agent.context_compressor = compressor
    response = SimpleNamespace(
        id="resp_1",
        usage=SimpleNamespace(prompt_tokens=1000, completion_tokens=200, total_tokens=1200),
    )
    record_response_usage(
        agent,
        response,
        messages=[{"role": "user", "content": "hi"}],
        api_call_count=1,
        api_duration=2.0,
        compression_attempts=0,
        max_compression_attempts=3,
    )
    snap = pool.health_snapshots()[0]
    assert snap.ewma_ttft_ms == pytest.approx(320.0)
    assert snap.ewma_tps == pytest.approx(100.0)
    assert snap.admission_blocked_reason == "rate_limit_header"
    assert snap.daily_spend_usd >= 0.0
    assert get_pool_admission(pool) is not None
    assert utc_day_str(now)


def test_pre_dispatch_reservation_blocks_concurrent_rpm_burst_and_reconciles():
    pool = CredentialPool("openrouter", [_entry("k1", "single-rpm", extra={"rpm_limit": 1, "tpm_limit": 500})])

    with ThreadPoolExecutor(max_workers=10) as ex:
        results = list(ex.map(lambda _i: pool.select_and_lease()[0], range(10)))

    admitted = [r for r in results if r is not None]
    assert len(admitted) == 1
    res_id = pool.consume_last_reservation("k1")
    # Reconciling actual tokens in-place must NOT add a second RPM request or exceed tpm_limit when < 500.
    pool.record_usage("k1", tokens=100, output_tokens=50, duration_s=1.0, reservation_id=res_id, persist=False)
    pool.release_lease("k1")
    assert pool.select() is None  # Still blocked by rpm_limit=1 (not double-counted).


def test_effective_group_limits_prevent_sibling_bypass():
    pool = CredentialPool(
        "openrouter",
        [
            _entry("a1", "org-a-limited", priority=0, extra={"quota_group": "org-shared", "rpm_limit": 2}),
            _entry("a2", "org-a-unset", priority=1, extra={"quota_group": "org-shared"}),
        ],
    )
    e1, l1 = pool.select_and_lease()
    pool.release_lease(l1)
    e2, l2 = pool.select_and_lease()
    pool.release_lease(l2)
    assert e1 is not None and e2 is not None
    # Both Key A (rpm_limit=2) and sibling Key B (unset) must be blocked once org-shared hits 2 RPM.
    assert pool.select() is None
    snaps = {s.credential_id: s for s in pool.health_snapshots()}
    assert snaps["a1"].admission_blocked_reason == "rpm_limit"
    assert snaps["a2"].admission_blocked_reason == "rpm_limit"
    assert snaps["a2"].rpm_limit == 2


def test_shared_admission_across_load_pool_and_persisted_header_reset(tmp_path, monkeypatch):
    now = [1_700_000_000.0]
    monkeypatch.setattr(time, "time", lambda: now[0])
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes"))
    for env in ("OPENROUTER_API_KEY", "OPENROUTER_API_KEYS"):
        monkeypatch.delenv(env, raising=False)

    (tmp_path / "hermes").mkdir(parents=True, exist_ok=True)
    p0 = load_pool("openrouter")
    k1 = p0.add_entry(_entry("k1", "org-1", extra={"quota_group": "org-shared", "rpm_limit": 2}))
    p0.add_entry(_entry("k2", "org-2", extra={"quota_group": "org-shared"}))

    # Separate load_pool() instances share process-wide 60s RPM windows.
    entry, lid = p0.select_and_lease()
    assert entry is not None and lid is not None
    p0.release_lease(lid)
    p1 = load_pool("openrouter")
    entry2, lid2 = p1.select_and_lease()
    assert entry2 is not None and lid2 is not None
    p1.release_lease(lid2)
    assert load_pool("openrouter").select() is None

    # Persisted 1m header reset fences block across fresh admission states (e.g. separate process).
    now[0] += 61.0
    rl = RateLimitState(
        requests_min=RateLimitBucket(limit=10, remaining=0, reset_seconds=20.0, captured_at=now[0]),
        captured_at=now[0],
        provider="openrouter",
    )
    p1.record_usage(k1.id, rate_limit_state=rl)
    reset_shared_pool_admission()
    p_other_proc = load_pool("openrouter")
    assert p_other_proc.select() is None
    assert p_other_proc.next_available_at() == pytest.approx(now[0] + 20.0)


def test_token_rotation_preserves_daily_spend_accounting(tmp_path, monkeypatch):
    now = [1_700_000_000.0]
    monkeypatch.setattr(time, "time", lambda: now[0])
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes"))
    monkeypatch.delenv("OPENROUTER_API_KEYS", raising=False)
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-old-spend-key")
    (tmp_path / "hermes").mkdir(parents=True, exist_ok=True)

    p1 = load_pool("openrouter")
    p1.record_usage(p1.entries()[0].id, output_tokens=100, cost_usd=2.50, duration_s=1.0, ttft_ms=500.0, persist=True)
    # Rotate token via env change -> health metrics (TTFT/TPS) reset, daily spend MUST survive.
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-new-spend-key")
    p2 = load_pool("openrouter")
    snap = p2.health_snapshots()[0]
    assert snap.ewma_ttft_ms is None
    assert snap.ewma_tps is None
    assert snap.daily_spend_usd == pytest.approx(2.50)


def test_next_available_at_uses_max_deadline_per_entry_and_min_across_entries(monkeypatch):
    now = [1_700_000_000.0]
    monkeypatch.setattr(time, "time", lambda: now[0])
    pool = CredentialPool(
        "openrouter",
        [
            _entry("both", "rpm-and-budget", priority=0, extra={"rpm_limit": 1, "daily_budget_usd": 1.0}),
            _entry("rpm_only", "only-rpm", priority=1, extra={"rpm_limit": 1}),
        ],
    )
    pool.record_usage("both", tokens=100, output_tokens=50, cost_usd=1.25, duration_s=1.0, persist=False)
    # On "both" alone: daily_budget (midnight) exceeds rpm (+60s), so max deadline is midnight.
    snaps = {s.credential_id: s for s in pool.health_snapshots()}
    assert snaps["both"].admission_blocked_reason == "daily_budget"

    # When both entries are blocked ("both" until midnight, "rpm_only" until +60s), pool returns earliest ready (+60s).
    pool.record_usage("rpm_only", tokens=100, output_tokens=50, duration_s=1.0, persist=False)
    assert pool.next_available_at() == pytest.approx(now[0] + 60.0)

    # Once rpm_only is replaced/removed or we check single-entry pool blocked by both RPM and budget -> midnight.
    single = CredentialPool(
        "openrouter",
        [_entry("single", "single", extra={"rpm_limit": 1, "daily_budget_usd": 1.0})],
    )
    single.record_usage("single", tokens=100, output_tokens=50, cost_usd=1.25, duration_s=1.0, persist=False)
    assert single.next_available_at() == pytest.approx(next_utc_midnight(now[0]))


def test_group_batch_preserves_private_headers_and_recomputes_after_changes():
    from agent.credential_pool_admission import PoolAdmissionState

    state = PoolAdmissionState()
    entries = [_entry(k, k, extra={"quota_group": "org", "rpm_limit": 3}) for k in ("a", "b")]
    header = SimpleNamespace(requests_min=SimpleNamespace(limit=1, remaining=0, reset_seconds=12))
    state.record("a", rate_limit_state=header, now=100)
    assert state.filter_admitted(entries, all_entries=entries, sole_credential=False, now=100) == entries[1:]
    assert state.admission_next_available_at(entries, all_entries=entries, sole_credential=False, now=100) == [112]
    state.reserve("b", quota_group="org", now=100)
    entries[1].extra["rpm_limit"] = 1
    assert state.admission_next_available_at(entries, all_entries=entries, sole_credential=False, now=100) == [160, 160]
    assert not state.filter_admitted(entries, all_entries=entries, sole_credential=False, now=100)


@pytest.mark.parametrize("limit, deadline", [("rpm_limit", 151), ("tpm_limit", 152)])
def test_window_release_waits_for_sufficient_capacity(limit, deadline):
    from agent.credential_pool_admission import PoolAdmissionState

    state = PoolAdmissionState()
    entry = _entry("a", "a", extra={limit: 3 if limit == "rpm_limit" else 10})
    for timestamp, tokens in enumerate((0, 1, 7, 4), start=90):
        state.record("a", tokens=tokens, now=timestamp)
    assert state.admission_next_available_at([entry], now=100, all_entries=[entry], sole_credential=True) == [deadline]
    assert not state.filter_admitted([entry], now=deadline - 0.1, all_entries=[entry], sole_credential=True)
    assert state.filter_admitted([entry], now=deadline, all_entries=[entry], sole_credential=True) == [entry]


def test_nonfinite_reset_does_not_permanently_disable_credential():
    from agent.credential_pool_admission import PoolAdmissionState

    state = PoolAdmissionState()
    header = SimpleNamespace(requests_min=SimpleNamespace(limit=1, remaining=0, reset_seconds=float("inf")))
    assert state.record("a", rate_limit_state=header, now=100) is None


def test_out_of_order_timestamps_preserve_latest_window_deadline():
    from agent.credential_pool_admission import PoolAdmissionState

    state = PoolAdmissionState()
    rpm_entry = _entry("a", "a", extra={"rpm_limit": 1})
    state.record("a", tokens=10, now=101.0)
    state.record("a", tokens=10, now=100.0)
    assert not state.filter_admitted([rpm_entry], all_entries=[rpm_entry], sole_credential=True, now=160.5)
    assert state.admission_next_available_at([rpm_entry], all_entries=[rpm_entry], sole_credential=True, now=160.5) == [161.0]
    assert state.filter_admitted([rpm_entry], all_entries=[rpm_entry], sole_credential=True, now=161.0) == [rpm_entry]

    tpm_state = PoolAdmissionState()
    tpm_entry = _entry("b", "b", extra={"tpm_limit": 5})
    tpm_state.record("b", tokens=10, now=101.0)
    tpm_state.record("b", tokens=1, now=100.0)
    assert not tpm_state.filter_admitted([tpm_entry], all_entries=[tpm_entry], sole_credential=True, now=160.5)
    assert tpm_state.admission_next_available_at([tpm_entry], all_entries=[tpm_entry], sole_credential=True, now=160.5) == [161.0]
