"""Account dashboard contracts against an isolated profile."""

import json
import time
from datetime import UTC, datetime
from threading import Event

from agent.account_health import health, snapshot
from agent.account_usage import AccountUsageSnapshot, AccountUsageWindow


def _store(home, rows):
    path = home / "auth.json"
    path.write_text(json.dumps({"credential_pool": {"openrouter": rows}}), encoding="utf-8")
    return path


def test_local_pool_inventory_is_redacted_stable_and_profile_bound(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    rows = [{"id": "local-secret-id", "label": "sk-private", "access_token": "sk-private",
             "ewma_latency_ms": 720, "ewma_tps": "secret", "refresh_token": "refresh-secret", "last_error_message": "internal-secret",
             "base_url": "https://private.invalid", "expires_at": "2021-01-01T00:00:00Z"},
            {"id": "second", "label": "Business", "last_status": "dead", "access_token": "other"}]
    path = _store(tmp_path, rows)
    original = path.read_bytes()
    result = snapshot()
    first, second = result["accounts"]
    assert first["performance"] == {"ewma_latency_ms": 720}
    assert first["state"] == "expired" and second["state"] == "unavailable"
    assert first["id"] == snapshot()["accounts"][0]["id"]
    assert not any(word in json.dumps(result) for word in ("secret", "private", "other"))
    assert path.read_bytes() == original
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(other))
    assert snapshot()["accounts"] == []
    _store(other, rows)
    assert snapshot()["accounts"][0]["id"] != first["id"]


def test_quota_scope_and_refresh_coalescing(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    _store(tmp_path, [{"id": "a", "access_token": "token-for-a", "label": "A",
                       "model_cooldowns": {"opus": time.time() + 120, "old": 1}}])
    monkeypatch.setattr(health, "destination_bound", lambda *_: True)
    monkeypatch.setattr(health, "has_account_usage", lambda _: True)
    monkeypatch.setattr(health, "account_usage_policy", lambda _: {"fetch_mode": "background"})
    entered, finish = Event(), Event()

    def fetch(provider, **kwargs):
        assert kwargs["read_only"]
        entered.set()
        finish.wait(10)

    monkeypatch.setattr("agent.account_usage.fetch_account_usage", fetch)
    assert not snapshot()["refresh_started"]
    try:
        assert snapshot(refresh=True)["refresh_started"]
        assert entered.wait(5)
        assert not snapshot(refresh=True)["refresh_started"]
    finally:
        finish.set()
    for scope, state in (("model", "ready"), ("account", "limited")):
        usage = AccountUsageSnapshot("openrouter", "provider", datetime.now(UTC),
                                     windows=(AccountUsageWindow("Weekly", 100, scope=scope),))
        monkeypatch.setattr(health, "cached_account_usage", lambda *_, **kw: usage)
        row = snapshot()["accounts"][0]
        assert row["state"] == state and not row["stale"]
        assert list(row["model_cooldowns"]) == ["opus"]
        assert row["windows"][0]["scope"] == scope


def test_cli_wait_reads_back_a_completed_refresh(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    _store(tmp_path, [{"id": "test", "access_token": "local-secret"}])
    monkeypatch.setattr(health, "destination_bound", lambda *_: True)
    monkeypatch.setattr(health, "has_account_usage", lambda _: True)
    monkeypatch.setattr(health, "account_usage_policy", lambda _: {"fetch_mode": "background"})

    def fetch(provider, **kwargs):
        from agent.account_usage_cache import remember_account_usage

        usage = AccountUsageSnapshot(provider, "provider", datetime.now(UTC),
                                     windows=(AccountUsageWindow("Weekly", 22),))
        remember_account_usage(provider, usage, identity_id=kwargs["identity_id"], base_url=kwargs["base_url"])
        return usage

    monkeypatch.setattr("agent.account_usage.fetch_account_usage", fetch)
    result = snapshot(refresh=True, wait_seconds=5)
    assert result["accounts"][0]["windows"][0]["used_percent"] == 22


def test_missing_preferred_credential_can_be_replaced_without_losing_revision(tmp_path, monkeypatch):
    from agent.account_routing import switch, undo

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    rows = [{"id": name, "access_token": f"token-{name}"} for name in ("first", "second")]
    _store(tmp_path, rows)
    first, second = snapshot()["accounts"]
    switch("openrouter", first["id"], expected_id=None)
    switch("openrouter", second["id"], expected_id=first["id"])
    undo("openrouter", expected_id=second["id"])
    assert snapshot()["accounts"][0]["can_undo"] is False
    _store(tmp_path, rows[1:])
    remaining = snapshot()["accounts"][0]
    assert not remaining["preferred"] and remaining["preferred_id"] == first["id"]
    switch("openrouter", remaining["id"], expected_id=remaining["preferred_id"])
    assert snapshot()["accounts"][0]["active"]
